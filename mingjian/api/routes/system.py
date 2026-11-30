"""运行治理路由：健康检查、系统信息、省站健康、审计日志读写。"""
from __future__ import annotations

import platform
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException

from ... import __version__
from ...config import CFG, OUT_DIR, ROOT
from ...infra import scheduler, store
from ...services import govpolicy
from ..deps import START

router = APIRouter(tags=["运行治理"])


def _display_path(value: str, fallback: str) -> str:
    """只回传相对路径；外部库与项目外文件退回方言名，避免泄露主机目录。"""
    if not value:
        return fallback
    try:
        return Path(value).resolve().relative_to(ROOT).as_posix()
    except (OSError, TypeError, ValueError):
        return fallback


@router.get("/api/governance/health")
def health():
    return {"ok": True, "llm": CFG.llm_enabled,
            "model": CFG.llm_model or "rule-engine", "server": "fastapi",
            "version": __version__, "uptime_sec": int(time.time() - START)}


@router.get("/api/governance/system")
def system_info():
    reports = len(list(OUT_DIR.glob("*.md")))
    exports = len(list(OUT_DIR.glob("*.csv")))
    return {
        "version": __version__, "server": "fastapi",
        "python": platform.python_version(), "platform": platform.platform(),
        "uptime_sec": int(time.time() - START),
        "now": time.strftime("%Y-%m-%d %H:%M:%S"),
        "paths": {"root": ".", "db": _display_path(store.target(), store.dialect()),
                  "output": _display_path(str(OUT_DIR), "output"),
                  "logs": _display_path(str(ROOT / "logs"), "logs")},
        "db_backend": store.dialect(),
        "db_bytes": store.db_size(),
        "output": {"reports": reports, "tables": exports, "files": reports + exports},
        "counts": store.table_counts(),
        "llm": {"active": CFG.llm_enabled, "model": CFG.llm_model or "rule-engine",
                "base": CFG.llm_base},
        "scheduler": {"running": scheduler.running()},
        "limits": {"days": CFG.days, "max_fetch": CFG.max_fetch,
                   "max_facts": CFG.max_facts, "min_fact_conf": CFG.min_fact_conf,
                   "max_companies": CFG.max_companies},
    }


@router.get("/api/governance/prov-health")
def prov_health():
    """省级工信主管部门站点可用性：站点名、可达状态、探测时间与失败原因。

    探测结果由政策取数时落盘到 data/prov_health.json；文件缺失时返回空列表，
    由页面区分「还没有探测记录」与「站点不可用」，不当作服务错误。
    """
    snap = govpolicy.health_snapshot() if govpolicy.HEALTH.exists() else {}
    sites = [
        {"province": prov, "name": v.get("name") or prov,
         "available": v.get("available"), "last_try": v.get("last_try") or "",
         "last_ok": v.get("last_ok") or "", "fails": int(v.get("fails") or 0),
         "reason": v.get("reason") or ""}
        for prov, v in snap.items()
    ]
    return {
        "sites": sites, "total": len(govpolicy.PROVINCE_SITES),
        "probed": sum(1 for s in sites if s["available"] is not None),
        "ok": sum(1 for s in sites if s["available"] is True),
        "bad": sum(1 for s in sites if s["available"] is False),
        "untested": sum(1 for s in sites if s["available"] is None),
        "checked_at": max((s["last_try"] for s in sites), default=""),
    }


@router.get("/api/governance/audit")
def list_audit(limit: int = 50, q: str = "", action: str = ""):
    limit = max(1, min(200, limit))
    rows, total = store.audit_page(limit, q.strip(), action.strip())
    actions = sorted({str(r.get("action") or "") for r in store.list_audit(None, 500)})
    return {"audit": rows, "total": total, "actions": actions}


@router.post("/api/governance/audit")
def add_audit(data: dict | None = Body(default=None)):
    data = data or {}
    try:
        store.add_audit(
            data.get("entity_key", ""), data.get("run_id", ""),
            data.get("action", "note"), data.get("target", ""),
            data.get("old_value", ""), data.get("new_value", ""),
            data.get("reason", ""), data.get("actor", "业务用户"),
        )
    except Exception as e:
        raise HTTPException(500, f"留痕失败：{e}")
    return {"ok": True, "note": "已写入审计日志，原值保留不覆盖"}
