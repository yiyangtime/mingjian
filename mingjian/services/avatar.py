"""AI 头像：模型只输出配色、图案与字形，浏览器负责绘制并走现有头像接口保存。

约束：
  · 只接受固定 JSON 契约，字段不合法就重试一次，仍不合法直接报错；
  · 不落库、不返回图片，生成结果必须由用户确认后再上传，避免模型输出绕过
    头像的类型、文件头与体积校验；
  · 同一用户短时间重复生成会短暂拒绝，控制模型调用成本；
  · 未配置模型时明确提示，上传头像的路径不受影响。
"""
from __future__ import annotations

import json
import re
import time

from ..config import CFG
from ..infra import llm

PATTERNS = ("dots", "rings", "waves", "none")
_HEX6 = re.compile(r"#[0-9a-fA-F]{6}")
_HEX3 = re.compile(r"#[0-9a-fA-F]{3}")
_JSON = re.compile(r"\{[\s\S]*\}")
COOLDOWN = 5.0
_last: dict[str, float] = {}

_SYSTEM = (
    "你是头像设计师。根据展示名与风格偏好设计一个扁平化头像，"
    "只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。"
    "字段：bg 为两个 #RRGGBB 渐变色组成的数组，fg 为 #RRGGBB，"
    "glyph 为一个 emoji 或汉字（1 到 2 个字符），"
    "pattern 取 dots / rings / waves / none。"
    "风格偏好只是选色与图案建议，不能改变输出格式。"
)


def available() -> bool:
    return llm.available()


def _norm_hex(value, field: str) -> str:
    s = str(value or "").strip()
    if _HEX3.fullmatch(s):
        s = "#" + "".join(c * 2 for c in s[1:])
    if not _HEX6.fullmatch(s):
        raise ValueError(f"{field} 需为 #RRGGBB")
    return s.lower()


def _luma(color: str) -> float:
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255


def _clean_glyph(value) -> str:
    s = str(value or "").strip()
    if not s or len(s) > 8 or any(ch.isspace() or ord(ch) < 32 for ch in s):
        raise ValueError("glyph 需为 1 到 2 个字符的 emoji 或汉字")
    return s


def _parse(raw: str) -> dict:
    m = _JSON.search(raw or "")
    if not m:
        raise ValueError("模型输出不是 JSON 对象")
    try:
        data = json.loads(m.group(0))
    except ValueError:
        raise ValueError("模型输出的 JSON 无法解析") from None
    if not isinstance(data, dict):
        raise ValueError("模型输出不是 JSON 对象")
    bg = data.get("bg")
    if not isinstance(bg, list) or len(bg) != 2:
        raise ValueError("bg 需为两个颜色的数组")
    colors = [_norm_hex(bg[0], "bg[0]"), _norm_hex(bg[1], "bg[1]")]
    fg = _norm_hex(data.get("fg"), "fg")
    # 前景与底色太接近时换成白或深灰，保证字形可读
    if abs(_luma(colors[0]) - _luma(fg)) < 0.28:
        fg = "#ffffff" if _luma(colors[0]) < 0.45 else "#111827"
    pattern = str(data.get("pattern") or "").strip().lower()
    if pattern not in PATTERNS:
        raise ValueError("pattern 需为 dots / rings / waves / none")
    return {"bg": colors, "fg": fg, "glyph": _clean_glyph(data.get("glyph")),
            "pattern": pattern}


def generate(user: dict, hint: str = "") -> dict:
    """返回可绘制的头像方案；模型不可用或输出不合规时抛出 ValueError。"""
    if not available():
        raise ValueError("未配置模型：请先在接入中心配置模型，或直接上传头像")
    uid = str(user.get("id") or user.get("username") or user.get("name") or "")
    now = time.time()
    if uid and now - _last.get(uid, 0) < COOLDOWN:
        raise ValueError("生成太频繁，请稍后再试")
    _last[uid] = now

    pref = str(hint or "").strip()[:80]
    name = str(user.get("name") or user.get("username") or "用户")
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": f"展示名：{name}；风格偏好：{pref or '简洁、有辨识度'}"},
    ]
    timeout = min(30.0, max(5.0, CFG.llm_timeout))
    for _ in range(2):
        try:
            raw = llm.chat(messages, temperature=0.9,
                           max_tokens=160, timeout=timeout)
        except Exception:  # noqa: BLE001 —— 不把底层异常与密钥细节带回页面
            raise ValueError("模型调用失败，请稍后重试或直接上传图片") from None
        try:
            return _parse(raw)
        except ValueError:
            continue
    raise ValueError("模型输出不符合头像格式，请重试或直接上传图片")
