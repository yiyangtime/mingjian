"""定时调度：不引入 cron 依赖，只支持业务真正需要的两种频率。

    {"freq": "daily",  "time": "09:00"}
    {"freq": "weekly", "weekday": 5, "time": "16:00"}   # 1=周一，7=周日

设计取舍：
  · 不做任意 cron 表达式。业务要的是「每周五 16:00 出周报」，不是给运维配作业；
  · 调度线程只在 serve 进程里跑（CLI 的 sched 命令只管理定义，不常驻）；
  · 触发前先把 next_run_at 推进到下一次，避免某次执行异常导致同一时刻反复触发；
  · 服务停机期间错过的时点：宽限内（每天 6 小时 / 每周 24 小时）只补跑最近一次并标注，
    超过宽限的跳过、恢复按计划执行——补跑一批过期任务比漏跑更危险。
"""
from __future__ import annotations

import os
import socket
import threading
import uuid
from datetime import datetime, timedelta

from ..core.log import get as _get_logger
from . import store

LOG = _get_logger("scheduler")

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 调度租约：多副本里同一时刻只有一个进程检查到期任务；进程崩掉后最多等 TTL 接管。
LEASE_KEY = "scheduler"
LEASE_TTL = 60
_HOLDER = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"

# 停机错过的补跑宽限（秒）：每天 6 小时 / 每周 24 小时；延迟超过宽限不补。
CATCHUP_GRACE = {"daily": 6 * 3600, "weekly": 24 * 3600}
# 正常调度的抖动上限：tick 间隔 20 秒，超过 60 秒的延迟视为补跑。
ON_TIME_SECONDS = 60


def _late_seconds(now: datetime, next_run_at: str) -> float | None:
    """next_run_at 距现在的秒数；无法解析时返回 None。"""
    try:
        due = datetime.strptime(
            str(next_run_at or "").strip(), "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None
    return (now - due).total_seconds()


def _fmt_seconds(sec: float) -> str:
    sec = max(0, int(sec))
    if sec >= 86400:
        return f"{sec // 86400} 天"
    if sec >= 3600:
        return f"{sec / 3600:.1f} 小时"
    return f"{max(1, sec // 60)} 分钟"


def _parse_time(value: str) -> tuple[int, int]:
    try:
        hh, mm = str(value or "").strip().split(":")
        h, m = int(hh), int(mm)
    except Exception:
        raise ValueError("时间格式应为 HH:MM，例如 09:00")
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("时间超出范围：小时 0-23，分钟 0-59")
    return h, m


def validate(spec: dict) -> bool:
    if not isinstance(spec, dict):
        raise ValueError("调度规则必须是对象")
    freq = str(spec.get("freq") or "").strip()
    if freq not in ("daily", "weekly"):
        raise ValueError("频率只支持 daily（每天）/ weekly（每周）")
    _parse_time(spec.get("time"))
    if freq == "weekly":
        try:
            wd = int(spec.get("weekday"))
        except Exception:
            raise ValueError("每周任务需给出 weekday：1=周一，7=周日")
        if not 1 <= wd <= 7:
            raise ValueError("weekday 需在 1-7 之间（1=周一，7=周日）")
    return True


def compute_next(spec: dict, now: datetime | None = None) -> datetime:
    """返回下一次触发时间（本地时间）。"""
    validate(spec)
    now = now or datetime.now()
    hour, minute = _parse_time(spec["time"])
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    if spec["freq"] == "daily":
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate

    target = int(spec["weekday"]) - 1          # Python: 周一=0
    candidate += timedelta(days=(target - candidate.weekday()) % 7)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def next_run_text(spec: dict, now: datetime | None = None) -> str:
    return compute_next(spec, now).strftime("%Y-%m-%d %H:%M:%S")


def describe(spec: dict) -> str:
    validate(spec)
    if spec["freq"] == "daily":
        return f"每天 {spec['time']}"
    return f"每{WEEKDAY_CN[int(spec['weekday']) - 1]} {spec['time']}"


def tick(handler, holder: str = "", ttl: int = LEASE_TTL) -> int:
    """检查并触发到期任务，返回本次触发条数（含补跑，不含跳过）。

    handler(schedule) 由调用方提供，负责真正入队；返回 run_id。
    先抢调度租约：多副本同时 tick 时只有一个进程能往下走。即便租约交接
    出现重叠，逐条领取也用 next_run_at 做条件更新，不会重复触发。
    停机错过的时点按宽限处理：延迟在宽限内只补跑最近一次（handler 收到 _catchup=True），
    超过宽限不补，直接把计划推进到下一次。
    """
    holder = holder or _HOLDER
    try:
        if not store.acquire_lease(LEASE_KEY, holder, ttl):
            return 0
    except Exception as e:  # 数据库暂时不可用不应让调度线程退出
        LOG.warning("调度租约获取失败：%s", e)
        return 0

    now = datetime.now()
    now_text = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        due = store.due_schedules(now_text)
    except Exception as e:  # 数据库暂时不可用不应让调度线程退出
        LOG.warning("读取定时任务失败：%s", e)
        return 0

    fired = 0
    for s in due:
        sid, name = s.get("id"), s.get("name")
        late = _late_seconds(now, s.get("next_run_at"))
        freq = str((s.get("spec") or {}).get("freq") or "")
        grace = CATCHUP_GRACE.get(freq, CATCHUP_GRACE["daily"])
        try:
            # 先领取再执行：条件更新失败说明别的进程已经接手，本进程直接跳过
            if not store.claim_schedule(sid, str(s.get("next_run_at") or ""),
                                        next_run_text(s.get("spec") or {})):
                continue
            if late is None or late > grace:
                why = ("下次运行时间无法解析，已跳过并恢复计划" if late is None
                       else f"错过 {_fmt_seconds(late)}，超过宽限 {_fmt_seconds(grace)}，跳过补跑")
                store.add_audit("", "", "schedule_missed", sid,
                                reason=f"{why}｜{name}", actor="Scheduler")
                LOG.info("定时任务跳过 %s（%s）：%s", sid, name, why)
                continue
            catchup = late > ON_TIME_SECONDS
            run_id = handler(dict(s, _catchup=True) if catchup else s)
            if catchup:
                store.add_audit("", run_id, "schedule_catchup", sid,
                                reason=f"错过 {_fmt_seconds(late)}，补跑最近一次｜{name}",
                                actor="Scheduler")
                LOG.info("定时任务补跑 %s（%s）：错过 %s -> %s",
                         sid, name, _fmt_seconds(late), run_id)
            else:
                LOG.info("定时任务已触发 %s（%s）-> %s", sid, name, run_id)
            fired += 1
        except Exception as e:
            LOG.warning("定时任务执行失败 %s（%s）：%s", sid, name, e)
    return fired


_thread: threading.Thread | None = None
_lock = threading.Lock()
_stop = threading.Event()
_holder = _HOLDER


def start(handler, interval: int = 20, holder: str = "") -> bool:
    """启动后台调度线程；重复调用不会起第二个线程。"""
    global _thread, _holder
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop.clear()
        _holder = holder or _HOLDER
        who = _holder

        def loop() -> None:
            while not _stop.is_set():
                try:
                    tick(handler, who)
                except Exception as e:  # noqa: BLE001
                    LOG.warning("调度循环异常：%s", e)
                if _stop.wait(max(5, int(interval))):
                    break

        _thread = threading.Thread(
            target=loop, name="mingjian-scheduler", daemon=True)
        _thread.start()
    return True


def stop() -> None:
    """停止轮询并交出租约，让其它副本立即接管（滚动重启）。"""
    global _thread
    with _lock:
        _stop.set()
        _thread = None
    try:
        store.release_lease(LEASE_KEY, _holder)
    except Exception:  # noqa: BLE001
        pass


def running() -> bool:
    return _thread is not None and _thread.is_alive()
