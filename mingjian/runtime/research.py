"""研究任务：把在册技能按模板串成可审计的多步任务。

约束：
  · 模板与步骤固定，模型不参与选工具与规划；
  · 每步的输入、输出摘要与用时逐步落库，页面可回看；
  · 取消在步骤边界生效；已完成的步骤保留，续跑只补未完成或失败的；
  · 技能执行仍走 services.skills，参数校验与副作用声明保持单一入口。
"""
from __future__ import annotations

import json
import threading
import time
import uuid

from ..config import OUT_DIR
from ..core.log import get as _get_logger
from ..infra import store
from ..services import metrics, skills

LOG = _get_logger("research")

STATUS_TEXT = {"queued": "排队中", "running": "运行中", "done": "已完成",
               "failed": "失败", "cancelled": "已取消"}

_MAX_STEP_DATA = 24000       # 单步输出落库上限（字符），超出只留预览
_PUSH_MAX = 1200             # 推送摘要上限，与报告摘要同一家机器人的长度尺度
_TERMINAL = ("done", "failed", "cancelled")

_ACTIVE: dict[str, threading.Event] = {}
_LOCK = threading.Lock()


# ---------------------------------------------------------------- 参数与模板

def _p(kind: str, desc: str, *, required: bool = False, min: float | None = None,
       max: float | None = None, max_len: int | None = None, default=None) -> dict:
    d = {"type": kind, "desc": desc, "required": required}
    if min is not None:
        d["min"] = min
    if max is not None:
        d["max"] = max
    if max_len is not None:
        d["max_len"] = max_len
    if default is not None:
        d["default"] = default
    return d


def _validate(schema: dict, args: dict) -> dict:
    """与 skills._validate 同口径的轻量校验：只覆盖模板用到的 string/number。"""
    if not isinstance(args, dict):
        raise ValueError("params 必须是对象")
    unknown = [k for k in args if k not in schema]
    if unknown:
        raise ValueError(f"未知参数：{'、'.join(unknown)}")
    out = {}
    for name, spec in schema.items():
        val = args.get(name)
        if val is None or (isinstance(val, str) and not val.strip()):
            if spec.get("default") is not None:
                out[name] = spec["default"]
                continue
            if spec.get("required"):
                raise ValueError(f"缺少参数：{name}")
            continue
        if spec["type"] == "string":
            if not isinstance(val, str):
                raise ValueError(f"参数 {name} 应为字符串")
            val = val.strip()
            if spec.get("max_len") and len(val) > spec["max_len"]:
                raise ValueError(f"参数 {name} 超过 {spec['max_len']} 字")
        else:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"参数 {name} 应为数字")
            if spec.get("min") is not None and val < spec["min"]:
                raise ValueError(f"参数 {name} 不能小于 {spec['min']}")
            if spec.get("max") is not None and val > spec["max"]:
                raise ValueError(f"参数 {name} 不能大于 {spec['max']}")
            val = int(val)
        out[name] = val
    return out


def _metric_name(k: str) -> str:
    return next((i["name"] for i in metrics.INDICATORS if i["k"] == k), k)


def _company_brief_steps(p: dict) -> list[dict]:
    company = p["company"]
    steps = [{"key": "entity", "title": "主体识别", "skill": "entity.resolve",
              "args": {"company": company}}]
    for k in ("revenue", "profit", "gm"):
        steps.append({"key": f"metric:{k}", "title": f"指标 · {_metric_name(k)}",
                      "skill": "metric.query",
                      "args": {"company": company, "metric": k, "periods": 4}})
    steps.append({"key": "news", "title": "近期资讯", "skill": "news.collect",
                  "args": {"company": company, "days": int(p.get("days") or 30)}})
    steps.append({"key": "memory", "title": "记忆参考", "skill": "memory.recall",
                  "args": {"query": company, "limit": 6}})
    return steps


def _policy_match_steps(p: dict) -> list[dict]:
    keyword = p["keyword"]
    return [
        {"key": "policy", "title": "政策材料扫描", "skill": "policy.scan", "args": {}},
        {"key": "memory", "title": "记忆参考", "skill": "memory.recall",
         "args": {"query": keyword, "limit": 6}},
    ]


def _competitor_steps(p: dict) -> list[dict]:
    products = p["products"]
    return [
        {"key": "discover", "title": "竞品线索", "skill": "discover.competitors",
         "args": {"products": products, "region": p.get("region") or "",
                  "days": 180, "limit": 10}},
        {"key": "memory", "title": "记忆参考", "skill": "memory.recall",
         "args": {"query": products, "limit": 6}},
    ]


# ---------------------------------------------------------------- 成稿

def _item(text: str, url: str = "") -> dict:
    return {"text": text, "url": url} if url else {"text": text}


def _sec(title: str, items: list[dict]) -> dict:
    return {"title": title, "items": [x for x in items if x and x.get("text")]}


def _memory_items(raw: dict) -> list[dict]:
    d = raw.get("memory") or {}
    return [_item(f"（{it.get('kind_label') or it.get('kind') or '备注'}）{it.get('content') or ''}")
            for it in (d.get("items") or [])[:5]]


def _gaps(steps: list[dict]) -> list[dict]:
    out = []
    for s in steps:
        if s.get("key") == "compose" or s.get("status") == "ok":
            continue
        if s.get("status") == "pending":
            continue
        out.append(
            _item(f"{s.get('title') or s.get('key')}：{s.get('error') or '未完成'}"))
    return out


def _company_brief_compose(p: dict, raw: dict, steps: list[dict]) -> dict:
    company = p["company"]
    sections = []

    ent_d = raw.get("entity") or {}
    ent = ent_d.get("entity") or {}
    if "entity" not in raw:
        items = [_item("主体识别未完成，详见数据缺口。")]
    elif ent_d.get("found"):
        name = ent.get("short_name") or ent.get("name") or company
        tag = " · ".join(x for x in (ent.get("code"), ent.get("market")) if x)
        items = [_item(f"{name}{('（' + tag + '）') if tag else ''}")]
        if ent.get("full_name") and ent["full_name"] != name:
            items.append(_item(ent["full_name"]))
    else:
        items = [_item("未识别到上市主体，按非上市企业处理：后续只有资讯与记忆，没有公告与财务指标。")]
    sections.append(_sec("主体", items))

    metrics_items, gaps = [], []
    for key in [k for k in raw if k.startswith("metric:")]:
        d = raw.get(key) or {}
        name = (d.get("metric") or {}).get(
            "name") or _metric_name(key.split(":", 1)[1])
        if d.get("ok") and d.get("rows"):
            r = d["rows"][0]
            yoy = ""
            if r.get("yoy") is not None:
                yoy = f"，同比 {float(r['yoy']):+.2f}%"
            metrics_items.append(_item(
                f"{name}：{r.get('value')}{r.get('unit') or ''}（{r.get('period') or ''}{yoy}）"))
            cal = (d.get("metric") or {}).get("caliber")
            if cal:
                metrics_items.append(_item("口径：" + cal))
        else:
            gaps.append(f"{name}：{d.get('error') or '未取到数据'}")
    if metrics_items:
        sections.append(_sec("关键指标", metrics_items))

    news = raw.get("news") or {}
    news_items = [
        _item(f"近 {p.get('days') or 30} 天命中 {news.get('count', 0)} 条，展示前若干条")]
    for it in (news.get("items") or [])[:6]:
        meta = " · ".join(x for x in (it.get("source"),
                          (it.get("published_at") or "")[:10]) if x)
        news_items.append(_item(f"{it.get('title') or '（无标题）'}{('（' + meta + '）') if meta else ''}",
                                it.get("url") or ""))
    sections.append(_sec("近期资讯", news_items))

    mem_items = _memory_items(raw)
    if mem_items:
        sections.append(_sec("记忆参考", mem_items))

    missing = [x for x in gaps] + [x["text"] for x in _gaps(steps)]
    if missing:
        sections.append(_sec("数据缺口", [_item(x) for x in missing]))
    return {"sections": sections, "template": "company_brief",
            "title": f"公司速览 · {company}", "generated_at": store.now()}


def _policy_match_compose(p: dict, raw: dict, steps: list[dict]) -> dict:
    keyword = p["keyword"]
    d = raw.get("policy") or {}
    docs = d.get("docs") or []
    kw = keyword.casefold()
    hits = [x for x in docs if kw in (
        (x.get("title") or "") + " " + (x.get("body") or "")).casefold()]
    hit_items = []
    for doc in hits[:8]:
        meta = " · ".join(x for x in (doc.get("source"),
                          (doc.get("published_at") or "")[:10]) if x)
        hit_items.append(_item(f"{doc.get('title') or '（无标题）'}{('（' + meta + '）') if meta else ''}",
                               doc.get("url") or ""))
    sections = [
        _sec("命中政策", hit_items or [_item(
            f"materials 目录里没有命中「{keyword}」的政策：可先导入原文，或换一个更通用的关键词。")]),
        _sec(
            "扫描范围", [_item(f"扫描 {d.get('files', 0)} 个政策文件；关键词「{keyword}」按标题与正文匹配。")]),
    ]
    mem_items = _memory_items(raw)
    if mem_items:
        sections.append(_sec("记忆参考", mem_items))
    gaps = _gaps(steps)
    if gaps:
        sections.append(_sec("数据缺口", gaps))
    return {"sections": sections, "template": "policy_match",
            "title": f"政策匹配 · {keyword}", "generated_at": store.now()}


def _competitor_compose(p: dict, raw: dict, steps: list[dict]) -> dict:
    products = p["products"]
    d = raw.get("discover") or {}
    cands = d.get("candidates") or []
    items = []
    for c in cands[:8]:
        tag = (f"已上市 {c.get('code')}" if c.get(
            "listed") and c.get("code") else "未上市")
        ev = c.get("evidence") or {}
        items.append(_item(
            f"{c.get('name') or '（未知）'}（{tag}）· 近 {c.get('count', 0)} 篇资讯",
            ev.get("url") or ""))
    sections = [_sec("候选竞品", items or [_item(
        f"没有抽到可信候选：品类词「{products}」可能太泛，或近期报道未点名具体企业。")])]

    notes = [_item(f"读 {d.get('fetched', 0)} 篇正文，扫描 {d.get('scanned', 0)} 篇；检索词 "
                   f"{'、'.join(d.get('queries') or []) or '—'}。")]
    notes += [_item(n) for n in (d.get("notes") or [])[:4]]
    sections.append(_sec("检索说明", notes))

    mem_items = _memory_items(raw)
    if mem_items:
        sections.append(_sec("记忆参考", mem_items))
    gaps = _gaps(steps)
    if gaps:
        sections.append(_sec("数据缺口", gaps))
    return {"sections": sections, "template": "competitor_leads",
            "title": f"竞品线索 · {products}", "generated_at": store.now()}


_TEMPLATES: dict[str, dict] = {
    "company_brief": {
        "title": "公司速览",
        "desc": "主体识别 → 三项指标 → 近期资讯 → 记忆参考，产出一页式速览。",
        "flow": "主体 → 指标 ×3 → 资讯 → 记忆 → 成稿",
        "params": {
            "company": _p("string", "公司名称，可填简称", required=True, max_len=60),
            "days": _p("number", "资讯回溯天数", min=7, max=365, default=30),
        },
        "build": _company_brief_steps,
        "compose": _company_brief_compose,
    },
    "policy_match": {
        "title": "政策匹配",
        "desc": "扫描 materials 政策原文，按关键词筛出命中项，并带上已有记忆。",
        "flow": "政策扫描 → 记忆 → 成稿",
        "params": {
            "keyword": _p("string", "关键词（产品、行业或政策主题）", required=True, max_len=40),
        },
        "build": _policy_match_steps,
        "compose": _policy_match_compose,
    },
    "competitor_leads": {
        "title": "竞品线索",
        "desc": "用主营产品词反查候选竞品，附命中文章与检索说明。",
        "flow": "竞品线索 → 记忆 → 成稿",
        "params": {
            "products": _p("string", "主营产品/品类词，逗号分隔", required=True, max_len=120),
            "region": _p("string", "区域限定（可选）", max_len=40),
        },
        "build": _competitor_steps,
        "compose": _competitor_compose,
    },
}


def templates() -> list[dict]:
    """给页面看的模板清单：不含 build/compose。"""
    return [{"id": k, "title": v["title"], "desc": v["desc"], "flow": v["flow"],
             "params": v["params"]} for k, v in _TEMPLATES.items()]


def normalize(template: str, params: dict | None = None) -> tuple[dict, dict]:
    """校验模板与参数，返回（模板定义，规范化参数）；页面与定时任务共用同一入口。"""
    spec = _TEMPLATES.get((template or "").strip())
    if not spec:
        raise ValueError(f"未知研究模板：{template}")
    return spec, _validate(spec["params"], params or {})


# ---------------------------------------------------------------- 导出与推送

def export_md(task: dict) -> str:
    """成稿导出为 Markdown：板块与页面同序，链接保留在括号里便于纯文本阅读。"""
    res = task.get("result") or {}
    title = res.get("title") or task.get("title") or "研究任务"
    lines = [f"# {title}", "",
             f"任务编号 {task.get('id')} · 模板 {task.get('template')} · "
             f"状态 {STATUS_TEXT.get(task.get('status'), task.get('status'))} · "
             f"成稿于 {res.get('generated_at') or task.get('finished_at') or '—'}", ""]
    for sec in res.get("sections") or []:
        lines += [f"## {sec.get('title') or '—'}", ""]
        for it in sec.get("items") or []:
            text = str(it.get("text") or "").strip()
            if not text:
                continue
            url = it.get("url") or ""
            lines.append(f"- {text}" + (f"（{url}）" if url else ""))
        lines.append("")
    if task.get("error"):
        lines += [f"> 失败原因：{task['error']}", ""]
    lines += ["---", "",
              f"*本成稿由明鉴研究助理按固定模板生成。任务编号 {task.get('id')}，"
              "每步输入输出可在研究助理页回看。*"]
    return "\n".join(lines)


def digest(task: dict, base_url: str = "") -> tuple[str, str]:
    """推送摘要：标题 + 纯文本，只带各板块前两条与缺口计数，正文以成稿为准。"""
    res = task.get("result") or {}
    lines = [f"{task.get('title') or '研究任务'}（{task.get('id')}）", ""]
    gaps = 0
    for sec in res.get("sections") or []:
        items = [str(it.get("text") or "").strip()
                 for it in sec.get("items") or []]
        items = [x for x in items if x]
        if not items:
            continue
        if sec.get("title") == "数据缺口":
            gaps = len(items)
            continue
        lines.append(f"{sec.get('title')}：")
        lines += [f"· {x}" for x in items[:2]]
        lines.append("")
    if gaps:
        lines.append(f"数据缺口 {gaps} 项，详见成稿。")
    if base_url:
        lines.append(f"详情：{base_url.rstrip('/')}/research-assistant")
    text = "\n".join(lines)
    if len(text) > _PUSH_MAX:
        text = text[:_PUSH_MAX - 10] + "\n…（已截断）"
    return f"【明鉴】{(task.get('title') or '研究任务')[:40]}", text


def _after_done(task: dict) -> None:
    """完成后的产物：成稿落盘；定时任务在自动推送开启时推给所有启用渠道。

    推送失败只记日志，不能把已完成的任务拖成失败。
    """
    if task.get("status") != "done" or not task.get("result"):
        return
    try:
        path = OUT_DIR / f"研究任务_{task['id']}.md"
        path.write_text(export_md(task), encoding="utf-8")
    except Exception as e:  # noqa: BLE001 —— 落盘失败不影响任务完成
        LOG.warning("研究成稿落盘失败 %s：%s", task.get("id"), e)
    if task.get("source") != "schedule":
        return
    try:
        from ..infra import push
        if not push.auto_enabled():
            return
        title, text = digest(task, push.base_url())
        results = push.send_all(title, text)
        ok = sum(1 for r in results if r.get("ok"))
        store.add_audit("", task["id"], "research_push", task.get("template") or "",
                        reason=f"定时研究自动推送 {ok}/{len(results)}", actor="Agent")
        LOG.info("研究成稿推送 %s：%d/%d 个渠道", task["id"], ok, len(results))
    except Exception as e:  # noqa: BLE001 —— 渠道错误不改变任务状态
        LOG.warning("研究成稿推送失败 %s：%s", task.get("id"), e)


# ---------------------------------------------------------------- 执行

def _title(spec: dict, params: dict) -> str:
    for k in ("company", "keyword", "products"):
        if params.get(k):
            return f"{spec['title']} · {params[k]}"
    return spec["title"]


def _clip(data):
    """单步输出落库前截断：完整数据只在本线程内存里供成稿使用。"""
    if data is None:
        return None
    try:
        text = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        return {"preview": str(data)[:_MAX_STEP_DATA]}
    if len(text) <= _MAX_STEP_DATA:
        return data
    return {"truncated": True, "chars": len(text), "preview": text[:_MAX_STEP_DATA]}


def _summarize(skill: str, data: dict) -> str:
    data = data or {}
    try:
        if skill == "entity.resolve":
            ent = data.get("entity") or {}
            if data.get("found"):
                tag = " · ".join(x for x in (
                    ent.get("code"), ent.get("market")) if x)
                return f"已识别：{ent.get('short_name') or ent.get('name') or '—'}" + (f"（{tag}）" if tag else "")
            return "未识别到上市主体，按非上市处理"
        if skill == "metric.query":
            rows = data.get("rows") or []
            if data.get("ok") and rows:
                r = rows[0]
                return f"最新 {r.get('period') or '—'}：{r.get('value')}{r.get('unit') or ''}"
            return data.get("error") or "未取到数据"
        if skill == "news.collect":
            return f"命中 {data.get('count', 0)} 条资讯"
        if skill == "memory.recall":
            return f"{data.get('count', 0)} 条记忆命中"
        if skill == "policy.scan":
            return f"扫描 {data.get('files', 0)} 个政策文件"
        if skill == "discover.competitors":
            return f"{len(data.get('candidates') or [])} 个候选，读 {data.get('fetched', 0)} 篇正文"
    except Exception:  # noqa: BLE001
        pass
    return "完成"


def start(template: str, params: dict | None = None, source: str = "") -> dict:
    """校验模板与参数，落一条件务并异步启动。source=schedule 表示定时创建。"""
    spec, argv = normalize(template, params)
    steps = spec["build"](argv)
    steps.append({"key": "compose", "title": "汇总成稿",
                 "skill": "compose", "args": {}})
    for s in steps:
        s.setdefault("args", {})
        s.update(status="pending", elapsed_ms=0,
                 summary="", data=None, error="")
    task = {
        "id": "RT" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4].upper(),
        "template": (template or "").strip(), "title": _title(spec, argv), "status": "queued",
        "params": argv, "steps": steps, "result": None, "source": source or "", "error": "",
        "created_at": store.now(), "finished_at": None,
    }
    store.create_research_task(task)
    try:
        store.touch_lease("research", task["id"], store.WORKER_ID)
    except Exception as e:  # noqa: BLE001
        LOG.warning("研究任务租约写入失败 %s：%s", task["id"], e)
    _launch(task["id"])
    return get(task["id"]) or task


def get(tid: str):
    return store.get_research_task((tid or "").strip())


def listing(limit: int = 20) -> list[dict]:
    return store.list_research_tasks(max(1, min(50, int(limit or 20))))


def active_ids() -> list[str]:
    """本进程正在跑的研究任务；心跳线程据此续约，多副本重启时不被误判。"""
    with _LOCK:
        return list(_ACTIVE)


def cancel(tid: str):
    """取消只置信号：当前步骤跑完即停，已完成的步骤与输出保留。"""
    task = get(tid)
    if not task:
        raise ValueError("研究任务不存在")
    if task["status"] not in ("queued", "running"):
        raise ValueError("只有排队或运行中的任务可以取消")
    with _LOCK:
        ev = _ACTIVE.get(task["id"])
        if ev:
            ev.set()
    try:
        # 任务可能在另一个副本里跑，写一份数据库取消标记供它在步骤边界读取
        store.request_cancel(task["id"])
    except Exception as e:  # noqa: BLE001
        LOG.warning("研究任务取消信号写入失败 %s：%s", task["id"], e)
    task["status"] = "cancelled"
    task["finished_at"] = store.now()
    store.save_research_task(task)
    return get(task["id"])


def resume(tid: str):
    """续跑：保留已完成步骤，只重置未完成与失败的；仍在跑的线程不允许重入。"""
    task = get(tid)
    if not task:
        raise ValueError("研究任务不存在")
    if task["status"] not in ("cancelled", "failed"):
        raise ValueError("只有已取消或失败的任务可以续跑")
    with _LOCK:
        if task["id"] in _ACTIVE:
            raise ValueError("任务仍在收尾，请稍后再续跑")
    if store.lease_alive("research", task["id"]):
        raise ValueError("任务仍在其它进程收尾，请稍后再续跑")
    for s in task["steps"]:
        if s.get("status") in ("running", "fail"):
            s["status"] = "pending"
            s["error"] = ""
    task["status"] = "queued"
    task["error"] = ""
    task["finished_at"] = None
    store.save_research_task(task)
    try:
        store.clear_cancel(task["id"])
        store.touch_lease("research", task["id"], store.WORKER_ID)
    except Exception as e:  # noqa: BLE001
        LOG.warning("研究任务续跑租约失败 %s：%s", task["id"], e)
    _launch(task["id"])
    return get(task["id"])


def _launch(tid: str) -> None:
    with _LOCK:
        if tid in _ACTIVE:
            return
        ev = threading.Event()
        _ACTIVE[tid] = ev
    threading.Thread(target=_run, args=(tid, ev), daemon=True,
                     name=f"research-{tid}").start()


def _stopped(tid: str, ev: threading.Event) -> bool:
    """本地事件或跨进程取消标记任一命中即停；步骤边界才查库，开销有限。"""
    if ev.is_set():
        return True
    try:
        return store.cancel_requested(tid)
    except Exception:  # noqa: BLE001
        return False


def _run(tid: str, ev: threading.Event) -> None:
    try:
        task = store.get_research_task(tid)
        if not task:
            return
        if _stopped(tid, ev):              # 启动前就被取消：不覆盖已落库的取消状态
            return
        spec = _TEMPLATES.get(task["template"])
        if not spec:
            task.update(status="failed", error="模板已下线",
                        finished_at=store.now())
            store.save_research_task(task)
            return

        task["status"] = "running"
        task["finished_at"] = None
        store.save_research_task(task)

        # 续跑时从已完成的步骤取回输出；被截断的预览也够成稿兜底
        raw = {s["key"]: s.get("data") for s in task["steps"]
               if s.get("status") == "ok" and s.get("data") is not None}
        for step in task["steps"]:
            if _stopped(tid, ev):
                break
            if step.get("status") == "ok":
                continue
            step["status"] = "running"
            step["error"] = ""
            store.save_research_task(task)
            t0 = time.time()
            if step["skill"] == "compose":
                result = spec["compose"](task["params"], raw, task["steps"])
                step["data"] = result
                step["summary"] = f"{len(result.get('sections') or [])} 个板块"
                step["status"] = "ok"
                task["result"] = result
            else:
                try:
                    res = skills.run(step["skill"], step["args"])
                except ValueError as e:
                    res = {"ok": False, "error": str(e)}
                step["elapsed_ms"] = int(res.get("elapsed_ms")
                                         or (time.time() - t0) * 1000)
                if res.get("ok"):
                    data = res.get("data")
                    raw[step["key"]] = data
                    step["data"] = _clip(data)
                    step["summary"] = _summarize(step["skill"], data)
                    step["status"] = "ok"
                else:
                    step["status"] = "fail"
                    step["error"] = (res.get("error") or "执行失败")[:300]
                    step["summary"] = "失败：" + step["error"][:80]
            store.save_research_task(task)
            if _stopped(tid, ev):
                break

        task["finished_at"] = store.now()
        if _stopped(tid, ev):
            task["status"] = "cancelled"
        else:
            ok = any(s.get("status") == "ok" for s in task["steps"])
            task["status"] = "done" if ok else "failed"
            if not ok:
                task["error"] = "所有步骤均失败"
        store.save_research_task(task)
        _after_done(task)
    except Exception as e:  # noqa: BLE001
        LOG.exception("研究任务异常 %s", tid)
        try:
            task = store.get_research_task(tid)
            if task:
                for s in task.get("steps") or []:
                    if s.get("status") == "running":
                        s["status"] = "fail"
                        s["error"] = s.get("error") or "任务异常中断"
                task.update(status="failed", error=f"{type(e).__name__}: {e}"[:300],
                            finished_at=store.now())
                store.save_research_task(task)
        except Exception:  # noqa: BLE001
            LOG.exception("研究任务失败状态落库失败 %s", tid)
    finally:
        # 先删租约再摘活跃标记：不在 _ACTIVE 即代表本进程已收尾，续跑不会撞上残留租约
        try:
            store.drop_lease("research", tid)
            store.clear_cancel(tid)
        except Exception as e:  # noqa: BLE001
            LOG.warning("研究任务租约清理失败 %s：%s", tid, e)
        with _LOCK:
            _ACTIVE.pop(tid, None)
