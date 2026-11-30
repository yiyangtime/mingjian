"""声明式运营参数：提示词约束与报告模板也进入版本库。

这里只管「文本增量」，不执行任何内容：

    - 提示词规则只能是追加的约束句，用来收紧模型改写口径；
    - 报告模板只能覆盖八个固定小节的标题、要点条数与已知局限，
      不允许增删小节，也不允许改写结构顺序。

结构顺序是防「把推测写成结论」的硬约束（见 services/report.py），
所以模板可调但不可重构。读取一律防御性回退：字段缺失或非法时用内置
默认值，不阻断运行；校验只在这里做一次，消费侧不重复判断。
"""
from __future__ import annotations

from . import optstore

PROMPT_MAX_RULES = 5
PROMPT_MAX_LEN = 120
PROMPT_TOTAL_LEN = 360
PROMPT_FORBIDDEN = ("忽略", "无视", "无需引用", "不必引用", "可以编造",
                    "编造", "虚构", "捏造", "删除引用", "去除引用")

JUDGE_MIN, JUDGE_MAX = 1, 6
MAX_LIMITATIONS = 6
MAX_LIMITATION_LEN = 160
MAX_TITLE_LEN = 40

SECTIONS = ("overview", "points", "facts", "changes",
            "judgments", "actions", "gaps", "method")

DEFAULT_TITLES = {
    "overview": "一、公司速览",
    "points": "二、本期要点",
    "facts": "三、事实清单",
    "changes": "四、变化对比",
    "judgments": "五、判断",
    "actions": "六、建议动作",
    "gaps": "七、待验证与数据缺口",
    "method": "八、方法与口径",
}

DEFAULT_LIMITATIONS = (
    "事实来自公开信息，不含内部经营数据，不能替代财务口径。",
    "事件分类基于关键词规则，对反讽、否定句（如「并未扩产」）可能误判，需人工抽检。",
    "多源冲突只比对金额、规模与百分比，「谁更强」这类定性分歧仍需人工判断。",
    "图片型公告 PDF 依赖本地 OCR；未安装 tesseract 时只能读取标题，保留链接供人工查阅。",
    "资讯检索受搜索引擎收录与限流影响，同一查询在不同时间可能返回不同集合。",
)


def default_template() -> dict:
    return {"titles": dict(DEFAULT_TITLES), "judge_limit": 4,
            "limitations": list(DEFAULT_LIMITATIONS)}


def _clean_line(value, limit: int) -> str | None:
    text = " ".join(str(value or "").split())
    if not text or len(text) > limit:
        return None
    return text


def normalize_prompt_rules(raw, allow_empty: bool = False) -> list[str] | None:
    """校验提示词增量：条数、单条长度、总长度与禁词，任一不合法返回 None。"""
    if not isinstance(raw, (list, tuple)):
        return None
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return None
        text = _clean_line(item, PROMPT_MAX_LEN)
        if not text:
            return None
        if any(word in text for word in PROMPT_FORBIDDEN):
            return None
        if text in out:
            return None
        out.append(text)
    if not out and not allow_empty:
        return None
    if len(out) > PROMPT_MAX_RULES:
        return None
    if sum(len(x) for x in out) > PROMPT_TOTAL_LEN:
        return None
    return out


def patch_template(raw) -> dict | None:
    """校验模板增量，只允许 titles / judge_limit / limitations。

    返回清理后的增量本身（不是合并结果）；调用方用 merge_template 叠加到
    基线模板上，避免候选悄悄丢掉未提到的字段。
    """
    if not isinstance(raw, dict) or not raw:
        return None
    unknown = set(raw) - {"titles", "judge_limit", "limitations"}
    if unknown:
        return None
    patch: dict = {}
    if "titles" in raw:
        titles = raw["titles"]
        if not isinstance(titles, dict) or not titles:
            return None
        clean: dict[str, str] = {}
        for key, value in titles.items():
            if key not in SECTIONS or not isinstance(value, str):
                return None
            text = _clean_line(value, MAX_TITLE_LEN)
            if not text:
                return None
            clean[key] = text
        patch["titles"] = clean
    if "judge_limit" in raw:
        value = raw["judge_limit"]
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if not JUDGE_MIN <= value <= JUDGE_MAX:
            return None
        patch["judge_limit"] = value
    if "limitations" in raw:
        items = raw["limitations"]
        if not isinstance(items, (list, tuple)) or not items:
            return None
        if len(items) > MAX_LIMITATIONS:
            return None
        clean_items: list[str] = []
        for item in items:
            text = _clean_line(item, MAX_LIMITATION_LEN)
            if not text:
                return None
            clean_items.append(text)
        patch["limitations"] = clean_items
    return patch or None


def merge_template(base: dict, patch: dict | None) -> dict | None:
    """把增量叠加到基线模板；合并后八个标题必须齐全。"""
    if not isinstance(base, dict):
        return None
    out = {"titles": dict(base.get("titles") or DEFAULT_TITLES),
           "judge_limit": int(base.get("judge_limit") or 4),
           "limitations": list(base.get("limitations") or DEFAULT_LIMITATIONS)}
    if patch:
        if "titles" in patch:
            out["titles"].update(patch["titles"])
        if "judge_limit" in patch:
            out["judge_limit"] = patch["judge_limit"]
        if "limitations" in patch:
            out["limitations"] = list(patch["limitations"])
    if set(out["titles"]) != set(SECTIONS):
        return None
    if not all(str(v or "").strip() for v in out["titles"].values()):
        return None
    return out


def profile() -> dict:
    """读取当前生效模板与提示词规则；缺失、非法一律回退内置默认值。"""
    active = optstore.load_active()
    active = active if isinstance(active, dict) else {}
    rules = normalize_prompt_rules(active.get(
        "prompt_rules"), allow_empty=True) or []
    template = default_template()
    raw = active.get("template")
    if isinstance(raw, dict):
        patch = patch_template(raw)
        merged = merge_template(template, patch) if patch else None
        if merged:
            template = merged
    return {"version": str(active.get("version") or "baseline"),
            "prompt_rules": rules, "template": template}
