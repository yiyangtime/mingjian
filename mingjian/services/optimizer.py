"""离线候选评测、门禁与上线/回滚。

这里实现的是受控优化，不是在线自改：

    候选 JSON（只允许增量关键词）
      → 冻结评测集
      → 基线 / 候选在同一批样本上对照
      → 硬门禁 + 分片检查
      → 写入版本库并切换 active 指针
      → 下一轮运行读取新版本，历史运行记录原版本

候选不执行代码、不生成 SQL、不替换完整规则集。模型或人可以提出候选，
但是否上线只由离线评测和门禁决定；评测不过不会改动任何生效规则。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import time

from ..config import CFG, OUT_DIR
from ..infra import llm, optstore, tuning
from . import extract, searchterms

KIND = "event_rules"
KINDS = ("event_rules", "search_terms", "prompt_profile", "report_template")
MIN_CASES = 12
MIN_HOLDOUT = 4
MAX_KEYWORDS_PER_TYPE = 20
MAX_KEYWORDS_TOTAL = 60
MAX_KEYWORD_LEN = 40
MAX_RECALL_DROP = 0.15
MIN_MACRO_DELTA = -0.01
MAX_HOLDOUT_DROP = 0.02
MAX_OTHER_RATE_DELTA = 0.05
MAX_LABEL_SHIFT = 0.10

# 检索词候选走文档级召回门禁：命中率不降、噪声不升、新增词有依据
MIN_DOC_CASES = 8
MIN_DOC_HOLDOUT = 2
MAX_HIT_DROP = 0.02
MAX_NOISE_RISE = 0.05
MAX_DOC_HOLDOUT_DROP = 0.05

_ALLOWED_COMMON = {"kind", "version", "base_version", "description"}
_KIND_FIELDS = {
    "event_rules": {"add_keywords"},
    "search_terms": {"terms"},
    "prompt_profile": {"add_prompt_rules"},
    "report_template": {"template"},
}


def _split(value) -> str:
    s = str(value or "dev").strip().lower()
    if s not in ("dev", "holdout"):
        raise ValueError("评测样本的 split 只能是 dev 或 holdout")
    return s


def load_cases(path) -> list[dict]:
    """读取 JSON / JSONL 评测集。

    每条至少要有 title、expected；body 可选，split 为 dev 或 holdout。
    评测集是人工标注资产，不从这里生成标准答案。
    """
    p = pathlib.Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError(f"无法读取评测集：{p}（{type(e).__name__}）") from e
    if not text.strip():
        raise ValueError("评测集为空")
    items = None
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        items = payload["cases"]
    else:
        items = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as e:
                raise ValueError(f"评测集第 {lineno} 行不是合法 JSON") from e
            if not isinstance(item, dict):
                raise ValueError(f"评测集第 {lineno} 行必须是对象")
            items.append(item)
    if not isinstance(items, list) or not items:
        raise ValueError("评测集没有可用样本")

    out: list[dict] = []
    seen_ids: set[str] = set()
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {i} 条评测样本必须是对象")
        title = str(item.get("title") or "").strip()
        body = str(item.get("body") or "")[:4000]
        expected = str(item.get("expected") or item.get("label") or "").strip()
        if not title:
            raise ValueError(f"第 {i} 条评测样本缺少 title")
        if not expected or (expected not in extract.LABEL and expected != "other"):
            raise ValueError(f"第 {i} 条评测样本的 expected 不是合法事件类型")
        cid = str(item.get("id") or f"C{i:03d}").strip()
        if cid in seen_ids:
            raise ValueError(f"评测样本编号重复：{cid}")
        seen_ids.add(cid)
        out.append({"id": cid, "title": title[:300], "body": body,
                    "expected": expected, "split": _split(item.get("split"))})
    return out


def _clean_keywords(raw_add) -> dict[str, list[str]]:
    if not isinstance(raw_add, dict) or not raw_add:
        raise ValueError("候选必须提供非空的 add_keywords")
    add: dict[str, list[str]] = {}
    seen_words: set[str] = set()
    total = 0
    for key, words in raw_add.items():
        key = str(key or "").strip()
        if key == "other" or key not in extract.LABEL:
            raise ValueError(f"add_keywords 的事件类型不合法：{key}")
        if not isinstance(words, (list, tuple)) or not words:
            raise ValueError(f"{key} 的关键词必须是非空数组")
        if len(words) > MAX_KEYWORDS_PER_TYPE:
            raise ValueError(f"{key} 一次最多新增 {MAX_KEYWORDS_PER_TYPE} 个关键词")
        clean: list[str] = []
        for word in words:
            if not isinstance(word, str):
                raise ValueError(f"{key} 的关键词必须是字符串")
            w = word.strip()
            if not w or len(w) > MAX_KEYWORD_LEN or any(ch in w for ch in "\r\n\t"):
                raise ValueError(f"{key} 的关键词不合法：{word!r}")
            if w in seen_words:
                raise ValueError(f"关键词重复：{w}")
            seen_words.add(w)
            clean.append(w)
        total += len(clean)
        add[key] = clean
    if total > MAX_KEYWORDS_TOTAL:
        raise ValueError(f"候选关键词总数不能超过 {MAX_KEYWORDS_TOTAL}")
    return add


def validate_candidate(data: dict) -> dict:
    """只接受声明式增量候选，拒绝代码、完整替换和未知字段。

    四类候选各自只开放一个增量为入口：事件规则加关键词、检索词换词表、
    提示词加约束句、报告模板改标题/要点条数/已知局限。其他字段一律报错。
    """
    if not isinstance(data, dict):
        raise ValueError("候选必须是一个 JSON 对象")
    kind = str(data.get("kind") or "").strip()
    if kind not in KINDS:
        raise ValueError(f"候选 kind 必须是 {' / '.join(KINDS)}")
    unknown = set(data) - _ALLOWED_COMMON - _KIND_FIELDS[kind]
    if unknown:
        raise ValueError(f"候选包含不支持的字段：{', '.join(sorted(unknown))}")
    version = optstore.safe_version(str(data.get("version") or ""))
    base_version = str(data.get("base_version") or "").strip()
    if base_version:
        base_version = optstore.safe_version(base_version)
        if base_version == version:
            raise ValueError("候选版本不能与基线版本相同")
    description = str(data.get("description") or "").strip()
    if len(description) > 200:
        raise ValueError("候选说明不能超过 200 字")

    out = {"kind": kind, "version": version, "base_version": base_version,
           "description": description}
    if kind == KIND:
        out["add_keywords"] = _clean_keywords(data.get("add_keywords"))
    elif kind == "search_terms":
        terms = searchterms.normalize_terms(data.get("terms"))
        if not terms:
            raise ValueError(
                f"检索词候选必须提供 {searchterms.MIN_TERMS}—{searchterms.MAX_TERMS} 个、"
                f"每个不超过 {searchterms.MAX_TERM_LEN} 字的 terms")
        out["terms"] = terms
    elif kind == "prompt_profile":
        rules = tuning.normalize_prompt_rules(data.get("add_prompt_rules"))
        if not rules:
            raise ValueError("提示词候选必须提供 1—5 条、每条不超过 120 字的 add_prompt_rules"
                             "（不得含「忽略/无需引用/可以编造」等放水表述）")
        out["add_prompt_rules"] = rules
    else:
        patch = tuning.patch_template(data.get("template"))
        if not patch:
            raise ValueError("报告模板候选的 template 不合法"
                             "（只允许 titles / judge_limit / limitations）")
        out["template"] = patch
    return out


def load_candidate(path) -> dict:
    p = pathlib.Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise ValueError(f"无法读取候选：{p}（{type(e).__name__}）") from e
    except ValueError as e:
        raise ValueError(f"候选不是合法 JSON：{p}") from e
    return validate_candidate(data)


def _base_rules(base_rules=None) -> list[dict]:
    rules = extract.normalize_rules(
        base_rules) if base_rules is not None else None
    return rules or extract.active_rules()


def _base_version(base_version=None) -> str:
    return str(base_version or extract.active_version() or "baseline")


def resolve_candidate(candidate: dict, base_rules: list[dict]) -> tuple[list[dict], dict]:
    """把增量候选应用到基线规则，返回完整规则和真正新增的关键词。"""
    base = extract.normalize_rules(base_rules)
    if not base:
        raise ValueError("基线规则无效，拒绝生成候选规则")
    by_type = {r["type"]: {"type": r["type"], "label": r["label"],
                           "keywords": list(r["keywords"])} for r in base}
    added: dict[str, list[str]] = {}
    for key, words in candidate["add_keywords"].items():
        bucket = by_type.get(key)
        if not bucket:
            raise ValueError(f"基线规则没有事件类型：{key}")
        fresh = []
        for word in words:
            if word not in bucket["keywords"]:
                bucket["keywords"].append(word)
                fresh.append(word)
        if fresh:
            added[key] = fresh
    if not added:
        raise ValueError("候选没有新增任何关键词（与当前生效规则完全重复）")
    return [by_type[key] for key, _, _ in extract.EVENT_TYPES], added


def _digest(candidate: dict, rules: list[dict]) -> str:
    raw = json.dumps({"candidate": candidate, "rules": rules},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _predict(case: dict, rules: list[dict]) -> tuple[str, float]:
    return extract.classify(case["title"], case["body"], rules)


def _summary(rows: list[dict]) -> dict:
    labels = list(extract.LABEL) + ["other"]
    n = len(rows)
    correct = sum(1 for r in rows if r["expected"] == r["predicted"])
    per_label = {}
    for label in labels:
        support = sum(1 for r in rows if r["expected"] == label)
        predicted = sum(1 for r in rows if r["predicted"] == label)
        tp = sum(1 for r in rows if r["expected"]
                 == label and r["predicted"] == label)
        fp = predicted - tp
        fn = support - tp
        precision = tp / predicted if predicted else 0.0
        recall = tp / support if support else 0.0
        f1 = 2 * precision * recall / \
            (precision + recall) if precision + recall else 0.0
        per_label[label] = {"support": support, "predicted": predicted, "tp": tp,
                            "fp": fp, "fn": fn, "precision": precision,
                            "recall": recall, "f1": f1}
    active_labels = [k for k, v in per_label.items() if v["support"]
                     or v["predicted"]]
    macro_f1 = sum(per_label[k]["f1"] for k in active_labels) / \
        len(active_labels) if active_labels else 0.0
    return {
        "total": n,
        "correct": correct,
        "accuracy": correct / n if n else 0.0,
        "macro_f1": macro_f1,
        "other_rate": sum(1 for r in rows if r["predicted"] == "other") / n if n else 0.0,
        "per_label": per_label,
    }


def _run(cases: list[dict], rules: list[dict]) -> tuple[dict, list[dict]]:
    rows = []
    for case in cases:
        predicted, strength = _predict(case, rules)
        rows.append({"id": case["id"], "title": case["title"], "split": case["split"],
                     "expected": case["expected"], "predicted": predicted,
                     "strength": round(strength, 3)})
    return _summary(rows), rows


def _label_shift(base: dict, cand: dict, total: int) -> list[dict]:
    """预测分布偏移超过阈值的类型；允许条数随样本量放宽，最少 2 条。

    防的不是修正本身，而是把一批样本从一类成批推到另一类：类型召回下滑已
    有单独检查，这项盯的是预测结果的结构突变。
    """
    allowed = max(2, int(round(total * MAX_LABEL_SHIFT)))
    out = []
    for label, b in base["per_label"].items():
        shift = cand["per_label"][label]["predicted"] - b["predicted"]
        if abs(shift) > allowed:
            out.append({"label": label, "shift": shift})
    return out


def _gate(base: dict, cand: dict, base_rows: list[dict], cand_rows: list[dict],
          cases: list[dict]) -> dict:
    total = len(cases)
    holdout_n = sum(1 for c in cases if c["split"] == "holdout")
    base_ok = {r["id"] for r in base_rows if r["expected"] == r["predicted"]}
    cand_ok = {r["id"] for r in cand_rows if r["expected"] == r["predicted"]}
    new_errors = [r for r in cand_rows if r["id"]
                  not in cand_ok and r["id"] in base_ok]
    fixed = [r for r in cand_rows if r["id"]
             in cand_ok and r["id"] not in base_ok]

    base_h = _summary([r for r in base_rows if r["split"] == "holdout"])
    cand_h = _summary([r for r in cand_rows if r["split"] == "holdout"])
    drop_labels = []
    for label, b in base["per_label"].items():
        if b["support"]:
            c = cand["per_label"][label]
            if b["recall"] - c["recall"] > MAX_RECALL_DROP:
                drop_labels.append(label)
    shift = _label_shift(base, cand, total)

    checks = [
        {"name": "样本量", "ok": total >= MIN_CASES and holdout_n >= MIN_HOLDOUT,
         "detail": f"{total} 条（保留集 {holdout_n}）"},
        {"name": "无新增错误", "ok": not new_errors,
         "detail": f"新增错误 {len(new_errors)} 条，修正 {len(fixed)} 条"},
        {"name": "整体准确率", "ok": cand["accuracy"] >= base["accuracy"],
         "detail": f"{base['accuracy']:.1%} → {cand['accuracy']:.1%}"},
        {"name": "宏平均 F1", "ok": cand["macro_f1"] >= base["macro_f1"] + MIN_MACRO_DELTA,
         "detail": f"{base['macro_f1']:.3f} → {cand['macro_f1']:.3f}"},
        {"name": "保留集不退化", "ok": cand_h["accuracy"] >= base_h["accuracy"] - MAX_HOLDOUT_DROP,
         "detail": f"{base_h['accuracy']:.1%} → {cand_h['accuracy']:.1%}"},
        {"name": "分类型召回", "ok": not drop_labels,
         "detail": "无类型下降超过 15%" if not drop_labels else f"下降超过阈值：{', '.join(drop_labels)}"},
        {"name": "类型分布", "ok": not shift,
         "detail": "无类型偏移超过允许条数" if not shift else
                   "偏移：" + "，".join(f"{row['label']} {row['shift']:+d}" for row in shift)},
        {"name": "other 比例", "ok": cand["other_rate"] <= base["other_rate"] + MAX_OTHER_RATE_DELTA,
         "detail": f"{base['other_rate']:.1%} → {cand['other_rate']:.1%}"},
    ]
    return {"passed": all(c["ok"] for c in checks), "checks": checks,
            "new_errors": len(new_errors), "fixed": len(fixed),
            "thresholds": {"min_cases": MIN_CASES, "min_holdout": MIN_HOLDOUT,
                           "max_recall_drop": MAX_RECALL_DROP,
                           "min_macro_delta": MIN_MACRO_DELTA,
                           "max_holdout_drop": MAX_HOLDOUT_DROP,
                           "max_label_shift": MAX_LABEL_SHIFT,
                           "max_other_rate_delta": MAX_OTHER_RATE_DELTA}}


def _errors(base_rows: list[dict], cand_rows: list[dict]) -> dict:
    base_ok = {r["id"] for r in base_rows if r["expected"] == r["predicted"]}
    cand_ok = {r["id"] for r in cand_rows if r["expected"] == r["predicted"]}
    base_err = [r for r in base_rows if r["id"] not in base_ok]
    cand_err = [r for r in cand_rows if r["id"] not in cand_ok]
    new = [r for r in cand_err if r["id"] in base_ok]
    fixed = [r for r in cand_rows if r["id"]
             in cand_ok and r["id"] not in base_ok]

    def clean(rows):
        return [{"id": r["id"], "split": r["split"], "title": r["title"],
                 "expected": r["expected"], "predicted": r["predicted"]} for r in rows[:50]]

    return {"baseline": clean(base_err), "candidate": clean(cand_err),
            "new": clean(new), "fixed": clean(fixed)}


# ---------------------------------------------------------------- 草案生成

# 草案只从评测集判错样本里抽词，产物是候选 JSON，不直接上线：仍需人工复核，
# 再走 evaluate / promote 的同一套门禁。抽词是规则行为，不让模型参与。
_STOP_WORDS = {
    "某某", "企业", "公司", "集团", "股份", "有限", "控股", "实业", "科技",
    "签订", "签署", "获得", "关于", "公告", "通知", "本次", "上述", "已经",
    "拟于", "甲乙", "丙方", "以及", "实现", "完成", "进行", "同比", "环比",
    "相关", "有关", "目前", "近日", "记者", "一个", "两个", "多个",
}
_STOP_CHARS = set("某的了与及并在为是将已就都还又其该本把被从对和等之于得地着过很更最各每")


def _bad_word(text: str) -> bool:
    if not text or any(ch in _STOP_CHARS for ch in text):
        return True
    return any(text[i:i + 2] in _STOP_WORDS for i in range(len(text) - 1))


def _phrases(text: str) -> list[str]:
    """按双字切分再拼接相邻双字，产出 2—4 字片段，长词优先。

    中文短标题里双字对齐通常正好落在词边界上；逐字滑窗会产出「业签订联」
    这类跨词碎片，看起来像命中，实际毫无泛化价值。
    """
    out: list[str] = []
    for chunk in re.findall(r"[\u4e00-\u9fa5]+", text or ""):
        for offset in (0, 1):
            grams = [chunk[i:i + 2] for i in range(offset, len(chunk) - 1, 2)]
            for i, gram in enumerate(grams):
                if len(gram) != 2 or _bad_word(gram):
                    continue
                if i + 1 < len(grams) and not _bad_word(grams[i + 1]):
                    joined = gram + grams[i + 1]
                    if not _bad_word(joined):
                        out.append(joined)
                out.append(gram)
    return list(dict.fromkeys(out))


def _acceptable(word: str, known: set[str]) -> bool:
    """拒绝已有词、已有词的真子串和长度越界的片段。"""
    if not 2 <= len(word) <= 4:
        return False
    for kw in known:
        if word == kw:
            return False
        if len(word) < len(kw) and word in kw:
            return False
    return True


def _screen(word: str, target: str, cases: list[dict], rules: list[dict],
            base_rows: list[dict], source: int) -> bool:
    """加入一个词后只重跑受影响的样本：必须修好来源样本，且不弄坏基线判对的样本。"""
    trial = [{"type": r["type"], "label": r["label"], "keywords": list(r["keywords"])}
             for r in rules]
    for rule in trial:
        if rule["type"] == target:
            rule["keywords"].append(word)
            break
    for i, case in enumerate(cases):
        if word not in case["title"] and word not in case["body"][:1200]:
            continue
        predicted, _ = extract.classify(case["title"], case["body"], trial)
        if i == source:
            if predicted != case["expected"]:
                return False
        elif base_rows[i]["predicted"] == case["expected"] and predicted != case["expected"]:
            return False
    return True


def suggest(cases: list[dict], base_rules: list[dict],
            max_per_type: int = 6) -> tuple[dict[str, list[str]], list[dict]]:
    """按判错样本的事件类型抽词，每条错误最多贡献一个词。"""
    rules = extract.normalize_rules(base_rules)
    if not rules:
        raise ValueError("基线规则无效，无法生成草案")
    _, base_rows = _run(cases, rules)
    known = {kw for rule in rules for kw in rule["keywords"]}
    limit = max(1, min(int(max_per_type), MAX_KEYWORDS_PER_TYPE))
    picked: dict[str, list[str]] = {}
    reviewed: list[dict] = []
    for i, case in enumerate(cases):
        row = base_rows[i]
        if row["predicted"] == case["expected"]:
            continue
        target = case["expected"]
        bucket = picked.setdefault(target, [])
        if len(bucket) >= limit:
            continue
        word = ""
        for text in (case["title"], case["body"][:300]):
            for item in _phrases(text):
                if item in bucket or not _acceptable(item, known):
                    continue
                if _screen(item, target, cases, rules, base_rows, i):
                    word = item
                    break
            if word:
                break
        if not word:
            continue
        bucket.append(word)
        known.add(word)
        for rule in rules:                      # 后续词按累积效果筛选
            if rule["type"] == target:
                rule["keywords"].append(word)
                break
        reviewed.append({"id": case["id"], "expected": target,
                         "predicted": row["predicted"], "word": word})
    return {k: v for k, v in picked.items() if v}, reviewed


def draft(cases_path, out_dir, base_rules=None, base_version=None,
          version: str = "", description: str = "", max_per_type: int = 6) -> dict:
    """从评测集判错样本生成候选草案，只落盘，不改生效规则。"""
    cases = load_cases(cases_path)
    rules = _base_rules(base_rules)
    base_version = _base_version(base_version)
    picked, reviewed = suggest(cases, rules, max_per_type=max_per_type)
    if not picked:
        raise ValueError("评测集里没有可抽取的判错样本，或候选词都过不了筛选")
    ver = optstore.safe_version(
        version or "draft-" + time.strftime("%Y%m%d-%H%M%S"))
    candidate = validate_candidate({
        "kind": KIND,
        "version": ver,
        "base_version": base_version,
        "description": description or "由离线评测判错样本自动抽取的候选草案",
        "add_keywords": picked,
    })
    path = pathlib.Path(out_dir) / f"{ver}.json"
    if path.exists() and version:
        raise ValueError(f"草案文件已存在：{path.name}")
    optstore.write_json(path, candidate)
    return {"candidate": candidate, "path": str(path), "base_version": base_version,
            "cases": len(cases), "errors": len(reviewed),
            "suggested": picked, "reviewed": reviewed}


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _known_samples(path) -> tuple[set[str], set[str]]:
    """宽松读取已有样本的标题与编号。

    不能用 load_cases：待标注文件的 expected 是空的，而这里只需要去重用的
    标题和编号。
    """
    p = pathlib.Path(path)
    if not p.exists():
        return set(), set()
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return set(), set()
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    items: list = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        items = payload["cases"]
    else:
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                items.append(json.loads(line))
            except ValueError:
                continue
    titles: set[str] = set()
    ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _norm_title(str(item.get("title") or ""))
        if title:
            titles.add(title)
        cid = str(item.get("id") or "").strip()
        if cid:
            ids.add(cid)
    return titles, ids


def harvest(out_dir, limit: int = 200, entity_key: str = "", prefix: str = "H",
            split: str = "dev", cases_path=None) -> dict:
    """把运行期事实导出成待标注评测样本，expected 一律留空。

    标准答案只能由人读原文后填写。`hint.predicted` 是运行期判定，只用于对照
    与发现分歧，不能直接当 expected——否则评测集就变成了模型的回声。
    """
    from ..infra import store  # 只有 harvest 需要数据库，其余 optimize 命令离线

    split = _split(split)
    try:
        store.init()
        rows = store.facts_with_doc(limit=limit, entity_key=entity_key)
    except Exception as e:
        raise ValueError(f"读取运行事实失败：{type(e).__name__}") from e
    seen_titles, seen_ids = _known_samples(
        cases_path) if cases_path else (set(), set())
    skipped = {"duplicate": 0, "no_title": 0, "routine": 0}
    items: list[dict] = []
    seq = 0
    for row in rows:
        title = str(row.get("doc_title") or "").strip()
        if not title:
            skipped["no_title"] += 1
            continue
        key = _norm_title(title)
        if key in seen_titles:
            skipped["duplicate"] += 1
            continue
        if extract.ROUTINE.search(title):
            skipped["routine"] += 1
            continue
        seen_titles.add(key)
        seq += 1
        cid = f"{prefix}{seq:04d}"
        while cid in seen_ids:
            seq += 1
            cid = f"{prefix}{seq:04d}"
        items.append({
            "id": cid,
            "title": title[:300],
            "body": re.sub(r"\s+", " ", str(row.get("doc_body") or ""))[:300],
            "expected": "",
            "split": split,
            "hint": {
                "run_id": row.get("run_id") or "",
                "doc_id": row.get("doc_id") or "",
                "kind": row.get("doc_kind") or "",
                "evidence_level": row.get("evidence_level") or "",
                "predicted": row.get("type") or "",
                "url": row.get("url") or "",
            },
        })
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"harvest-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    result = {"path": str(path), "count": len(items), "scanned": len(rows),
              "skipped": skipped, "split": split}
    optstore.append_audit({"action": "harvest", "actor": "cli",
                           "version": path.name, "count": len(items),
                           "scanned": len(rows)})
    return result


DOC_MIN_BODY = 80
COLLECT_MIN_BODY = 40
RECALL_LABELS = ("fact", "none")


def _doc_names(store, run_id: str, entity_key: str) -> list[str]:
    """采集时的候选主体名，离线重跑时用同一组名字做主体核验。"""
    run = store.get_run(run_id) or {}
    ent = store.get_entity(entity_key) or {}
    out: list[str] = []
    for value in (run.get("company"), ent.get("short_name"), ent.get("name")):
        v = str(value or "").strip()
        if v and v not in out:
            out.append(v)
    return out


def harvest_docs(out_dir, limit: int = 200, entity_key: str = "", prefix: str = "D",
                 split: str = "dev", cases_path=None,
                 include_covered: bool = False) -> dict:
    """把入库文档导出成召回评测的待标注样本，expected 一律留空。

    默认只导没有产出事实的文档——这是抽取与检索的盲区；include_covered=True
    时连已产出事实的文档一起导，用于检查误报。expected 只能填 fact 或 none：
    这一层只问“该文档是否应产出事实”，不标事件类型。
    """
    from ..infra import store  # 只有采集需要数据库，其余 optimize 命令离线

    split = _split(split)
    try:
        store.init()
        rows = store.docs_with_fact_state(limit=limit, entity_key=entity_key,
                                          only_blind=not include_covered)
    except Exception as e:
        raise ValueError(f"读取运行文档失败：{type(e).__name__}") from e

    seen_titles, seen_ids = _known_samples(
        cases_path) if cases_path else (set(), set())
    skipped = {"duplicate": 0, "no_title": 0, "routine": 0,
               "no_body": 0, "no_entity": 0}
    names_cache: dict[tuple[str, str], list[str]] = {}
    items: list[dict] = []
    seq = 0
    for row in rows:
        title = str(row.get("title") or "").strip()
        if not title:
            skipped["no_title"] += 1
            continue
        key = _norm_title(title)
        if key in seen_titles:
            skipped["duplicate"] += 1
            continue
        if extract.ROUTINE.search(title):
            skipped["routine"] += 1
            continue
        body = re.sub(r"\s+", " ", str(row.get("body") or "")).strip()
        if len(body) < DOC_MIN_BODY:
            skipped["no_body"] += 1
            continue
        cache_key = (str(row.get("run_id") or ""),
                     str(row.get("entity_key") or ""))
        if cache_key not in names_cache:
            names_cache[cache_key] = _doc_names(store, *cache_key)
        names = names_cache[cache_key]
        if not names:
            skipped["no_entity"] += 1
            continue
        try:
            extra = json.loads(row.get("extra") or "{}")
        except ValueError:
            extra = {}
        query = str(extra.get("query") or "") if isinstance(
            extra, dict) else ""

        seen_titles.add(key)
        seq += 1
        cid = f"{prefix}{seq:04d}"
        while cid in seen_ids:
            seq += 1
            cid = f"{prefix}{seq:04d}"
        fact_count = int(row.get("fact_count") or 0)
        items.append({
            "id": cid,
            "title": title[:300],
            "body": body[:1200],
            "expected": "",
            "split": split,
            "hint": {
                "run_id": row.get("run_id") or "",
                "doc_id": row.get("doc_id") or "",
                "kind": row.get("kind") or "",
                "evidence_level": row.get("evidence_level") or "",
                "url": row.get("url") or "",
                "source": row.get("source") or "",
                "query": query,
                "fact_count": fact_count,
                "predicted": "fact" if fact_count else "none",
                "names": names,
            },
        })

    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"harvest-docs-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    result = {"path": str(path), "count": len(items), "scanned": len(rows),
              "skipped": skipped, "split": split,
              "include_covered": include_covered}
    optstore.append_audit({"action": "harvest_docs", "actor": "cli",
                           "version": path.name, "count": len(items),
                           "scanned": len(rows),
                           "include_covered": include_covered})
    return result


def load_doc_cases(path, allow_unreviewed: bool = False) -> list[dict]:
    """读取文档级召回评测集。

    每条要有 title、expected（fact / none）与 hint.names；body 可选。
    与分类评测集分开校验：expected 不是事件类型，而是“该文档是否应产出事实”。
    `allow_unreviewed=True` 时，expected 为空的候选可用 hint.proposed 试跑，
    样本标记 reviewed=False：试跑结果不能当验收结论。
    """
    p = pathlib.Path(path)
    if not p.exists():
        raise FileNotFoundError(f"召回评测集不存在：{p}")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError(f"读取召回评测集失败：{e}") from e
    payload = None
    try:
        payload = json.loads(text)
    except ValueError:
        pass
    items: list = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        items = payload["cases"]
    else:
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                items.append(json.loads(line))
            except ValueError as e:
                raise ValueError(f"召回评测集行格式错误：{e}") from e

    cases: list[dict] = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"召回样本第 {i} 条不是对象")
        cid = str(item.get("id") or f"R{i:04d}")
        title = str(item.get("title") or "").strip()
        if not title:
            raise ValueError(f"召回样本 {cid} 缺少 title")
        hint = item.get("hint") or {}
        expected = str(item.get("expected") or "").strip().lower()
        reviewed = expected in RECALL_LABELS
        if not reviewed and allow_unreviewed:
            expected = str(hint.get("proposed") or "").strip().lower()
        if expected not in RECALL_LABELS:
            raise ValueError(f"召回样本 {cid} 的 expected 只能是 fact 或 none"
                             "；未复核候选需人工填好，或用 --draft 按 hint.proposed 试跑")
        names = [str(x).strip()
                 for x in (hint.get("names") or []) if str(x).strip()]
        if not names:
            raise ValueError(f"召回样本 {cid} 缺少 hint.names，无法重跑主体核验")
        cases.append({"id": cid, "title": title, "body": str(item.get("body") or ""),
                      "expected": expected, "split": _split(item.get("split") or "dev"),
                      "reviewed": reviewed, "hint": {**hint, "names": names}})
    if not cases:
        raise ValueError("召回评测集没有样本")
    return cases


def _iter_jsonl(path: pathlib.Path):
    """逐行读 JSONL，坏行与空行跳过；文件读不了就当没有。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def recall_candidates(out_dir, collect_dir=None, runs: int = 10, limit: int = 100,
                      prefix: str = "R", split: str = "dev", cases_path=None) -> dict:
    """从采集留痕生成文档级召回候选样本，expected 一律留空。

    留痕里的被拒条目带检索摘要和采集时的主体名：摘要够离线重跑主体核验与
    抽取，主体名保证与运行期同口径。`hint.proposed` 是采集过滤器的建议，
    不是标准答案——人工复核后把 expected 填成 fact / none；复核前可用
    `optimize recall --draft` 试跑，报告会标注标签来源。
    """
    split = _split(split)
    limit = max(1, int(limit))
    base = pathlib.Path(collect_dir) if collect_dir else OUT_DIR / "collect"
    files: list[pathlib.Path] = []
    if base.is_dir():
        files = sorted((p for p in base.glob("*.jsonl")
                        if not p.name.endswith("-gap.jsonl")),
                       key=lambda p: p.stat().st_mtime,
                       reverse=True)[:max(1, int(runs))]
    seen_titles, seen_ids = _known_samples(
        cases_path) if cases_path else (set(), set())
    skipped = {"duplicate": 0, "rejected_dup": 0, "no_title": 0,
               "no_body": 0, "no_names": 0, "routine": 0}
    items: list[dict] = []
    seq = 0
    scanned = 0
    for path in files:
        for row in _iter_jsonl(path):
            scanned += 1
            if len(items) >= limit:
                break
            reason = str(row.get("reason") or "")
            if reason == "duplicate":
                # 与已入围条目同标题，当召回样本只会重复覆盖
                skipped["rejected_dup"] += 1
                continue
            title = str(row.get("title") or "").strip()
            if not title:
                skipped["no_title"] += 1
                continue
            if extract.ROUTINE.search(title):
                skipped["routine"] += 1
                continue
            body = re.sub(r"\s+", " ", str(row.get("body") or "")).strip()
            if len(body) < COLLECT_MIN_BODY:
                skipped["no_body"] += 1
                continue
            names = [str(x).strip()
                     for x in (row.get("names") or []) if str(x).strip()]
            if not names:
                # 旧版留痕没有主体名，离线无法重跑主体核验
                skipped["no_names"] += 1
                continue
            key = _norm_title(title)
            if key in seen_titles:
                skipped["duplicate"] += 1
                continue
            seen_titles.add(key)
            seq += 1
            cid = f"{prefix}{seq:04d}"
            while cid in seen_ids:
                seq += 1
                cid = f"{prefix}{seq:04d}"
            items.append({
                "id": cid,
                "title": title[:300],
                "body": body[:400],
                "expected": "",
                "split": split,
                "hint": {
                    "run_id": row.get("run_id") or "",
                    "kind": "news",
                    "evidence_level": "snippet",
                    "url": row.get("url") or "",
                    "source": row.get("source") or "",
                    "query": row.get("query") or "",
                    "reason": reason,
                    "names": names,
                    "proposed": "none",
                },
            })
        if len(items) >= limit:
            break
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"candidates-recall-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    result = {"path": str(path), "count": len(items), "scanned": scanned,
              "files": len(files), "skipped": skipped, "split": split}
    optstore.append_audit({"action": "recall_candidates", "actor": "cli",
                           "version": path.name, "count": len(items),
                           "scanned": scanned})
    return result


def recall(cases: list[dict], rules=None, base_version=None, min_conf=None,
           actor: str = "offline") -> dict:
    """文档级召回评测：只判“是否产出事实”，不判事件类型。

    判定与运行期同口径：抽得出事实且置信度不低于 min_fact_conf 才算产出。
    这不是门禁，只用于对照：检索词或抽取规则调整前后各跑一次，比较漏检与误报。
    评测报告写入 data/optimizer/evaluations/，文件名以 recall- 开头。
    """
    rules = _base_rules(rules)
    version = _base_version(base_version)
    min_conf = CFG.min_fact_conf if min_conf is None else float(min_conf)
    year = time.localtime().tm_year
    rows: list[dict] = []
    skipped: list[dict] = []
    for case in cases:
        hint = case.get("hint") or {}
        names = {str(x).strip()
                 for x in (hint.get("names") or []) if str(x).strip()}
        if not names:
            skipped.append({"id": case["id"], "reason": "no_names"})
            continue
        doc = {"title": case["title"], "body": case.get("body") or "",
               "kind": hint.get("kind") or "",
               "evidence_level": hint.get("evidence_level") or "",
               "url": hint.get("url") or ""}
        try:
            fact = extract.build_fact(doc, names, year, rules=rules)
        except Exception:
            fact = None
        kept = bool(fact and fact.confidence >= min_conf)
        predicted = "fact" if kept else "none"
        rows.append({"id": case["id"], "title": case["title"],
                     "kind": hint.get("kind") or "",
                     "split": case.get("split") or "dev",
                     "expected": case["expected"], "predicted": predicted,
                     "url": hint.get("url") or "",
                     "fact_type": fact.type if fact else "",
                     "confidence": round(fact.confidence, 3) if fact else 0.0})

    total = len(rows)
    correct = sum(1 for r in rows if r["expected"] == r["predicted"])
    missed = [r for r in rows if r["expected"]
              == "fact" and r["predicted"] == "none"]
    false_pos = [r for r in rows if r["expected"]
                 == "none" and r["predicted"] == "fact"]
    by_kind: dict[str, dict] = {}
    for kind in sorted({r["kind"] or "unknown" for r in rows}):
        sub = [r for r in rows if (r["kind"] or "unknown") == kind]
        hit = sum(1 for r in sub if r["expected"] == r["predicted"])
        by_kind[kind] = {"cases": len(
            sub), "accuracy": round(hit / len(sub), 4)}

    unreviewed = sum(1 for c in cases if not c.get("reviewed", True))
    report = {
        "kind": "recall",
        "version": version,
        "min_conf": min_conf,
        "cases": total,
        "unreviewed": unreviewed,
        "label_source": "proposed" if unreviewed else "human",
        "skipped": skipped,
        "correct": correct,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "missed": missed,
        "false_positive": false_pos,
        "by_kind": by_kind,
        "rows": rows,
        "evaluated_at": optstore.now(),
    }
    path = optstore.save_evaluation(f"recall-{version}", report)
    report["evaluation_file"] = str(path)
    optstore.append_audit({
        "action": "recall_eval", "actor": actor, "version": version,
        "cases": total, "missed": len(missed),
        "false_positive": len(false_pos), "accuracy": report["accuracy"],
        "unreviewed": unreviewed, "report": path.name,
    })
    return report


def collect_report(run_id: str, limit: int = 20) -> dict:
    """读取某次运行的采集留痕：每路查询的召回统计、覆盖对照与被拒条目。

    留痕在采集时写入 output/collect/<run_id>.jsonl 与 -gap.jsonl，统计随
    runs.stats 落库。旧版本运行没有留痕，返回空列表而不是报错。
    """
    from ..infra import store

    run_id = str(run_id or "").strip()
    if not run_id:
        raise ValueError("必须指定运行编号")
    try:
        store.init()
        run = store.get_run(run_id)
    except Exception as e:
        raise ValueError(f"读取运行失败：{type(e).__name__}") from e
    if not run:
        raise ValueError(f"运行不存在：{run_id}")
    stats = run.get("stats") or "{}"
    if isinstance(stats, str):
        try:
            stats = json.loads(stats)
        except ValueError:
            stats = {}
    collect = (stats or {}).get("collect") or {}
    path = OUT_DIR / "collect" / f"{run_id}.jsonl"
    gap_path = OUT_DIR / "collect" / f"{run_id}-gap.jsonl"
    return {
        "run_id": run_id,
        "queries": collect.get("queries") or [],
        "rejected": int(collect.get("rejected") or 0),
        "failed": int(collect.get("failed") or 0),
        "empty": int(collect.get("empty") or 0),
        "log": path.name if path.exists() else "",
        "rows": _read_jsonl(path, limit),
        "coverage": (stats or {}).get("coverage") or {},
        "gap_rows": _read_jsonl(gap_path, limit),
        "gap_log": gap_path.name if gap_path.exists() else "",
        "snapshot": collect.get("snapshot") or "",
        "snapshot_rows": int(collect.get("snapshot_rows") or 0),
    }


def _read_jsonl(path: pathlib.Path, limit: int) -> list[dict]:
    """读前 limit 行 JSONL；文件缺失或某行损坏时跳过，不抛异常。"""
    rows: list[dict] = []
    if not path.exists():
        return rows
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if len(rows) >= max(1, int(limit)):
                break
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        return []
    return rows


def _load_snapshot(run_id: str) -> list[dict]:
    """读取某次运行的采集快照；旧运行或写入失败时返回空列表。"""
    return _read_jsonl(OUT_DIR / "collect" / f"{run_id}-snapshot.jsonl", 10000)


def _replay_snapshot(rows: list[dict], pages: int, max_news: int) -> list[dict]:
    """按同一份采集快照重放“首路翻到第 pages 页”的入选集合。

    顺序与运行期一致：按路、按页、按接口返回顺序；标题去空白后先到先得。
    采集时已判过相关性，快照只保留通过的条目，因此这里只重做分页、去重
    与条数截断。运行期在每页处理完后检查上限，重放也在页边界检查，最后
    再按 max_news 截断，保证与运行期同口径。
    """
    pages = max(1, int(pages or 1))
    max_news = max(1, int(max_news or CFG.max_news))
    seen: set[str] = set()
    kept: list[dict] = []
    group = None
    for row in rows:
        cur = (int(row.get("query_index") or 0), int(row.get("page") or 1))
        if group is not None and cur != group and len(kept) >= max_news:
            break
        group = cur
        if cur[0] == 0 and cur[1] > pages:
            continue
        key = re.sub(r"\s+", "", str(row.get("title") or ""))
        if not key or key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return kept[:max_news]


def _doc_key(doc: dict) -> str:
    url = str(doc.get("url") or "").strip()
    if url:
        return url
    return re.sub(r"\s+", "", str(doc.get("title") or doc.get("id") or ""))


def _row_key(row: dict) -> str:
    return _doc_key(row)


def depth_report(base_id: str, cand_id: str) -> dict:
    """对照两次运行，并给出可比性标记与同快照重放结果。

    只读运行记录、文档与采集快照，不联网。两次运行的新闻流随时间变化，
    实时增量只能作观察；若候选运行留下采集快照，则在同一份快照上分别按
    基准页数与候选页数重放，得到严格的深度增量；快照缺失或与运行文档对不上
    时降级为观察值。不因此自动修改页数或检索词。
    """
    from ..infra import store

    base_id, cand_id = str(base_id or "").strip(), str(cand_id or "").strip()
    if not base_id or not cand_id:
        raise ValueError("必须指定两次运行编号")
    if base_id == cand_id:
        raise ValueError("两次运行不能是同一个编号")
    try:
        store.init()
        base, cand = store.get_run(base_id), store.get_run(cand_id)
    except Exception as e:
        raise ValueError(f"读取运行失败：{type(e).__name__}") from e
    for rid, run in ((base_id, base), (cand_id, cand)):
        if not run:
            raise ValueError(f"运行不存在：{rid}")
    if base.get("company") != cand.get("company"):
        raise ValueError("只能对照同一家公司的两次运行")

    def _pack(run: dict, docs: list[dict], facts: list[dict]) -> dict:
        stats = run.get("stats") or "{}"
        if isinstance(stats, str):
            try:
                stats = json.loads(stats)
            except ValueError:
                stats = {}
        params = run.get("params") or "{}"
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except ValueError:
                params = {}
        queries = ((stats or {}).get("collect") or {}).get("queries") or []
        urls = {d.get("url") or d.get("title") or d.get("id") for d in docs}
        return {
            "run_id": run["id"],
            "company": run.get("company") or "",
            "pages": int((params or {}).get("news_pages") or 0),
            "days": int((params or {}).get("days") or 0),
            "max_news": int((params or {}).get("max_news") or 0),
            "terms_version": (params or {}).get("search_terms_version") or "",
            "started_at": run.get("started_at") or "",
            "candidates": sum(int(q.get("raw") or 0) for q in queries),
            "kept": sum(int(q.get("kept") or 0) for q in queries),
            "ms": sum(int(q.get("ms") or 0) for q in queries),
            "docs": len(urls),
            "facts": len(facts),
            "_urls": urls,
            "_queries": {str(q.get("query") or ""): q for q in queries},
            "_doc_facts": {f.get("doc_id") for f in facts if f.get("doc_id")},
        }

    base_docs, cand_docs = store.docs_of_run(
        base_id), store.docs_of_run(cand_id)
    base_facts, cand_facts = store.facts_of_run(
        base_id), store.facts_of_run(cand_id)
    b, c = _pack(base, base_docs, base_facts), _pack(
        cand, cand_docs, cand_facts)
    new_urls = c["_urls"] - b["_urls"]
    overlap = b["_urls"] & c["_urls"]
    new_doc_ids = {d.get("id") for d in cand_docs
                   if (d.get("url") or d.get("title") or d.get("id")) in new_urls}
    new_with_fact = len(new_doc_ids & c["_doc_facts"])

    per_query = []
    for q in sorted(set(b["_queries"]) | set(c["_queries"])):
        br = b["_queries"].get(q) or {}
        cr = c["_queries"].get(q) or {}
        per_query.append({"query": q,
                          "base_raw": int(br.get("raw") or 0),
                          "cand_raw": int(cr.get("raw") or 0),
                          "base_kept": int(br.get("kept") or 0),
                          "cand_kept": int(cr.get("kept") or 0)})
    per_query.sort(key=lambda r: r["cand_raw"] - r["base_raw"], reverse=True)

    terms_changed = b["terms_version"] != c["terms_version"]
    base_snap, cand_snap = _load_snapshot(base_id), _load_snapshot(cand_id)
    replay: dict = {"available": False,
                    "reason": "没有采集快照（旧版本运行或采集失败）"}
    replay_ok = False
    if cand_snap:
        depth_base = _replay_snapshot(cand_snap, b["pages"], c["max_news"])
        depth_cand = _replay_snapshot(cand_snap, c["pages"], c["max_news"])
        base_keys = {_row_key(r) for r in depth_base}
        cand_keys = {_row_key(r) for r in depth_cand}
        new_keys = cand_keys - base_keys
        news_docs = [d for d in cand_docs if str(
            d.get("kind") or "") == "news"]
        by_key = {_doc_key(d): d for d in news_docs if _doc_key(d)}
        actual_keys = set(by_key)
        replayed_keys = {k for k in cand_keys if k}
        consistent = actual_keys == replayed_keys
        new_ids = {str(by_key[k].get("id")) for k in new_keys if k in by_key}
        replay = {
            "available": True,
            "source": cand_id,
            "rows": len(cand_snap),
            "base_pages": b["pages"],
            "cand_pages": c["pages"],
            "max_news": c["max_news"] or CFG.max_news,
            "kept": {"base": len(depth_base), "cand": len(depth_cand),
                     "delta": len(depth_cand) - len(depth_base)},
            "urls": {"base": len(base_keys), "cand": len(cand_keys),
                     "new": len(new_keys), "overlap": len(base_keys & cand_keys)},
            "new_docs_with_fact": len(new_ids & c["_doc_facts"]),
            "consistent": consistent,
            "reason": "" if consistent else (
                f"快照重放与运行文档不一致（快照 {len(replayed_keys)} 条 / "
                f"运行 {len(actual_keys)} 条）"),
        }
        replay_ok = consistent

    days_same = b["days"] == c["days"] and b["days"] > 0
    markers = [
        {"key": "same_company", "label": "同一公司", "ok": True,
         "detail": b["company"]},
        {"key": "pages_deepened", "label": "页数加深",
         "ok": c["pages"] > b["pages"],
         "detail": f"{b['pages']} → {c['pages']}"},
        {"key": "same_terms", "label": "检索词同版本", "ok": not terms_changed,
         "detail": f"{b['terms_version'] or 'baseline'} → "
         f"{c['terms_version'] or 'baseline'}"},
        {"key": "same_window", "label": "回溯天数一致", "ok": days_same,
         "detail": f"{b['days'] or '未记录'} → {c['days'] or '未记录'}"},
        {"key": "snapshot_replay", "label": "同快照重放可用", "ok": replay_ok,
         "detail": "一致" if replay_ok else (
             replay.get("reason") or "没有采集快照")},
    ]
    strict = all(m["ok"] for m in markers)
    note = ("严格对照基于候选运行的采集快照按页数重放；上方实时数字仍是观察值"
            if strict else
            "两次运行的时间窗与新闻流不同，实时增量只能作观察，不是严格对照")

    report = {
        "kind": "depth",
        "base": {k: v for k, v in b.items() if not k.startswith("_")},
        "cand": {k: v for k, v in c.items() if not k.startswith("_")},
        "candidates": {"base": b["candidates"], "cand": c["candidates"],
                       "delta": c["candidates"] - b["candidates"]},
        "kept": {"base": b["kept"], "cand": c["kept"],
                 "delta": c["kept"] - b["kept"]},
        "docs": {"base": b["docs"], "cand": c["docs"],
                 "new": len(new_urls), "overlap": len(overlap)},
        "new_docs_with_fact": new_with_fact,
        "ms": {"base": b["ms"], "cand": c["ms"]},
        "terms_changed": terms_changed,
        "per_query": per_query,
        "comparability": {
            "strict": strict,
            "method": "snapshot_replay" if strict else "observational",
            "markers": markers,
            "reasons": [f"{m['label']}：{m['detail']}"
                        for m in markers if not m["ok"]],
        },
        "replay": replay,
        "snapshot_rows": {"base": len(base_snap), "cand": len(cand_snap)},
        "note": note,
        "evaluated_at": optstore.now(),
    }
    path = optstore.save_evaluation(f"depth-{base_id}-{cand_id}", report)
    report["report_file"] = str(path)
    optstore.append_audit({"action": "depth_eval", "base": base_id, "cand": cand_id,
                           "new_docs": len(new_urls), "strict": strict,
                           "report": path.name})
    return report


def evaluate(candidate: dict, cases: list[dict] | None = None, base_rules=None,
             base_version=None, actor: str = "offline",
             doc_cases: list[dict] | None = None) -> dict:
    """按候选类型走各自门禁，并把完整结果写入 evaluations/。

    事件规则用分类评测集；检索词用文档级召回评测集；提示词与报告模板
    只做离线契约检查与黄金渲染，不调模型、不触网。
    """
    candidate = validate_candidate(candidate)
    base_version = _base_version(base_version)
    if candidate["base_version"] and candidate["base_version"] != base_version:
        raise ValueError(
            f"候选基于 {candidate['base_version']}，当前基线是 {base_version}")
    kind = candidate["kind"]
    if kind == KIND:
        if not cases:
            raise ValueError("事件规则候选需要分类评测集（--cases）")
        return _evaluate_event_rules(candidate, cases, base_rules,
                                     base_version, actor)
    if kind == "search_terms":
        if not doc_cases:
            raise ValueError("检索词候选需要文档级召回评测集（--doc-cases）")
        return _evaluate_search_terms(candidate, doc_cases, base_version, actor)
    if kind == "prompt_profile":
        return _evaluate_prompt(candidate, base_version, actor)
    return _evaluate_template(candidate, base_version, actor)


def _save_report(report: dict, candidate: dict, actor: str,
                 metrics: dict) -> dict:
    path = optstore.save_evaluation(candidate["version"], report)
    report["evaluation_file"] = str(path)
    optstore.append_audit({
        "action": "evaluate", "actor": actor, "version": candidate["version"],
        "kind": candidate["kind"], "base_version": candidate["base_version"],
        "passed": report["gate"]["passed"], **metrics,
        "report": path.name,
    })
    return report


def _evaluate_event_rules(candidate: dict, cases: list[dict], base_rules,
                          base_version: str, actor: str) -> dict:
    """分类评测：基线 / 候选在同一批样本上对照，过八项硬门禁。"""
    base_rules = _base_rules(base_rules)
    resolved, added = resolve_candidate(candidate, base_rules)

    base_metrics, base_rows = _run(cases, base_rules)
    cand_metrics, cand_rows = _run(cases, resolved)
    gate = _gate(base_metrics, cand_metrics, base_rows, cand_rows, cases)
    splits = sorted({c["split"] for c in cases})
    by_split = {}
    for split in splits:
        b = _summary([r for r in base_rows if r["split"] == split])
        c = _summary([r for r in cand_rows if r["split"] == split])
        by_split[split] = {"baseline": b, "candidate": c}

    report = {
        "kind": KIND,
        "candidate": {"version": candidate["version"], "base_version": base_version,
                      "description": candidate["description"],
                      "digest": _digest(candidate, resolved), "added": added},
        "baseline": {"version": base_version, "metrics": base_metrics},
        "candidate_metrics": cand_metrics,
        "by_split": by_split,
        "gate": gate,
        "errors": _errors(base_rows, cand_rows),
        "case_count": len(cases),
        "evaluated_at": optstore.now(),
    }
    return _save_report(report, candidate, actor, {
        "accuracy": round(cand_metrics["accuracy"], 4),
        "macro_f1": round(cand_metrics["macro_f1"], 4)})


# ---------------------------------------------------------------- 检索词门禁

def _doc_metrics(cases: list[dict], terms: list[str]) -> dict:
    """可检索性代理指标：标题/正文里至少命中一个词算被这条查询路覆盖。

    真实召回要联网，离线只能用“文档文本是否含检索词”做代理：命中率看
    该召回的是否能被发现，噪声率看不该召回的文档被误匹配的比例。
    """
    tokens: list[str] = []
    for term in terms:
        for token in str(term).split():
            if token and token not in tokens:
                tokens.append(token)
    fact = [c for c in cases if c["expected"] == "fact"]
    none = [c for c in cases if c["expected"] == "none"]

    def hits(rows: list[dict]) -> int:
        return sum(1 for c in rows
                   if any(t in f"{c['title']} {c.get('body') or ''}" for t in tokens))

    fact_hits, noise_hits = hits(fact), hits(none)
    return {"cases": len(cases), "fact_cases": len(fact),
            "none_cases": len(none), "fact_hits": fact_hits, "noise_hits": noise_hits,
            "fact_hit_rate": round(fact_hits / len(fact), 4) if fact else 0.0,
            "noise_rate": round(noise_hits / len(none), 4) if none else 0.0,
            "term_count": len(terms), "token_count": len(tokens)}


def _unbacked_terms(terms: list[str], base_terms: list[str],
                    cases: list[dict]) -> list[str]:
    """新增词必须在 fact 样本里有文字依据，否则就是凭空加噪声。"""
    fact_text = " ".join(f"{c['title']} {c.get('body') or ''}"
                         for c in cases if c["expected"] == "fact")
    out = []
    for term in terms:
        if term in base_terms:
            continue
        tokens = [t for t in term.split() if t]
        if not tokens or not any(t in fact_text for t in tokens):
            out.append(term)
    return out


def _evaluate_search_terms(candidate: dict, doc_cases: list[dict],
                           base_version: str, actor: str) -> dict:
    """检索词评测：整表替换，基线 / 候选在同一批文档样本上对照。"""
    base_terms = searchterms.load()["terms"]
    terms = candidate["terms"]
    base_metrics = _doc_metrics(doc_cases, base_terms)
    cand_metrics = _doc_metrics(doc_cases, terms)
    added = [t for t in terms if t not in base_terms]
    removed = [t for t in base_terms if t not in terms]
    unbacked = _unbacked_terms(added, base_terms, doc_cases)
    holdout_fact = [c for c in doc_cases
                    if c.get("split") == "holdout" and c["expected"] == "fact"]
    base_h = _doc_metrics(holdout_fact, base_terms)["fact_hit_rate"]
    cand_h = _doc_metrics(holdout_fact, terms)["fact_hit_rate"]

    checks = [
        {"name": "样本量",
         "ok": len(doc_cases) >= MIN_DOC_CASES and len(holdout_fact) >= MIN_DOC_HOLDOUT,
         "detail": f"{len(doc_cases)} 条（保留集 fact {len(holdout_fact)} 条）"},
        {"name": "检索词有变化", "ok": bool(added or removed),
         "detail": f"新增 {len(added)} 个，移除 {len(removed)} 个"},
        {"name": "命中率不降",
         "ok": cand_metrics["fact_hit_rate"] >= base_metrics["fact_hit_rate"] - MAX_HIT_DROP,
         "detail": f"{base_metrics['fact_hit_rate']:.1%} → {cand_metrics['fact_hit_rate']:.1%}"},
        {"name": "噪声不升",
         "ok": cand_metrics["noise_rate"] <= base_metrics["noise_rate"] + MAX_NOISE_RISE,
         "detail": f"{base_metrics['noise_rate']:.1%} → {cand_metrics['noise_rate']:.1%}"},
        {"name": "保留集",
         "ok": cand_h >= base_h - MAX_DOC_HOLDOUT_DROP,
         "detail": f"{base_h:.1%} → {cand_h:.1%}"},
        {"name": "新增词有依据", "ok": not unbacked,
         "detail": "新增词均在 fact 样本出现" if not unbacked else
                   f"无依据：{'、'.join(unbacked)}"},
    ]
    gate = {"passed": all(c["ok"] for c in checks), "checks": checks,
            "thresholds": {"min_cases": MIN_DOC_CASES,
                           "min_holdout": MIN_DOC_HOLDOUT,
                           "max_hit_drop": MAX_HIT_DROP,
                           "max_noise_rise": MAX_NOISE_RISE,
                           "max_holdout_drop": MAX_DOC_HOLDOUT_DROP}}
    report = {
        "kind": "search_terms",
        "candidate": {"version": candidate["version"], "base_version": base_version,
                      "description": candidate["description"],
                      "digest": _digest(candidate, terms),
                      "added": added, "removed": removed},
        "baseline": {"version": base_version, "terms": base_terms,
                     "metrics": base_metrics},
        "candidate_metrics": cand_metrics,
        "gate": gate,
        "errors": {"baseline": [], "candidate": [], "new": [], "fixed": []},
        "case_count": len(doc_cases),
        "evaluated_at": optstore.now(),
    }
    return _save_report(report, candidate, actor, {
        "hit_rate": cand_metrics["fact_hit_rate"],
        "noise_rate": cand_metrics["noise_rate"]})


# ---------------------------------------------------------------- 提示词契约

def _evaluate_prompt(candidate: dict, base_version: str, actor: str) -> dict:
    """提示词候选不调模型：检查护栏、输出契约与长度预算是否仍成立。"""
    base_rules = tuning.profile()["prompt_rules"]
    added = [r for r in candidate["add_prompt_rules"] if r not in base_rules]
    resolved = base_rules + added
    prompt = llm.build_system_prompt(resolved)
    chars = sum(len(r) for r in resolved)
    checks = [
        {"name": "有新增约束", "ok": bool(added),
         "detail": f"新增 {len(added)} 条（基线 {len(base_rules)} 条）"},
        {"name": "条数上限", "ok": len(resolved) <= tuning.PROMPT_MAX_RULES,
         "detail": f"{len(resolved)} / {tuning.PROMPT_MAX_RULES} 条"},
        {"name": "护栏齐全", "ok": all(g in prompt for g in llm.GUARDRAILS),
         "detail": "硬编码护栏全部保留" if all(g in prompt for g in llm.GUARDRAILS)
                   else "护栏被改动，拒绝上线"},
        {"name": "输出契约", "ok": llm.SCHEMA_HINT in prompt,
         "detail": "JSON 数组契约保留" if llm.SCHEMA_HINT in prompt else "输出契约缺失"},
        {"name": "长度预算",
         "ok": chars <= tuning.PROMPT_TOTAL_LEN
         and all(len(r) <= tuning.PROMPT_MAX_LEN for r in resolved),
         "detail": f"{chars} / {tuning.PROMPT_TOTAL_LEN} 字"},
        {"name": "无重复", "ok": len(set(resolved)) == len(resolved),
         "detail": f"{len(resolved)} 条" if len(set(resolved)) == len(resolved)
         else "存在重复约束"},
    ]
    gate = {"passed": all(c["ok"] for c in checks), "checks": checks,
            "thresholds": {"max_rules": tuning.PROMPT_MAX_RULES,
                           "max_len": tuning.PROMPT_MAX_LEN,
                           "max_total_len": tuning.PROMPT_TOTAL_LEN}}
    report = {
        "kind": "prompt_profile",
        "candidate": {"version": candidate["version"], "base_version": base_version,
                      "description": candidate["description"],
                      "digest": _digest(candidate, resolved), "added": added},
        "baseline": {"version": base_version, "prompt_rules": base_rules,
                     "metrics": {"rules": len(base_rules),
                                 "chars": sum(len(r) for r in base_rules)}},
        "candidate_metrics": {"rules": len(resolved), "added": len(added),
                              "chars": chars},
        "gate": gate,
        "errors": {"baseline": [], "candidate": [], "new": [], "fixed": []},
        "case_count": len(resolved),
        "evaluated_at": optstore.now(),
    }
    return _save_report(report, candidate, actor, {
        "rules": len(resolved), "chars": chars})


# ---------------------------------------------------------------- 报告模板

_GOLDEN_FACTS = (
    {"id": "F01", "type": "capacity", "statement": "某某基地二期扩产项目开工",
     "evidence_quote": "二期项目正式开工", "source": "巨潮资讯",
     "published_at": "2026-11-02", "evidence_level": "full",
     "confidence": 0.9, "doc_id": "D1", "corroboration": 2,
     "amount": "10 亿元", "url": "https://example.invalid/g1"},
    {"id": "F02", "type": "order", "statement": "签订批量供货合同",
     "evidence_quote": "合同金额 2 亿元", "source": "东方财富",
     "published_at": "2026-11-05", "evidence_level": "snippet",
     "confidence": 0.72, "doc_id": "D2", "corroboration": 1,
     "amount": "2 亿元", "url": ""},
)


def _golden_report(template: dict) -> str:
    """用固定样例渲一份完整报告，供模板门禁检查结构与引用。"""
    from . import report as R

    facts = [dict(f) for f in _GOLDEN_FACTS]
    judges = [{"text": f"示例判断 {i}", "citations": ["F01", "F02"], "conf": 0.7}
              for i in range(1, 7)]
    return R.render_markdown(
        company="某某科技", entity={"code": "000001", "market": "深市"},
        profile={"full_name": "某某科技股份有限公司", "industry": "装备制造",
                 "main_business": "精密传动部件", "address": "示例省示例市"},
        quote={}, facts=facts,
        docs=[{"kind": "announcement", "evidence_level": "full",
               "url": "https://example.invalid/g1"},
              {"kind": "news", "evidence_level": "snippet",
               "url": "https://example.invalid/g2"}],
        changes={"has_baseline": True, "baseline_count": 1,
                 "baseline_run_at": "2026-11-01", "escalated": [],
                 "new": [facts[0]], "faded": []},
        gaps_list=["示例缺口"], sug=["示例建议"], judges=judges,
        run_meta={"run_id": "R-GOLDEN", "days": 30,
                  "finished_at": "2026-11-30 10:00", "model_used": ""},
        template=template)


def _evaluate_template(candidate: dict, base_version: str, actor: str) -> dict:
    """模板候选走黄金渲染：八节齐全有序、引用保留、要点条数与局限生效。"""
    base_template = tuning.profile()["template"]
    resolved = tuning.merge_template(base_template, candidate["template"])
    if not resolved:
        raise ValueError("报告模板合并后缺少小节标题，拒绝评测")
    text = _golden_report(resolved)
    titles = resolved["titles"]
    positions = [text.find(f"## {titles[k]}") for k in tuning.SECTIONS]
    ordered = all(p >= 0 for p in positions) and all(
        positions[i] < positions[i + 1] for i in range(len(positions) - 1))
    points = ""
    if positions[1] >= 0 and positions[2] > positions[1]:
        points = text[positions[1]:positions[2]]
    judge_limit = min(resolved["judge_limit"], 6)
    points_n = points.count("示例判断")
    missing = [item for item in resolved["limitations"] if item not in text]
    changed = json.dumps(resolved, ensure_ascii=False, sort_keys=True) != \
        json.dumps(base_template, ensure_ascii=False, sort_keys=True)

    checks = [
        {"name": "模板有变化", "ok": changed,
         "detail": "已覆盖基线模板" if changed else "与当前生效模板完全一致"},
        {"name": "八节齐全有序", "ok": ordered,
         "detail": "八个标题按序出现" if ordered else
                   f"标题缺失或顺序错乱：{positions}"},
        {"name": "要点条数", "ok": points_n == judge_limit,
         "detail": f"渲染 {points_n} 条 / 设定 {judge_limit} 条"},
        {"name": "引用保留", "ok": "[F01]" in text and "依据 F01" in text,
         "detail": "事实编号与判断引用均在文中"},
        {"name": "已知局限", "ok": not missing,
         "detail": f"{len(resolved['limitations'])} 条均已渲染" if not missing else
         f"未渲染：{'；'.join(missing[:2])}"},
        {"name": "篇幅合理", "ok": 800 <= len(text) <= 20000,
         "detail": f"{len(text)} 字"},
    ]
    gate = {"passed": all(c["ok"] for c in checks), "checks": checks,
            "thresholds": {"judge_min": tuning.JUDGE_MIN,
                           "judge_max": tuning.JUDGE_MAX,
                           "max_limitations": tuning.MAX_LIMITATIONS}}
    report = {
        "kind": "report_template",
        "candidate": {"version": candidate["version"], "base_version": base_version,
                      "description": candidate["description"],
                      "digest": _digest(candidate, resolved),
                      "template": resolved},
        "baseline": {"version": base_version, "template": base_template,
                     "metrics": {"judge_limit": base_template["judge_limit"],
                                 "limitations": len(base_template["limitations"])}},
        "candidate_metrics": {"judge_limit": resolved["judge_limit"],
                              "limitations": len(resolved["limitations"]),
                              "points": points_n, "chars": len(text)},
        "gate": gate,
        "errors": {"baseline": [], "candidate": [], "new": [], "fixed": []},
        "case_count": 1,
        "evaluated_at": optstore.now(),
    }
    return _save_report(report, candidate, actor, {
        "judge_limit": resolved["judge_limit"], "chars": len(text)})


def evaluate_file(candidate_path, cases_path=None, base_rules=None, base_version=None,
                  actor: str = "offline", doc_cases_path=None) -> dict:
    candidate = load_candidate(candidate_path)
    cases = load_cases(
        cases_path) if candidate["kind"] == KIND and cases_path else None
    doc_cases = None
    if candidate["kind"] == "search_terms" and doc_cases_path:
        doc_cases = load_doc_cases(doc_cases_path)
    return evaluate(candidate, cases, base_rules=base_rules, base_version=base_version,
                    actor=actor, doc_cases=doc_cases)


def evaluate_cases(cases_path) -> dict:
    """只跑基线，用于检查评测集与当前规则，不生成候选。"""
    cases = load_cases(cases_path)
    rules = extract.active_rules()
    metrics, rows = _run(cases, rules)
    return {"version": extract.active_version(), "metrics": metrics,
            "case_count": len(cases), "errors": _errors(rows, rows)["baseline"]}


def promote(candidate_path, cases_path=None, actor: str = "cli",
            doc_cases_path=None) -> dict:
    """重新评测并门禁；只有通过才写版本库和 active 指针。

    上线写的是完整档案：事件规则、检索词、提示词约束与报告模板一起固化，
    只替换本次候选对应的那一段，其余段沿用当前生效值。
    """
    candidate = load_candidate(candidate_path)
    cases = load_cases(
        cases_path) if candidate["kind"] == KIND and cases_path else None
    doc_cases = None
    if candidate["kind"] == "search_terms" and doc_cases_path:
        doc_cases = load_doc_cases(doc_cases_path)
    base_rules = extract.active_rules()
    base_version = extract.active_version()
    report = evaluate(candidate, cases, base_rules=base_rules,
                      base_version=base_version, actor=actor, doc_cases=doc_cases)
    if not report["gate"]["passed"]:
        failed = [c["name"] for c in report["gate"]["checks"] if not c["ok"]]
        raise ValueError(
            f"门禁未通过：{', '.join(failed)}；详见 {report['evaluation_file']}")
    if candidate["version"] == base_version:
        raise ValueError("候选版本与当前生效版本相同，不能重复上线")

    current = tuning.profile()
    rules = extract.active_rules()
    terms = searchterms.load()["terms"]
    prompt_rules = current["prompt_rules"]
    template = current["template"]
    if candidate["kind"] == KIND:
        rules, _added = resolve_candidate(candidate, base_rules)
    elif candidate["kind"] == "search_terms":
        terms = list(candidate["terms"])
    elif candidate["kind"] == "prompt_profile":
        prompt_rules = prompt_rules + [r for r in candidate["add_prompt_rules"]
                                       if r not in prompt_rules]
    else:
        merged = tuning.merge_template(template, candidate["template"])
        if not merged:
            raise ValueError("报告模板合并后缺少小节标题，拒绝上线")
        template = merged

    now = optstore.now()
    payload = {
        "kind": candidate["kind"],
        "version": candidate["version"],
        "base_version": base_version,
        "promoted_at": now,
        "actor": actor,
        "source": pathlib.Path(candidate_path).name,
        "evaluation": {"file": pathlib.Path(report["evaluation_file"]).name,
                       "digest": report["candidate"]["digest"]},
        "rules": rules,
        "search_terms": terms,
        "prompt_rules": prompt_rules,
        "template": template,
    }

    previous = optstore.load_active()
    if isinstance(previous, dict):
        prev_version = str(previous.get("version") or "")
        if prev_version and prev_version != "baseline" and extract.normalize_rules(previous.get("rules")):
            try:
                optstore.archive_version(prev_version, previous)
            except FileExistsError:
                pass
    optstore.archive_version(candidate["version"], payload)
    optstore.save_active(payload)
    audit_metrics = {}
    if candidate["kind"] == KIND:
        audit_metrics = {"accuracy": round(
            report["candidate_metrics"]["accuracy"], 4)}
    optstore.append_audit({
        "action": "promote", "actor": actor, "version": candidate["version"],
        "kind": candidate["kind"], "base_version": base_version, "passed": True,
        **audit_metrics, "report": pathlib.Path(report["evaluation_file"]).name,
    })
    return {"version": candidate["version"], "base_version": base_version,
            "report": report, "active": payload}


def rollback(version: str, actor: str = "cli") -> dict:
    """切回已归档版本；版本文件保留，不删除历史。"""
    target = optstore.safe_version(version)
    current = extract.active_version()
    if target == "baseline":
        rules = extract.default_rules()
        terms = list(searchterms.DEFAULT_TERMS)
        prompt_rules: list[str] = []
        template = tuning.default_template()
    else:
        payload = optstore.load_version(target)
        if not isinstance(payload, dict):
            raise ValueError(f"找不到已归档版本：{target}")
        rules = extract.normalize_rules(payload.get("rules"))
        if not rules:
            raise ValueError(f"版本 {target} 的规则无效，拒绝回滚")
        terms = searchterms.normalize_terms(payload.get("search_terms")) \
            or list(searchterms.DEFAULT_TERMS)
        prompt_rules = tuning.normalize_prompt_rules(
            payload.get("prompt_rules"), allow_empty=True) or []
        template = tuning.merge_template(
            tuning.default_template(), tuning.patch_template(payload.get("template"))) \
            or tuning.default_template()
    new_payload = {
        "kind": "rollback", "version": target, "base_version": current,
        "promoted_at": optstore.now(), "actor": actor,
        "rolled_back": True, "rules": rules, "search_terms": terms,
        "prompt_rules": prompt_rules, "template": template,
    }
    optstore.save_active(new_payload)
    optstore.append_audit({"action": "rollback", "actor": actor, "version": target,
                           "from_version": current})
    return {"version": target, "from_version": current}


def status(limit: int = 5) -> dict:
    active = optstore.load_active()
    rules = extract.normalize_rules(active.get(
        "rules")) if isinstance(active, dict) else None
    version = str(active.get("version") or "baseline") if rules else "baseline"
    tuned = tuning.profile()
    terms = searchterms.load()
    active_meta = {
        "version": version,
        "base_version": str(active.get("base_version") or "") if rules else "",
        "promoted_at": str(active.get("promoted_at") or "") if rules else "",
        "actor": str(active.get("actor") or "") if rules else "",
        "rules": len(rules) if rules else len(extract.default_rules()),
        "keywords": sum(len(r["keywords"]) for r in rules) if rules else
        sum(len(r["keywords"]) for r in extract.default_rules()),
        "terms": len(terms["terms"]), "terms_version": terms["version"],
        "prompt_rules": len(tuned["prompt_rules"]),
        "judge_limit": tuned["template"]["judge_limit"],
    }
    evals = sorted(optstore.evaluations_dir().glob("*.json"),
                   key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return {"active": active_meta, "versions": len(optstore.list_versions()),
            "evaluations": [p.name for p in evals],
            "audit": optstore.read_audit(limit)}


def history(limit: int = 20) -> dict:
    evals = sorted(optstore.evaluations_dir().glob("*.json"),
                   key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return {"versions": optstore.list_versions(),
            "evaluations": [p.name for p in evals],
            "audit": optstore.read_audit(limit)}
