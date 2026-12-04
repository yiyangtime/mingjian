"""
后台作业：运行队列、事件推送、取消与续跑。

HTTP 层（api/）只做参数校验与入队；真正的长任务在守护线程里跑，
事件先进内存供前端轮询，再落 SQLite 供服务重启后回放。
"""
from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path

from ..config import CFG, OUT_DIR
from ..core.log import get as _get_logger
from ..infra import store
from . import compare, pipeline, research

LOG = _get_logger("jobs")

WORKER_ID = store.WORKER_ID

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
# 取消信号只放内存：进程重启后线程已不在，不能再取消；此时只能续跑。
# 多副本下另外写一份数据库标记，由真正在跑的进程轮询消化。
_CANCEL: set[str] = set()
_CANCEL_SEEN: dict[str, float] = {}
_HB: threading.Thread | None = None
_HB_STOP = threading.Event()


def _touch(kind: str, ident: str, ttl: int = 90) -> None:
    try:
        store.touch_lease(kind, ident, WORKER_ID, ttl)
    except Exception as e:  # noqa: BLE001
        LOG.warning("租约写入失败 %s:%s（%s）", kind, ident, e)


def _release(job: dict) -> None:
    """结束时清理内存取消集、取消标记与运行租约。"""
    rid = job.get("id") or ""
    if not rid:
        return
    _CANCEL.discard(rid)
    _CANCEL_SEEN.pop(rid, None)
    try:
        store.drop_lease("run", rid)
        store.clear_cancel(rid)
    except Exception as e:  # noqa: BLE001
        LOG.warning("租约清理失败 run=%s（%s）", rid, e)


def request_cancel(rid: str) -> None:
    """发出取消：本进程直接置内存标记，其它副本靠数据库标记接力。"""
    _CANCEL.add(rid)
    try:
        store.request_cancel(rid)
    except Exception as e:  # noqa: BLE001
        LOG.warning("取消信号写入失败 run=%s（%s）", rid, e)


def cancelled(rid: str) -> bool:
    """检查取消；跨进程标记每 2 秒最多查一次库，避免长循环里频繁往返。"""
    if rid in _CANCEL:
        return True
    now = time.monotonic()
    if _CANCEL_SEEN.get(rid, 0.0) > now - 2:
        return False
    _CANCEL_SEEN[rid] = now
    try:
        return store.cancel_requested(rid)
    except Exception:  # noqa: BLE001
        return False


def _heartbeat_loop(interval: int, ttl: int) -> None:
    """定期续约本进程与它在跑的任务；进程崩掉后租约过期，重启时才能正确归集。"""
    while True:
        try:
            _touch("worker", WORKER_ID, ttl)
            with _LOCK:
                active = [rid for rid, job in _JOBS.items()
                          if job.get("status") in ("queued", "running")]
            for rid in active:
                _touch("run", rid, ttl)
            for tid in research.active_ids():
                _touch("research", tid, ttl)
        except Exception as e:  # noqa: BLE001
            LOG.warning("心跳续约失败：%s", e)
        if _HB_STOP.wait(max(5, int(interval))):
            break


def start_heartbeat(interval: int = 30, ttl: int = 90) -> bool:
    """启动心跳；重复调用不会起第二个线程。"""
    global _HB
    with _LOCK:
        if _HB is not None and _HB.is_alive():
            return False
        _HB_STOP.clear()
        _HB = threading.Thread(target=_heartbeat_loop, args=(interval, ttl),
                               name="mingjian-heartbeat", daemon=True)
        _HB.start()
    return True


def stop_heartbeat() -> None:
    global _HB
    _HB_STOP.set()
    _HB = None


def attach_run(rid: str) -> None:
    """续跑前重新认领：写租约并清掉上次遗留的取消标记。"""
    _CANCEL.discard(rid)
    _CANCEL_SEEN.pop(rid, None)
    _touch("run", rid)
    try:
        store.clear_cancel(rid)
    except Exception as e:  # noqa: BLE001
        LOG.warning("取消标记清理失败 run=%s（%s）", rid, e)


def _report_path(rid: str) -> Path:
    """报告文件名的定位：现在统一为 <公司>_<运行号>.md，早期版本是 <运行号>.md。"""
    for pat in (f"*_{rid}.md", f"{rid}.md"):
        hit = next(iter(sorted(OUT_DIR.glob(pat))), None)
        if hit:
            return hit
    return OUT_DIR / f"{rid}.md"


def _result_from_db(rid: str) -> dict | None:
    """进程重启后内存任务没了，历史运行从库里重建，深链接仍能打开。"""
    run = store.get_run(rid)
    if not run or run.get("status") != "done":
        return None

    entity = store.get_entity(run["entity_key"]) or {}
    docs = store.docs_of_run(rid)
    by_id = {d["id"]: d for d in docs}

    facts = []
    for row in store.facts_of_run(rid):
        full_id = row.get("id") or ""
        short_id = full_id[len(
            rid) + 1:] if full_id.startswith(rid + "-") else full_id
        doc = by_id.get(row.get("doc_id") or "", {})
        facts.append({
            "id": short_id, "doc_id": row.get("doc_id"),
            "type": row.get("type"), "type_label": row.get("type_label"),
            "statement": row.get("statement"), "evidence_quote": row.get("evidence_quote") or "",
            "quote_start": int(row.get("quote_start") if row.get("quote_start") is not None else -1),
            "quote_end": int(row.get("quote_end") if row.get("quote_end") is not None else -1),
            "page_no": int(row.get("page_no") or 0),
            "amount": row.get("amount") or "", "event_date": row.get("event_date") or "",
            "confidence": float(row.get("confidence") or 0),
            "corroboration": int(row.get("corroboration") or 1),
            "conflict": int(row.get("conflict") or 0),
            "conflict_note": row.get("conflict_note") or "",
            "source": doc.get("source") or "", "url": doc.get("url") or "",
            "published_at": doc.get("published_at") or "",
            "evidence_level": doc.get("evidence_level") or "",
        })

    try:
        stats = json.loads(run.get("stats") or "{}")
    except Exception:
        stats = {}

    md = ""
    f = _report_path(rid)
    if f.exists():
        md = f.read_text(encoding="utf-8")

    base = store.last_snapshot(run["entity_key"], exclude_run=rid)
    changes = {
        "has_baseline": bool(base),
        "baseline_count": len(base["facts"]) if base else 0,
        "baseline_run": (base or {}).get("run_id", ""),
        "new": [], "escalated": [], "faded": [],
    }

    return {
        "run_id": rid, "company": run["company"], "entity": entity,
        "entity_key": run["entity_key"],
        "profile": {}, "quote": {}, "docs": docs, "facts": facts, "changes": changes,
        "report": md, "stats": stats, "errors": [], "restored": True,
    }


def _steps_of(rid: str, job: dict | None = None) -> list[dict]:
    """从落库事件重建步骤条；内存 job 只在落库失败时兜底。"""
    events = store.events_of_run(rid, 0, 5000)
    if not events and job:
        events = job.get("events") or []
    steps: dict[int, dict] = {}
    for e in events:
        if e.get("type") == "step" and e.get("idx") is not None:
            steps[int(e["idx"])] = {
                "idx": e["idx"], "name": e.get("name", ""),
                "status": e.get("status", ""), "detail": e.get("detail", ""),
            }
    return sorted(steps.values(), key=lambda x: x["idx"])


def _new_job(rid: str, company: str, kind: str = "run") -> dict:
    return {
        "id": rid, "company": company, "kind": kind, "status": "queued",
        "steps": {s["idx"]: s for s in _steps_of(rid)},
        "events": [], "result": None, "error": None,
        "seq": store.max_event_seq(rid),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _job_push(job: dict, e: dict) -> None:
    """事件先进内存（前端轮询要快），再落 SQLite（重启后可回放）。"""
    with _LOCK:
        seq = int(job.get("seq") or 0) + 1
        job["seq"] = seq
        ev = dict(e)
        ev["seq"] = seq
        if ev.get("type") == "step" and ev.get("idx") is not None:
            job["steps"][ev["idx"]] = {
                "idx": ev["idx"], "name": ev.get("name", ""),
                "status": ev.get("status", ""), "detail": ev.get("detail", ""),
            }
        job["events"].append(ev)
    try:
        store.append_event(job["id"], seq, ev)
    except Exception as ex:  # 落库失败不应阻断执行
        LOG.warning("事件落库失败 run=%s seq=%s: %s", job.get("id"), seq, ex)


def _worker(job: dict, cfg, resume: bool = False) -> None:
    try:
        job["status"] = "running"
        res = pipeline.run(
            job["company"], cfg=cfg, on_event=lambda e: _job_push(job, e),
            run_id=job["id"], resume=resume,
            cancel_check=lambda: cancelled(job["id"]),
        )
        job["result"] = res
        job["status"] = "done"
        # 报告与事实表由 pipeline 第 7 步统一落盘（<公司>_<运行号>.md/csv），此处不再重复写
    except pipeline.Cancelled:
        job["status"] = "cancelled"
        job["error"] = "用户取消"
        _job_push(job, {"type": "log", "level": "warn", "msg": "已按用户请求停止，可从断点续跑",
                        "ts": time.strftime("%H:%M:%S")})
        LOG.info("任务已取消 run=%s company=%s", job.get("id"), job.get("company"))
    except pipeline.NeedInput:
        # 采集零材料：停在等待补充，不记失败；补料或直接续跑都走 resume 路径
        job["status"] = "waiting_input"
        job["error"] = None
        _job_push(job, {"type": "need_input",
                        "msg": "自动检索未取得材料：可补充链接或文件，或直接无材料继续",
                        "ts": time.strftime("%H:%M:%S")})
        LOG.info("等待补充材料 run=%s company=%s", job.get("id"), job.get("company"))
    except Exception as e:
        job["status"] = "failed"
        job["error"] = f"{type(e).__name__}: {e}"
        _job_push(job, {"type": "log", "level": "error", "msg": job["error"],
                        "ts": time.strftime("%H:%M:%S")})
        LOG.exception("企业洞察任务失败 run=%s company=%s",
                      job.get("id"), job.get("company"))
    finally:
        _release(job)


def _compare_worker(job: dict, names: list[str], cfg, self_key: str = "") -> None:
    try:
        job["status"] = "running"
        res = compare.run(names, cfg=cfg, on_event=lambda e: _job_push(job, e),
                          self_key=self_key, cancel_check=lambda: cancelled(job["id"]))
        job["result"] = res
        job["status"] = "done"
        store.finish_run(job["id"], "done", res.get("stats") or {})
        md = OUT_DIR / f"竞品追踪报告_{job['id']}.md"
        try:
            md.write_text(res["report"], encoding="utf-8")
        except Exception:
            pass
        _job_push(job, {"type": "done", "run_id": job["id"], "stats": res["stats"],
                        "ts": time.strftime("%H:%M:%S")})
    except pipeline.Cancelled:
        job["status"] = "cancelled"
        job["error"] = "用户取消"
        store.finish_run(job["id"], "cancelled", {}, "用户取消")
        _job_push(job, {"type": "log", "level": "warn", "msg": "已按用户请求停止",
                        "ts": time.strftime("%H:%M:%S")})
    except Exception as e:
        job["status"] = "failed"
        job["error"] = f"{type(e).__name__}: {e}"
        store.finish_run(job["id"], "failed", {}, job["error"])
        _job_push(job, {"type": "log", "level": "error", "msg": job["error"],
                        "ts": time.strftime("%H:%M:%S")})
        LOG.exception("竞品追踪任务失败 run=%s names=%s", job.get("id"),
                      "、".join(names) if names else "-")
    finally:
        _release(job)


def _cfg_from_params(params: dict, max_fetch_cap: int = 40):
    cfg = copy.copy(CFG)
    for k in ("days", "max_news", "max_ann", "max_fetch", "news_pages"):
        v = params.get(k)
        if v is None:
            continue
        try:
            setattr(cfg, k, int(v))
        except Exception:
            continue
    # 数据源级授权随参数传入；缺省（旧运行 / 定时任务）不限制
    sources = params.get("sources")
    if isinstance(sources, list):
        cfg.sources = [str(s) for s in sources]
    cfg.days = max(3, min(365, cfg.days))
    cfg.max_fetch = max(0, min(max_fetch_cap, cfg.max_fetch))
    return cfg


def _new_rid(prefix: str, seed) -> str:
    base = f"{prefix}{time.strftime('%Y%m%d%H%M%S')}-{abs(hash(seed)) % 10000:04d}"
    for i in range(100):
        rid = base if i == 0 else f"{base}-{i}"
        with _LOCK:
            if rid not in _JOBS and not store.get_run(rid):
                return rid
    raise RuntimeError("无法分配运行编号")


def _enqueue_run(company: str, cfg, trigger: str = "") -> str:
    rid = _new_rid("R", company)
    # 先落一行 runs：即使第 1 步就失败/被取消，重启后也能识别这次运行并续跑
    params = cfg.to_dict()
    sources = getattr(cfg, "sources", None)
    if isinstance(sources, list):
        params["sources"] = sources
    store.create_run(rid, "", company, params)
    _touch("run", rid)
    job = _new_job(rid, company)
    with _LOCK:
        _JOBS[rid] = job
    threading.Thread(target=_worker, args=(job, cfg), daemon=True).start()
    if trigger:
        store.add_audit("", rid, "enqueue", company,
                        reason=trigger, actor="Scheduler")
    return rid


def _enqueue_compare(names: list[str], cfg, self_key: str = "", trigger: str = "") -> str:
    rid = _new_rid("C", tuple(names))
    company = " · ".join(names)
    # entity_key 留空：竞品追踪不是单一主体，不能参与指标/专题的"最近一次运行"选择
    params = {"companies": names, "days": cfg.days, "max_fetch": cfg.max_fetch}
    sources = getattr(cfg, "sources", None)
    if isinstance(sources, list):
        params["sources"] = sources
    store.create_run(rid, "", company, params)
    _touch("run", rid)
    job = _new_job(rid, company, kind="compare")
    with _LOCK:
        _JOBS[rid] = job
    threading.Thread(target=_compare_worker, args=(
        job, names, cfg, self_key), daemon=True).start()
    if trigger:
        store.add_audit("", rid, "enqueue", company,
                        reason=trigger, actor="Scheduler")
    return rid


def _start_scheduled(s: dict) -> str:
    """调度线程的回调：把定时任务转成一次普通运行，复用同一套 worker。

    研究任务不走 runs 表：定时创建时标 source=schedule，完成后可自动推送。
    _catchup（补跑）与 _manual（手动触发）由调用方注入，写入最近运行方式与审计。
    """
    params = s.get("params") or {}
    mode = "catchup" if s.get("_catchup") else (
        "manual" if s.get("_manual") else "scheduled")
    prefix = {"catchup": "补跑定时任务",
              "manual": "手动触发定时", "scheduled": "定时任务"}[mode]
    if s.get("kind") == "research":
        task = research.start(str(params.get("template") or ""),
                              params.get("args") or {}, source="schedule")
        store.add_audit("", task["id"], "research_start", task["template"],
                        reason=f"{prefix}：{s.get('name')}｜{len(task['steps'])} 步",
                        actor="Scheduler")
        store.mark_schedule_run(s["id"], task["id"], mode)
        return task["id"]
    cfg = _cfg_from_params(params)
    if s.get("kind") == "compare":
        names = [str(c).strip()
                 for c in (params.get("companies") or []) if str(c).strip()]
        if len(names) < 2:
            raise ValueError("竞品追踪至少需要两家公司")
        rid = _enqueue_compare(names, cfg, params.get("self_key") or "",
                               trigger=f"{prefix}：{s.get('name')}")
    else:
        company = str(params.get("company") or "").strip()
        if not company:
            raise ValueError("缺少公司名")
        rid = _enqueue_run(company, cfg, trigger=f"{prefix}：{s.get('name')}")
    store.mark_schedule_run(s["id"], rid, mode)
    return rid
