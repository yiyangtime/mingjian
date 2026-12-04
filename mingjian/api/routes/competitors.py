"""竞品追踪路由：多家公司逐家跑完整链路后按事件维度对比。"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from ...config import CFG
from ...core import identity
from ...runtime import jobs
from ...services import auth as authsvc

router = APIRouter(tags=["竞品追踪"])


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
