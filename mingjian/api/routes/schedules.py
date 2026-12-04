"""定时任务路由：每天/每周表达式的增删改查与立即触发。"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Body, HTTPException

from ...core import identity
from ...infra import scheduler, store
from ...runtime import jobs, research
from ...services import auth as authsvc

router = APIRouter(tags=["运行治理"])


def _save_schedule_body(data: dict) -> dict:
    kind = str(data.get("kind") or "run").strip()
    if kind not in ("run", "compare", "research"):
        raise ValueError("kind 只支持 run / compare / research")
    params = data.get("params") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except Exception:
            raise ValueError("params 不是合法 JSON")
    if not isinstance(params, dict):
        raise ValueError("params 必须是对象")
    spec = data.get("spec") or {}
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except Exception:
            raise ValueError("spec 不是合法 JSON")
    scheduler.validate(spec)

    if kind == "compare":
        names = [str(c).strip()
                 for c in (params.get("companies") or []) if str(c).strip()]
        if len(names) < 2:
            raise ValueError("竞品追踪至少需要两家公司")
        params = {**params, "companies": names[:6]}
        default_name = " · ".join(
            names[:3]) + (" 等" if len(names) > 3 else "") + " 竞品追踪报告"
    elif kind == "research":
        # 模板与参数走研究任务同一套校验，定时定义不会绕过白名单
        template = str(params.get("template") or "").strip()
        args = params.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError("research 的 args 必须是对象")
        tpl, norm = research.normalize(template, args)
        params = {"template": template, "args": norm}
        probe = norm.get("company") or norm.get(
            "keyword") or norm.get("products") or ""
        default_name = tpl["title"] + (f" · {probe}" if probe else "")
    else:
        company = str(params.get("company") or "").strip()
        if not company:
            raise ValueError("请提供公司名称")
        params = {**params, "company": company}
        default_name = company + " 企业洞察"

    if kind in ("run", "compare"):
        # 数据源级授权随定时定义落库：定时触发时不带请求上下文，不能临场补
        srcs = identity.sources()
        if srcs is not None:
            if not srcs:
                raise ValueError("该账号没有可用的数据源")
            if not authsvc.insight_ready(srcs):
                raise ValueError("企业洞察与竞品追踪需要公告或资讯数据源")
            params = {**params, "sources": srcs}

    sid = str(data.get("id") or "").strip()
    if not sid:
        seed = json.dumps(params, sort_keys=True, ensure_ascii=False)
        sid = f"S{time.strftime('%Y%m%d%H%M%S')}-{abs(hash(seed)) % 10000:04d}"
    enabled = bool(data.get("enabled", True))
    return store.upsert_schedule({
        "id": sid,
        "name": str(data.get("name") or default_name).strip()[:60],
        "kind": kind, "params": params, "spec": spec, "enabled": enabled,
        "next_run_at": scheduler.next_run_text(spec) if enabled else "",
    })


@router.get("/api/governance/schedules")
def list_schedules():
    rows = store.list_schedules()
    for s in rows:
        s["describe"] = scheduler.describe(s.get("spec") or {})
    return {"schedules": rows, "running": scheduler.running()}


@router.post("/api/governance/schedules")
def save_schedule(data: dict | None = Body(default=None)):
    data = data or {}
    try:
        s = _save_schedule_body(data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.add_audit("", "", "schedule_save", s["id"],
                    reason=scheduler.describe(s.get("spec") or {}), actor="业务用户")
    s["describe"] = scheduler.describe(s.get("spec") or {})
    return {"ok": True, "schedule": s}


@router.post("/api/governance/schedules/delete")
def delete_schedule(data: dict | None = Body(default=None)):
    data = data or {}
    sid = (data.get("id") or "").strip()
    if not sid:
        raise HTTPException(400, "缺少任务编号")
    store.delete_schedule(sid)
    store.add_audit("", "", "schedule_delete", sid, actor="业务用户")
    return {"ok": True}


@router.post("/api/governance/schedules/toggle")
def toggle_schedule(data: dict | None = Body(default=None)):
    data = data or {}
    sid = (data.get("id") or "").strip()
    s = store.get_schedule(sid)
    if not s:
        raise HTTPException(404, "找不到该定时任务")
    enabled = bool(data.get("enabled", not s.get("enabled")))
    nxt = scheduler.next_run_text(s.get("spec") or {}) if enabled else ""
    store.set_schedule_enabled(sid, enabled, nxt)
    store.add_audit("", "", "schedule_toggle", sid,
                    reason="启用" if enabled else "停用", actor="业务用户")
    return {"ok": True, "schedule": store.get_schedule(sid)}


@router.post("/api/governance/schedules/run")
def run_schedule(data: dict | None = Body(default=None)):
    data = data or {}
    s = store.get_schedule((data.get("id") or "").strip())
    if not s:
        raise HTTPException(404, "找不到该定时任务")
    # 手动触发沿用创建时的数据源范围，但不得超出当前账号的授权
    if s.get("kind") in ("run", "compare"):
        srcs = identity.sources()
        if srcs is not None:
            params = s.get("params") or {}
            stored = params.get("sources")
            if isinstance(stored, list):
                narrowed = [x for x in stored if x in srcs]
                if not narrowed:
                    raise HTTPException(403, "权限不足：该任务使用的数据源不在当前账号范围内")
                s["params"] = {**params, "sources": narrowed}
            elif not srcs:
                raise HTTPException(403, "权限不足：该账号没有可用的数据源")
            else:
                s["params"] = {**params, "sources": srcs}
    # 历史定时定义可能只存了政府 / 工商源，触发前直接拒绝，不让作业跑到采集步才失败
    final_srcs = (s.get("params") or {}).get("sources")
    if s.get("kind") in ("run", "compare") and isinstance(final_srcs, list) \
            and not authsvc.insight_ready(final_srcs):
        raise HTTPException(403, "权限不足：该定时任务没有公告或资讯数据源")
    s["_manual"] = True           # 页面手动触发：最近运行方式记为 manual
    try:
        rid = jobs._start_scheduled(s)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"触发失败：{type(e).__name__}: {e}")
    return {"ok": True, "run_id": rid, "schedule": store.get_schedule(s["id"])}
