"""企业洞察运行路由：发起、轮询、取消、补料与续跑、历史、报告、事实表与推送。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response

from ...core import identity
from ...infra import push, store
from ...runtime import jobs, pipeline
from ...services import auth as authsvc
from ...services import policy as P
from ...services import report as R

router = APIRouter(tags=["企业洞察"])


def _restrict_sources(params: dict) -> dict:
    """续跑 / 补料沿用发起时的数据源范围，但不得超出当前账号的授权。"""
    srcs = identity.sources()
    if srcs is None:
        return params
    if not srcs:
        raise HTTPException(403, "权限不足：该账号没有可用的数据源")
    stored = params.get("sources")
    if isinstance(stored, list):
        narrowed = [s for s in stored if s in srcs]
        if not narrowed:
            raise HTTPException(403, "权限不足：该运行使用的数据源不在当前账号范围内")
        return {**params, "sources": narrowed}
    return {**params, "sources": srcs}


def _file_docs(rid: str, entity_key: str, files: list) -> tuple[list[dict], list[str]]:
    """补料文件 → 正文材料：复用政策导入的解析入口，不落本机路径。"""
    docs: list[dict] = []
    skipped: list[str] = []
    seen: set[str] = set()
    total = 0
    for i, f in enumerate(files[:10], 1):
        name = str((f or {}).get("name") or f"补充材料{i}")[:120]
        ext = os.path.splitext(name)[1].lower()
        if ext not in P.SUPPORTED:
            skipped.append(f"{name}：不支持的类型")
            continue
        if name in seen:
            skipped.append(f"{name}：同名文件重复")
            continue
        try:
            raw = base64.b64decode((f or {}).get("b64") or "")
        except Exception:
            skipped.append(f"{name}：内容解码失败")
            continue
        if not raw:
            skipped.append(f"{name}：空文件")
            continue
        if len(raw) > 40 * 1024 * 1024:
            skipped.append(f"{name}：超过 40MB")
            continue
        if total + len(raw) > 80 * 1024 * 1024:
            skipped.append(f"{name}：累计超过 80MB")
            continue
        total += len(raw)
        seen.add(name)
        try:
            pages, _note = P.read_bytes(name, raw)
        except Exception as e:
            skipped.append(f"{name}：{type(e).__name__}: {e}")
            continue
        parts = [p.strip() for p in pages if p and p.strip()]
        text = "\n\n".join(parts).strip()
        if not text:
            skipped.append(f"{name}：没有读到正文")
            continue
        offsets, pos = [], 0
        for part in parts:
            offsets.append(pos)
            pos += len(part) + 2
        docs.append({
            "id": "D" + hashlib.md5(f"{rid}|{name}".encode("utf-8", "ignore")).hexdigest()[:10],
            "run_id": rid, "entity_key": entity_key,
            "kind": "manual", "title": name, "url": "",
            "source": "人工补充", "published_at": "",
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "evidence_level": "full", "body": text[:500_000],
            "extra": {"page_offsets": offsets},
        })
    return docs, skipped


@router.get("/api/company/run/{rid}")
def get_run(rid: str, since: int = 0):
    since = max(0, since)
    with jobs._LOCK:
        job = jobs._JOBS.get(rid)
        if job:
            status = job["status"]
            company = job["company"]
            kind = job.get("kind", "run")
            steps = sorted(job["steps"].values(), key=lambda x: x["idx"])
            error = job.get("error")
            result = job.get("result") if status == "done" else None
    if not job:
        # 内存里没有（服务重启过）：事件与结果都从库里重建，深链接仍然能打开
        run = store.get_run(rid)
        if run:
            status, company = run["status"], run["company"]
            error = run.get("error")
            kind = "compare" if rid.startswith("C") else "run"
            steps = jobs._steps_of(rid)
            # 竞品追踪的矩阵只在内存里，重启后不伪造 result，报告文件仍可下载
            result = jobs._result_from_db(
                rid) if status == "done" and kind == "run" else None
        else:
            # 极端情况下只剩事件（早期没有 runs 行的历史）：靠事件判断是否跑完
            evs = store.events_of_run(rid, 0, 5000)
            if not evs:
                raise HTTPException(404, "找不到该运行")
            status = "done" if any(
                e.get("type") == "done" for e in evs) else "failed"
            company, kind, steps, result = "", "compare", jobs._steps_of(
                rid), None
            error = None if status == "done" else "进程重启，运行未完成；请重新发起"
    if not job and status in ("queued", "running"):
        # 别的副本可能正在跑：租约还在就不动；无主才归集为失败
        if store.lease_alive("run", rid):
            pass
        else:
            store.interrupt_run(rid, "服务中断，运行被中断；可从断点续跑")
            status = "failed"
            error = error or "服务中断，运行被中断；可从断点续跑"
    events = store.events_of_run(rid, since)
    next_seq = int(events[-1].get("seq") or 0) + 1 if events else since
    return {
        "run_id": rid, "status": status, "company": company, "kind": kind,
        "steps": steps, "events": events, "next": next_seq,
        "result": result, "error": error,
        "cancelable": status in ("queued", "running", "waiting_input"),
        "resumable": kind == "run" and status in ("failed", "cancelled", "waiting_input"),
        "need_input": status == "waiting_input",
    }


@router.get("/api/company/runs")
def list_runs(limit: int = 20, offset: int = 0, q: str = "", status: str = ""):
    limit = max(1, min(100, limit))
    offset = max(0, offset)
    q, status = q.strip(), status.strip()
    rows = store.list_runs(limit, offset, q, status)
    for r in rows:
        try:
            r["stats"] = json.loads(r.get("stats") or "{}")
        except Exception:
            r["stats"] = {}
        r["kind"] = "compare" if str(
            r.get("id", "")).startswith("C") else "run"
        r.pop("params", None)
        r.pop("judgments", None)        # 留痕体积大，只在详情接口返回
    return {"runs": rows, "total": store.count_runs(q, status),
            "limit": limit, "offset": offset}


def _report_markdown(rid: str) -> str:
    """报告正文：优先落盘文件，进程重启后内存结果已丢失时仍能导出。"""
    md = jobs._report_path(rid)
    if md.exists():
        return md.read_text(encoding="utf-8")
    with jobs._LOCK:
        job = jobs._JOBS.get(rid)
    if job and job.get("result"):
        return str(job["result"].get("report") or "")
    return ""


@router.get("/api/company/report/{rid}")
def get_report(rid: str):
    rid = rid.replace(".md", "")
    md = _report_markdown(rid)
    if md:
        return Response(
            md.encode("utf-8"), media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{rid}.md"'},
        )
    raise HTTPException(404, "报告不存在")


@router.get("/api/company/report/{rid}/docx")
def get_report_docx(rid: str):
    """Word 导出：把成稿 Markdown 转成 docx（标题/表格/列表保留结构）。"""
    rid = rid.replace(".docx", "")
    md = _report_markdown(rid)
    if not md:
        raise HTTPException(404, "报告不存在")
    data = R.render_docx(md)
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="report_{rid}.docx"'},
    )


@router.get("/api/company/facts/{rid}")
def get_facts(rid: str):
    rid = rid.replace(".csv", "")
    facts = store.facts_of_run(rid)
    if not facts:
        raise HTTPException(404, "没有该运行的事实数据")
    slim = [{"id": f["id"].split("-")[-1], "type_label": f["type_label"],
             "statement": f["statement"], "amount": f["amount"],
             "event_date": f["event_date"], "confidence": f["confidence"],
             "corroboration": f["corroboration"], "conflict": f.get("conflict") or 0,
             "conflict_note": f.get("conflict_note") or "",
             "evidence_quote": f["evidence_quote"], "doc_id": f["doc_id"]} for f in facts]
    return Response(
        pipeline.facts_csv(slim).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="facts_{rid}.csv"'},
    )


@router.get("/api/company/doc/{doc_id}")
def get_doc(doc_id: str):
    """材料正文：供事实「查看原文」定位与高亮；不存在的材料返回 404。"""
    doc = store.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "找不到该材料")
    return {
        "id": doc["id"], "title": doc.get("title") or "",
        "url": doc.get("url") or "", "source": doc.get("source") or "",
        "kind": doc.get("kind") or "", "published_at": doc.get("published_at") or "",
        "evidence_level": doc.get("evidence_level") or "",
        "content_hash": doc.get("content_hash") or "",
        "body": doc.get("body") or "",
    }


@router.get("/api/company/judgments/{rid}")
def get_judgments(rid: str):
    """判断改写留痕：规则版、采用版、被拒原因与模型原始输出。"""
    data = store.judgments_of_run(rid)
    if not data:
        raise HTTPException(404, "该运行没有判断留痕（多为升级前的历史运行）")
    return data


@router.post("/api/company/push/{rid}")
def push_report(rid: str, data: dict | None = Body(default=None)):
    """把已生成报告摘要手动推送到所有启用渠道；没有渠道时返回 400。"""
    data = data or {}
    actor = str(data.get("actor") or "").strip() or "业务用户"
    run = store.get_run(rid)
    if not run:
        raise HTTPException(404, "找不到该运行")
    facts = store.facts_of_run(rid)
    trail = store.judgments_of_run(rid) or {}
    judges = trail.get("final") or []
    title, text = R.push_digest(str(run.get("company") or ""), rid, facts, judges,
                                None, push.base_url())
    results = push.send_all(title, text)
    if not results:
        raise HTTPException(400, "没有启用中的推送渠道，请先到接入中心配置")
    ok = sum(1 for r in results if r.get("ok"))
    store.add_audit(str(run.get("entity_key") or ""), rid, "push", f"{ok}/{len(results)}",
                    reason="手动推送报告摘要", actor=actor)
    return {"ok": ok > 0, "title": title, "results": results}


@router.post("/api/company/run")
def start_run(data: dict | None = Body(default=None)):
    data = data or {}
    company = str(data.get("company") or "").strip()
    if not company:
        raise HTTPException(400, "请提供公司名称")
    srcs = identity.sources()
    if srcs is not None:
        if not srcs:
            raise HTTPException(403, "权限不足：该账号没有可用的数据源")
        if not authsvc.insight_ready(srcs):
            raise HTTPException(403, "权限不足：企业洞察需要公告或资讯数据源")
        # 数据源范围随参数落库，续跑与补料沿用发起时的授权
        data = {**data, "sources": srcs}
    rid = jobs._enqueue_run(company, jobs._cfg_from_params(data))
    return {"run_id": rid, "status": "queued"}


@router.post("/api/company/run/{rid}/cancel")
def cancel_run(rid: str):
    run = store.get_run(rid) or {}
    if run.get("status") == "waiting_input":
        # 等待补料没有在跑的线程：直接把状态落成取消，不需要信号
        with jobs._LOCK:
            job = jobs._JOBS.get(rid)
            if job:
                job["status"] = "cancelled"
                job["error"] = "用户取消"
        store.finish_run(rid, "cancelled", {}, "用户取消")
        store.add_audit(run.get("entity_key") or "", rid, "cancel", rid,
                        reason="等待补料阶段取消", actor="业务用户")
        return {"ok": True, "run_id": rid, "note": "已取消等待中的运行"}
    with jobs._LOCK:
        job = jobs._JOBS.get(rid)
        active = bool(job and job.get("status") in ("queued", "running"))
    if not active:
        # 任务可能在另一个副本里跑：状态与租约都对得上才允许取消
        run = store.get_run(rid) or {}
        active = bool(run.get("status") in ("queued", "running")
                      and store.lease_alive("run", rid))
    if not active:
        raise HTTPException(409, "该运行不在执行中，无法取消")
    jobs.request_cancel(rid)
    store.add_audit("", rid, "cancel", rid, reason="用户取消", actor="业务用户")
    return {"ok": True, "run_id": rid,
            "note": "已发出取消信号，当前步骤结束后停止"}


@router.post("/api/company/run/{rid}/resume")
def resume_run(rid: str):
    with jobs._LOCK:
        job = jobs._JOBS.get(rid)
        busy = bool(job and job.get("status") in ("queued", "running"))
    if busy:
        raise HTTPException(409, "该运行仍在执行中")
    if rid.startswith("C"):
        raise HTTPException(400, "竞品追踪暂不支持续跑，请重新发起")
    run = store.get_run(rid)
    company = (run or {}).get("company") or (job or {}).get("company") or ""
    status = (run or {}).get("status") or (job or {}).get("status") or ""
    if not company:
        raise HTTPException(404, "找不到该运行")
    if status not in ("failed", "cancelled", "waiting_input"):
        raise HTTPException(400, "只有失败、已取消或等待补料的运行可以续跑")
    try:
        params = json.loads((run or {}).get("params") or "{}")
    except Exception:
        params = {}
    params = _restrict_sources(params)
    cp = store.last_checkpoint(rid)
    cp_step = int((cp or {}).get("step") or 0)
    # 检查点 N 表示前 N 步已完成；对外提示的是接下来要跑的那一步
    next_step = min(7, cp_step + 1) if cp_step else 0
    if store.lease_alive("run", rid):
        raise HTTPException(409, "该运行的租约仍在有效期内，请稍后再续跑")
    job = jobs._new_job(rid, company)
    jobs.attach_run(rid)
    with jobs._LOCK:
        jobs._JOBS[rid] = job
    threading.Thread(target=jobs._worker,
                     args=(job, jobs._cfg_from_params(params)),
                     kwargs={"resume": True}, daemon=True).start()
    if status == "waiting_input":
        reason = "未补充材料，直接续跑（报告列出数据缺口）"
    else:
        reason = f"从第 {next_step} 步续跑" if next_step else "无检查点，从头重跑"
    store.add_audit("", rid, "resume", company, reason=reason, actor="业务用户")
    return {"run_id": rid, "status": "queued", "from_step": next_step}


@router.post("/api/company/run/{rid}/input")
def supply_input(rid: str, data: dict | None = Body(default=None)):
    """等待补料时提交链接或文件：落成 manual 材料，续跑后从第 3 步继续。"""
    data = data or {}
    raw = data.get("urls") or []
    if isinstance(raw, str):
        raw = raw.splitlines()
    urls: list[str] = []
    seen: set[str] = set()
    for item in raw:
        u = str(item or "").strip()
        if not u or u in seen:
            continue
        if not re.match(r"^https?://", u, re.I):
            raise HTTPException(400, f"只支持 http/https 链接：{u[:60]}")
        seen.add(u)
        urls.append(u)
    urls = urls[:20]
    files = data.get("files") or []
    if not isinstance(files, list):
        files = []
    if not urls and not files:
        raise HTTPException(400, "请至少提供一条链接或一份文件")
    run = store.get_run(rid) or {}
    if not run:
        raise HTTPException(404, "找不到该运行")
    if run.get("status") != "waiting_input":
        raise HTTPException(409, "该运行不在等待补充材料状态")
    with jobs._LOCK:
        job = jobs._JOBS.get(rid)
        busy = bool(job and job.get("status") in ("queued", "running"))
    if busy or store.lease_alive("run", rid):
        raise HTTPException(409, "该运行仍在执行中，请稍后")
    note = str(data.get("note") or "").strip()[:80]
    fetched_at = time.strftime("%Y-%m-%d %H:%M:%S")
    docs = []
    for u in urls:
        title = note or u
        if not note and u.lower().endswith(".pdf"):
            title = u.rsplit("/", 1)[-1][:200] or u
        docs.append({
            "id": "D" + hashlib.md5(u.encode("utf-8", "ignore")).hexdigest()[:10],
            "run_id": rid, "entity_key": run.get("entity_key") or "",
            "kind": "manual", "title": title, "url": u,
            "source": "人工补充", "published_at": "",
            "fetched_at": fetched_at, "evidence_level": "title",
        })
    file_docs, skipped = _file_docs(rid, run.get("entity_key") or "", files)
    docs.extend(file_docs)
    if not docs:
        raise HTTPException(400, "没有可用的补充材料：" + "；".join(skipped[:3]))
    store.add_documents(docs)
    store.add_audit(run.get("entity_key") or "", rid, "supply_input", str(len(docs)),
                    reason=f"补充链接 {len(urls)} 条 / 文件 {len(file_docs)} 份并继续",
                    actor="业务用户")
    try:
        params = json.loads(run.get("params") or "{}")
    except Exception:
        params = {}
    params = _restrict_sources(params)
    job = jobs._new_job(rid, run.get("company") or "")
    jobs.attach_run(rid)
    with jobs._LOCK:
        jobs._JOBS[rid] = job
    threading.Thread(target=jobs._worker,
                     args=(job, jobs._cfg_from_params(params)),
                     kwargs={"resume": True}, daemon=True).start()
    return {"run_id": rid, "status": "queued", "added": len(docs),
            "from_step": 3, "skipped": skipped}
