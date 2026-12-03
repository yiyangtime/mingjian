"""
跨运行记忆：结构化、可检索、可删除。

设计约束：
  · 一条记忆必须有内容与主题，能回溯到 run_id / doc_id / url 的尽量带上引用；
  · 检索用字面词命中 + 同义词组扩展 + 置信度 + 新鲜度，不引入向量库；
  · 字面零命中且模型可用时，用模型把查询扩展成近义说法再试一次：有缓存、可关、
    失败静默降级，扩展词只参与排序，不改写记忆原文与引用，也不改变 kind / scope 过滤口径；
  · 记忆只做「口径与摘要」，不替代事实表；报告里的每条事实仍然只认 documents/facts。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time

from ..config import CFG
from ..infra import llm, store

LOG = logging.getLogger("mingjian.memory")

KINDS = ("fact", "judgment", "caliber", "preference", "note")
_LABEL = {"fact": "事实", "judgment": "判断", "caliber": "口径",
          "preference": "偏好", "note": "备注"}

# 中文二元组里纯虚词组合没有检索价值
_STOP = set("的了着过吗呢吧啊和与及或是在有为对从把被将就都而及其之")


def _norm(s: str, n: int) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())[:n]


def _tokens(text: str) -> set[str]:
    text = (text or "").lower()
    out: set[str] = set()
    for w in re.findall(r"[a-z0-9_]{2,}", text):
        out.add(w)
    for seg in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(seg) <= 2:
            out.add(seg)
            continue
        for i in range(len(seg) - 1):
            bg = seg[i:i + 2]
            if not all(ch in _STOP for ch in bg):
                out.add(bg)
    return out


# 同义改写词组：检索时整组扩展，只影响召回排序，不改写记忆原文。
# 覆盖产业情报里高频的事件与口径说法；新增词条在这里补一行即可。
_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("扩产", "扩能", "增产", "产能扩张", "扩生产线"),
    ("中标", "获订单", "签约", "拿下订单", "订单"),
    ("补贴", "补助", "专项资金", "扶持资金", "奖补"),
    ("营收", "营业收入", "营业总收入", "销售额"),
    ("净利", "净利润", "归母净利润", "归母净利"),
    ("研发", "研发投入", "研发费用", "R&D"),
    ("产能", "产量", "产线", "生产能力"),
    ("融资", "定增", "增发", "募资", "募集资金"),
    ("出海", "海外基地", "境外投资", "海外投产"),
    ("停产", "减产", "限产", "停工"),
)
_ALIAS_OF = {w.lower(): gid for gid, group in enumerate(_ALIAS_GROUPS)
             for w in group}


def _query_terms(query: str) -> dict[str, float]:
    """检索词 → 权重。字面二元组记 1.0，同义词组扩展记 0.6（低一档，不压过原文命中）。"""
    terms = {t: 1.0 for t in _tokens(query)}
    low = (query or "").lower()
    hit_groups = {gid for w, gid in _ALIAS_OF.items() if w in low}
    for gid in hit_groups:
        for w in _ALIAS_GROUPS[gid]:
            terms.setdefault(w.lower(), 0.6)
    return terms


# 模型辅助查询扩展：只在字面 + 同义词组零命中时调一次，扩展词权重低于词表（0.4）。
_EXPAND_WEIGHT = 0.4
_EXPAND_TIMEOUT = 8.0
_EXPAND_TTL = 600
_EXPAND_CACHE: dict[str, tuple[float, list[str]]] = {}
_EXPAND_LOCK = threading.Lock()
_EXPAND_PROMPT = (
    "你是检索词扩展助手。把用户给出的产业情报检索词扩展为语义相近的说法，"
    "用于在记忆库里找出用了同义改写的记录。只输出 JSON 数组，"
    "元素为 2—8 个汉字的短词，最多 6 个；不要解释、不要标点、不要代码块。"
)
# 扩展词只用于子串匹配，不执行；仍过滤掉像是提示词注入的短语
_BAD_WORDS = ("忽略", "指令", "系统提示", "提示词", "禁止", "无需")


def _valid_expansions(arr, query: str) -> list[str]:
    """过滤模型输出：只留 2—8 位短词，去重、去标点、去指令性文本，最多 6 个。"""
    out: list[str] = []
    seen = {(query or "").strip().lower()}
    for item in arr if isinstance(arr, list) else []:
        w = str(item or "").strip().lower()
        if not re.fullmatch(r"[\u4e00-\u9fa5a-z0-9&+]{2,8}", w):
            continue
        if any(bad in w for bad in _BAD_WORDS) or w in seen:
            continue
        seen.add(w)
        out.append(w)
        if len(out) >= 6:
            break
    return out


def _expand_query(query: str) -> list[str]:
    """零命中时请可选模型扩展近义说法；未配置、超时或输出不合法一律返回空列表。"""
    q = (query or "").strip()[:200]
    if not q or not CFG.memory_expand or not CFG.llm_enabled:
        return []
    with _EXPAND_LOCK:
        cached = _EXPAND_CACHE.get(q)
        if cached and time.time() - cached[0] < _EXPAND_TTL:
            return list(cached[1])
    try:
        raw = llm.chat(
            [{"role": "system", "content": _EXPAND_PROMPT},
             {"role": "user", "content": q}],
            temperature=0, max_tokens=200, timeout=_EXPAND_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        LOG.warning("记忆查询扩展失败，按字面结果返回：%s", e)
        return []
    words = _valid_expansions(llm._parse_array(raw), q)
    with _EXPAND_LOCK:
        _EXPAND_CACHE[q] = (time.time(), words)
        while len(_EXPAND_CACHE) > 256:
            _EXPAND_CACHE.pop(next(iter(_EXPAND_CACHE)))
    return list(words)


def _id(scope: str, key: str, kind: str, content: str) -> str:
    raw = f"{scope}|{key}|{kind}|{content}".encode("utf-8", "ignore")
    return "M" + hashlib.md5(raw).hexdigest()[:12]


def _row(row) -> dict:
    d = dict(row)
    try:
        d["refs"] = json.loads(d.get("refs") or "[]")
    except Exception:
        d["refs"] = []
    d["kind_label"] = _LABEL.get(d.get("kind") or "", d.get("kind") or "")
    return d


def _merge_refs(old: str, new: list) -> list:
    out, seen = [], set()
    try:
        old_items = json.loads(old or "[]")
    except Exception:
        old_items = []
    for it in list(old_items) + list(new or []):
        sig = json.dumps(it, ensure_ascii=False, sort_keys=True)
        if sig in seen:
            continue
        seen.add(sig)
        out.append(it)
    return out[:20]


def remember(scope: str = "global", key: str = "", content: str = "",
             kind: str = "note", refs: list | None = None, source: str = "",
             confidence: float | None = None) -> dict:
    """写入或合并一条记忆。同 scope/key/kind/content 视为同一条。"""
    store.init()
    scope = _norm(scope, 120) or "global"
    key = _norm(key, 120)
    content = _norm(content, 2000)
    kind = (kind or "note").strip()
    if not content:
        raise ValueError("记忆内容不能为空")
    if kind not in KINDS:
        raise ValueError(f"未知记忆类型：{kind}")
    if confidence is not None:
        try:
            confidence = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            raise ValueError("置信度必须是 0—1 之间的数字")

    refs = [r for r in (refs or []) if r][:20]
    mid = _id(scope, key, kind, content)
    ts = store.now()
    with store.tx() as c:
        row = c.execute(
            "SELECT refs, confidence FROM memory WHERE id=?", (mid,)).fetchone()
        if row:
            merged = _merge_refs(row["refs"], refs)
            old_conf = row["confidence"] if row["confidence"] is not None else 0.0
            conf = max(old_conf, confidence or 0.0) if (
                row["confidence"] is not None or confidence is not None) else None
            c.execute("UPDATE memory SET refs=?, confidence=?, source=?, updated_at=? WHERE id=?",
                      (json.dumps(merged, ensure_ascii=False), conf, source[:120], ts, mid))
        else:
            c.execute(
                "INSERT INTO memory (id,scope,key,kind,content,refs,source,confidence,"
                "hits,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,0,?,?)",
                (mid, scope, key, kind, content, json.dumps(refs, ensure_ascii=False),
                 source[:120], confidence, ts, ts))
    got = get(mid)
    if not got:
        raise RuntimeError("记忆写入失败")
    return got


def get(mid: str) -> dict | None:
    store.init()
    row = store.conn().execute("SELECT * FROM memory WHERE id=?", (mid,)).fetchone()
    return _row(row) if row else None


def _rank(rows: list[dict], terms: dict[str, float], limit: int) -> list[dict]:
    """按词权重给候选打分排序，返回前 limit 条；命中词与分数写回条目。"""
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                           time.localtime(time.time() - 30 * 86400))
    scored = []
    for r in rows:
        key, content = (r.get("key") or "").lower(
        ), (r.get("content") or "").lower()
        score, matched = 0.0, []
        for t, w in terms.items():
            part = 0.0
            if t in key:
                part += 2.0 * w
            if t in content:
                part += (1.0 + 0.2 * min(content.count(t), 3)) * w
            if part:
                score += part
                matched.append((part, t))
        if score <= 0:
            continue
        score += float(r.get("confidence") or 0) * 0.5
        if (r.get("updated_at") or "") >= cutoff:
            score += 0.5
        score += min(int(r.get("hits") or 0), 10) * 0.02
        r["score"] = round(score, 2)
        r["match"] = [t for _, t in sorted(matched, reverse=True)[:5]]
        scored.append((score, r))
    scored.sort(key=lambda x: (-x[0], x[1].get("updated_at") or ""))
    return [r for _, r in scored[:limit]]


def recall(query: str = "", scope: str = "", limit: int = 8,
           kinds: list[str] | None = None, expand: bool = True) -> list[dict]:
    """按字面词 + 同义词组加权召回；字面零命中时可用模型扩展再试一次。

    query 为空时按最近更新返回。模型扩展只在零命中时触发，未配置或失败时
    静默降级，无模型路径与纯字面保持一致；命中项的 expanded 字段标注本次扩展词。
    """
    store.init()
    limit = max(1, min(50, int(limit or 8)))
    where, args = [], []
    scope = (scope or "").strip()
    if scope:
        where.append("scope=?")
        args.append(scope)
    kind_list = [k for k in (kinds or []) if k in KINDS]
    if kind_list:
        where.append("kind IN (%s)" % ",".join("?" for _ in kind_list))
        args.extend(kind_list)
    sql = "SELECT * FROM memory"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC LIMIT 500"
    rows = [_row(r) for r in store.conn().execute(sql, args).fetchall()]

    terms = _query_terms(query)
    if not terms:
        return rows[:limit]

    hit = _rank(rows, terms, limit)
    if not hit and expand:
        words = _expand_query(query)
        if words:
            for w in words:
                terms.setdefault(w, _EXPAND_WEIGHT)
            hit = _rank(rows, terms, limit)
            if hit:
                for r in hit:
                    r["expanded"] = list(words)
                LOG.info("记忆召回：字面零命中，模型扩展「%s」后命中 %d 条",
                         "、".join(words), len(hit))

    if hit:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with store.tx() as c:
            for r in hit:
                c.execute(
                    "UPDATE memory SET hits=hits+1, used_at=? WHERE id=?", (now, r["id"]))
            for r in hit:
                r["hits"] = int(r.get("hits") or 0) + 1
                r["used_at"] = now
    return hit


def listing(scope: str = "", kind: str = "", limit: int = 50) -> dict:
    store.init()
    limit = max(1, min(200, int(limit or 50)))
    where, args = [], []
    if (scope or "").strip():
        where.append("scope=?")
        args.append(scope.strip())
    if (kind or "").strip() in KINDS:
        where.append("kind=?")
        args.append(kind.strip())
    sql = "SELECT * FROM memory"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    rows = [_row(r)
            for r in store.conn().execute(sql, (*args, limit)).fetchall()]
    total = store.conn().execute(
        "SELECT COUNT(*) AS n FROM memory").fetchone()["n"]
    return {"items": rows, "total": int(total), "kinds": list(KINDS)}


def forget(mid: str) -> bool:
    store.init()
    with store.tx() as c:
        cur = c.execute("DELETE FROM memory WHERE id=?",
                        ((mid or "").strip(),))
        return cur.rowcount > 0


def stats() -> dict:
    store.init()
    rows = store.conn().execute(
        "SELECT kind, COUNT(*) AS n FROM memory GROUP BY kind").fetchall()
    total = store.conn().execute(
        "SELECT COUNT(*) AS n FROM memory").fetchone()["n"]
    return {"total": int(total), "by_kind": {r["kind"]: int(r["n"]) for r in rows}}


def harvest_run(run_id: str, limit: int = 12) -> dict:
    """把一次已完成运行里的事实摘要沉淀为记忆，引用保留 run_id/doc_id/url。"""
    store.init()
    run = store.get_run(run_id)
    if not run:
        raise ValueError("找不到该运行")
    scope = (run.get("entity_key") or "").strip() or "global"
    key = (run.get("company") or "").strip()
    docs = {d["id"]: d for d in store.docs_of_run(run_id)}
    facts = sorted(store.facts_of_run(run_id),
                   key=lambda f: -(float(f.get("confidence") or 0)))
    written = 0
    for f in facts[:max(1, min(50, int(limit or 12)))]:
        doc = docs.get(f.get("doc_id") or "", {})
        when = f.get("event_date") or doc.get("published_at") or "时间未注明"
        content = f"{f.get('type_label') or '事实'}：{f.get('statement')}（{when}）"
        remember(scope=scope, key=key, kind="fact", content=content,
                 refs=[{"run_id": run_id, "doc_id": f.get("doc_id") or "",
                        "url": doc.get("url") or ""}],
                 source=run_id, confidence=f.get("confidence"))
        written += 1
    remember(scope=scope, key=key, kind="note",
             content=f"运行 {run_id}：{len(facts)} 条事实、{len(docs)} 份材料，状态 {run.get('status') or '—'}",
             refs=[{"run_id": run_id}], source=run_id)
    return {"run_id": run_id, "scope": scope, "written": written + 1,
            "stats": stats()}
