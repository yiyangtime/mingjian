"""网页正文抽取：内置规则为主，trafilatura 为可选后端。

调用方只关心 (正文, 实际后端)。trafilatura 未安装、导入失败、抽取为空或抛异常，
一律静默回退到 core.textproc.extract_main，不改变材料落库契约。
"""
from __future__ import annotations

import logging

from ..config import CFG
from ..core.textproc import cjk_count, extract_main

LOG = logging.getLogger("mingjian.bodytext")

# 与第 3 步的正文门槛一致：低于这个中文字数视为没读到正文
MIN_CJK = 150


def backend() -> str:
    val = str(getattr(CFG, "extract", "") or "").strip().lower()
    return "trafilatura" if val == "trafilatura" else "builtin"


def installed() -> bool:
    try:
        import trafilatura  # noqa: F401
        return True
    except Exception:
        return False


def extract(html: str, title: str = "") -> tuple[str, str]:
    """返回 (正文, 实际后端)；实际后端用于留痕与统计，不影响调用方逻辑。"""
    if backend() == "trafilatura":
        text = _via_trafilatura(html)
        if cjk_count(text) >= MIN_CJK:
            return text, "trafilatura"
    return extract_main(html, title), "builtin"


def _via_trafilatura(html: str) -> str:
    try:
        import trafilatura
    except Exception:
        LOG.info("未安装 trafilatura，正文抽取使用内置规则")
        return ""
    try:
        out = trafilatura.extract(
            html or "",
            include_comments=False,
            include_tables=False,
            favor_precision=False,
            output_format="txt",
        )
    except Exception as e:  # 第三方解析失败不应影响整批采集
        LOG.info("trafilatura 抽取失败，回退内置规则：%s", type(e).__name__)
        return ""
    return _tidy(out or "")


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)
