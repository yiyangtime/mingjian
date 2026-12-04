"""竞品追踪路由：多家公司逐家跑完整链路后按事件维度对比，并管理页面监控。"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from ...config import CFG
from ...core import identity
from ...infra import store
from ...runtime import jobs
from ...services import auth as authsvc
from ...services import watch as watchsvc

router = APIRouter(tags=["竞品追踪"])


def _snap(s: dict) -> dict:
    """快照对外形状：正文摘要裁到 200 字，差异保留原文以便前端直接展示。"""
    return {"id": s.get("id"), "run_at": s.get("run_at") or "",
            "changed": int(s.get("changed") or 0), "note": s.get("note") or "",
            "excerpt": (s.get("excerpt") or "")[:200],
            "diff_excerpt": s.get("diff_excerpt") or ""}


def _target(tid: str) -> dict:
    t = store.get_watch_target(tid)
    if not t:
        raise HTTPException(404, "找不到该监控目标")
    return t


def _company(data: dict) -> str:
    name = str((data or {}).get("company") or "").strip()
    if not name:
        raise HTTPException(400, "先指定监控对象公司")
    if len(name) > 60:
        raise HTTPException(400, "公司名过长")
    return name


@router.post("/api/competitor-tracking/compare")
def start_compare(data: dict | None = Body(default=None)):
    data = data or {}
    names = [c.strip()
             for c in (data.get("companies") or []) if c and c.strip()]
    if len(names) < 2:
        raise HTTPException(400, "竞品对比至少需要两家公司")
    if len(names) > CFG.max_companies:
        raise HTTPException(400, f"竞品对比一次最多 {CFG.max_companies} 家公司")
    srcs = identity.sources()
    if srcs is not None:
        if not srcs:
            raise HTTPException(403, "权限不足：该账号没有可用的数据源")
        if not authsvc.insight_ready(srcs):
            raise HTTPException(403, "权限不足：竞品追踪需要公告或资讯数据源")
        data = {**data, "sources": srcs}
    rid = jobs._enqueue_compare(names, jobs._cfg_from_params(data, max_fetch_cap=20),
                                (data.get("self_key") or "").strip())
    return {"run_id": rid, "status": "queued"}


# ---------------- 页面监控 ----------------

@router.get("/api/competitor-tracking/watch")
def list_watch(company: str = ""):
    rows = store.watch_targets(company.strip())
    out = []
    for t in rows:
        snaps = store.watch_snapshots(t["id"], 10)
        # 优先展示最近一次命中的变化；还没变化过就退到最近一次检查
        pick = next((s for s in snaps if int(s.get("changed") or 0)),
                    snaps[0] if snaps else None)
        out.append({**t, "last": _snap(pick) if pick else None,
                    "changes": sum(1 for s in snaps if int(s.get("changed") or 0))})
    return {"targets": out, "running": watchsvc.running(),
            "limits": {"interval_min": watchsvc.MIN_INTERVAL,
                       "interval_max": watchsvc.MAX_INTERVAL,
                       "targets": watchsvc.MAX_TARGETS}}


@router.post("/api/competitor-tracking/watch")
def add_watch(data: dict | None = Body(default=None)):
    data = data or {}
    company = _company(data)
    try:
        added = watchsvc.add(company, company, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.add_audit(company, "", "watch_add", added["id"],
                    new_value=added.get("url") or "", reason="新增页面监控")
    return {"ok": True, "target": store.get_watch_target(added["id"]),
            "check": {"status": added.get("status") or "",
                      "note": added.get("note") or "",
                      "error": added.get("error") or ""}}


@router.post("/api/competitor-tracking/watch/{tid}")
def update_watch(tid: str, data: dict | None = Body(default=None)):
    data = data or {}
    try:
        watchsvc.update(tid, data)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]))
    except ValueError as e:
        raise HTTPException(400, str(e))
    t = _target(tid)
    changed = "、".join(k for k in ("url", "selector", "interval_min", "keywords", "enabled")
                       if k in data)
    store.add_audit(t.get("entity_key") or "", "", "watch_update", tid,
                    new_value=t.get("url") or "", reason=f"修改页面监控：{changed}")
    return {"ok": True, "target": t}


@router.post("/api/competitor-tracking/watch/{tid}/delete")
def delete_watch(tid: str):
    t = _target(tid)
    store.delete_watch_target(tid)
    store.add_audit(t.get("entity_key") or "", "", "watch_delete", tid,
                    old_value=t.get("url") or "", reason="删除页面监控")
    return {"ok": True}


@router.post("/api/competitor-tracking/watch/{tid}/check")
def check_watch(tid: str):
    t = _target(tid)
    out = watchsvc.check_now(t)
    if out is None:
        raise HTTPException(409, "该页面刚被另一次检查领取，请稍后再试")
    store.add_audit(t.get("entity_key") or "", "", "watch_check", tid,
                    reason=f"手动检查：{out.get('status')}")
    return {"ok": out.get("status") != "error",
            "check": {"status": out.get("status") or "",
                      "note": out.get("note") or "",
                      "error": out.get("error") or ""},
            "target": store.get_watch_target(tid) or t}


@router.get("/api/competitor-tracking/watch/{tid}/snapshots")
def watch_history(tid: str, limit: int = Query(default=20, ge=1, le=100)):
    _target(tid)
    return {"snapshots": [_snap(s) for s in store.watch_snapshots(tid, limit)]}
