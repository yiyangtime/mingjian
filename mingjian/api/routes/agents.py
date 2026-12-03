"""研究助理路由：技能注册表执行、跨运行记忆读写与沉淀。"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response

from ...infra import push, store
from ...runtime import research
from ...services import memory, skills

router = APIRouter(tags=["研究助理"])


@router.get("/api/research-assistant/skills")
def list_skills():
    return {"skills": skills.public(), "kinds": skills.KIND_LABEL}


@router.get("/api/research-assistant/memory")
def list_memory(q: str = "", scope: str = "", kind: str = "", limit: int = 50,
                expand: bool = True):
    q, scope, kind = q.strip(), scope.strip(), kind.strip()
    limit = max(1, min(200, limit))
    if q:
        items = memory.recall(q, scope, limit=max(
            limit * 3, 20), expand=expand)
        if kind:
            items = [x for x in items if x.get("kind") == kind][:limit]
        total = len(items)
    else:
        got = memory.listing(scope, kind, limit)
        items, total = got["items"], got["total"]
    return {"items": items, "total": total,
            "stats": memory.stats(), "kinds": list(memory.KINDS)}


@router.post("/api/research-assistant/skills/run")
def run_skill(data: dict | None = Body(default=None)):
    data = data or {}
    name = (data.get("name") or "").strip()
    args = data.get("args") or {}
    try:
        res = skills.run(name, args)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"技能执行失败：{type(e).__name__}: {e}")
    store.add_audit("", "", "skill_run", name,
                    reason=f"{skills.brief(args)}｜{'成功' if res.get('ok') else '失败'}"
                    f"｜{res.get('elapsed_ms')}ms", actor="业务用户")
    return res


@router.post("/api/research-assistant/tasks")
def create_task(data: dict | None = Body(default=None)):
    data = data or {}
    try:
        task = research.start((data.get("template") or "").strip(),
                              data.get("params") or {})
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.add_audit("", task["id"], "research_start", task["template"],
                    reason=f"{task['title']}｜{len(task['steps'])} 步", actor="业务用户")
    return {"ok": True, "task": task}


@router.get("/api/research-assistant/tasks")
def list_tasks(limit: int = 20):
    return {"tasks": research.listing(limit), "status_text": research.STATUS_TEXT}


@router.get("/api/research-assistant/templates")
def list_templates():
    return {"templates": research.templates()}


@router.get("/api/research-assistant/tasks/{tid}")
def get_task(tid: str):
    task = research.get(tid)
    if not task:
        raise HTTPException(404, "研究任务不存在")
    return {"task": task, "status_text": research.STATUS_TEXT}


@router.post("/api/research-assistant/tasks/{tid}/cancel")
def cancel_task(tid: str):
    try:
        task = research.cancel(tid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.add_audit("", task["id"], "research_cancel", task["template"],
                    reason=f"{task['title']}｜已取消", actor="业务用户")
    return {"ok": True, "task": task}


@router.post("/api/research-assistant/tasks/{tid}/resume")
def resume_task(tid: str):
    try:
        task = research.resume(tid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    done = sum(1 for s in task["steps"] if s.get("status") == "ok")
    store.add_audit("", task["id"], "research_resume", task["template"],
                    reason=f"{task['title']}｜已完成 {done}/{len(task['steps'])} 步后续跑",
                    actor="业务用户")
    return {"ok": True, "task": task}


@router.get("/api/research-assistant/tasks/{tid}/export")
def export_task(tid: str):
    """成稿导出：Markdown 下载，文件名用任务号（中文标题在首行）。"""
    task = research.get(tid)
    if not task:
        raise HTTPException(404, "研究任务不存在")
    if task["status"] != "done" or not task.get("result"):
        raise HTTPException(400, "任务尚未完成，没有可导出的成稿")
    fname = f"research_{task['id']}.md"
    return Response(
        research.export_md(task).encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.post("/api/research-assistant/tasks/{tid}/push")
def push_task(tid: str, data: dict | None = Body(default=None)):
    """把研究成稿摘要推到所有启用渠道；只推已完成的任务。"""
    data = data or {}
    actor = str(data.get("actor") or "").strip() or "业务用户"
    task = research.get(tid)
    if not task:
        raise HTTPException(404, "研究任务不存在")
    if task["status"] != "done" or not task.get("result"):
        raise HTTPException(400, "只有已完成的成稿可以推送")
    title, text = research.digest(task, push.base_url())
    results = push.send_all(title, text)
    if not results:
        raise HTTPException(400, "没有启用中的推送渠道，请先到接入中心配置")
    ok = sum(1 for r in results if r.get("ok"))
    store.add_audit("", task["id"], "research_push", task["template"],
                    reason=f"手动推送成稿 {ok}/{len(results)}", actor=actor)
    return {"ok": ok > 0, "title": title, "results": results}


@router.post("/api/research-assistant/memory")
def write_memory(data: dict | None = Body(default=None)):
    data = data or {}
    try:
        item = memory.remember(data.get("scope") or "global", data.get("key") or "",
                               data.get("content") or "", data.get(
                                   "kind") or "note",
                               refs=data.get("refs") or [],
                               source=data.get("source") or "manual",
                               confidence=data.get("confidence"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.add_audit(item.get("scope") or "", "", "memory_write", item.get("id") or "",
                    reason=(item.get("content") or "")[:120], actor="业务用户")
    return {"ok": True, "item": item}


@router.post("/api/research-assistant/memory/delete")
def delete_memory(data: dict | None = Body(default=None)):
    data = data or {}
    mid = (data.get("id") or "").strip()
    if not mid:
        raise HTTPException(400, "缺少记忆编号")
    if not memory.forget(mid):
        raise HTTPException(404, "记忆不存在")
    store.add_audit("", "", "memory_delete", mid, reason="删除记忆", actor="业务用户")
    return {"ok": True, "stats": memory.stats()}


@router.post("/api/research-assistant/memory/harvest")
def harvest_memory(data: dict | None = Body(default=None)):
    data = data or {}
    rid = (data.get("run_id") or "").strip()
    if not rid:
        raise HTTPException(400, "缺少运行编号")
    try:
        res = memory.harvest_run(rid, int(data.get("limit") or 12))
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.add_audit("", rid, "memory_harvest", rid,
                    reason=f"沉淀 {res.get('written')} 条", actor="业务用户")
    return {"ok": True, **res}
