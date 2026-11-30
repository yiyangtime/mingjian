"""资讯检索词：声明式、可版本固定，按文档级召回门禁上线。

检索词决定采集阶段能发现什么，比分类词更靠前。读取优先级：

    1. 已上线的优化版本（active_event_rules.json 里的 search_terms）；
    2. 本地文件覆盖（data/optimizer/search_terms.json）；
    3. 内置基线。

检索词候选由 optimize eval / promote 控制：没有标注语料时不设门禁，文件只能
人工编辑；有了文档级召回样本（doc_cases）后，候选版本必须通过命中率不降、
噪声不升、新增词有依据三项检查。运行开始时只读一次，版本写入 runs.params。
"""
from __future__ import annotations

import pathlib

from ..infra import optstore
from ..infra.sources import eastmoney

DEFAULT_TERMS: tuple[str, ...] = eastmoney.DEFAULT_TERMS
MIN_TERMS = 2
MAX_TERMS = 8
MAX_TERM_LEN = 40


def file_path() -> pathlib.Path:
    return optstore.OPT_DIR / "search_terms.json"


def normalize_terms(raw) -> list[str] | None:
    """校验并归一化检索词；不合法返回 None，由调用方回退基线。"""
    if not isinstance(raw, (list, tuple)):
        return None
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return None
        term = " ".join(item.split())
        if not term or len(term) > MAX_TERM_LEN:
            return None
        if term not in out:
            out.append(term)
    if not MIN_TERMS <= len(out) <= MAX_TERMS:
        return None
    return out


def load() -> dict:
    """读取生效检索词；已上线版本优先，其次本地文件，最后内置基线。"""
    active = optstore.load_active()
    if isinstance(active, dict):
        terms = normalize_terms(active.get("search_terms"))
        try:
            version = optstore.safe_version(str(active.get("version") or ""))
        except ValueError:
            version = ""
        if terms and version:
            return {"version": version, "terms": terms, "source": "active"}
    path = file_path()
    data = optstore.read_json(path)
    if isinstance(data, dict):
        terms = normalize_terms(data.get("terms"))
        try:
            version = optstore.safe_version(str(data.get("version") or ""))
        except ValueError:
            version = ""
        if terms and version:
            return {"version": version, "terms": terms, "source": path.name}
    return {"version": "baseline", "terms": list(DEFAULT_TERMS), "source": "builtin"}


def active_version() -> str:
    return load()["version"]


def active_terms() -> list[str]:
    return load()["terms"]
