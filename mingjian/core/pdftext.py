"""
PDF 文本提取（纯标准库）。

只为一件事服务：把巨潮的公告 PDF 变成可检索、可引用的文字。
做法是解析 ToUnicode CMap，把 CID 字形码还原成 Unicode——
中文 PDF 基本都是这种结构，不做这一步就只能拿到一堆 <0014> 这样的乱码。

限制（必须如实告知，不能让上层误以为都能读）：
  · 纯扫描件（无文本层）优先抽内嵌图片走本机 tesseract，未安装时返回空串，
    上层标记"需人工查看"；OCR 需要外部命令，不随程序安装；
  · 表格只能按文本坐标聚类还原简单行列，复杂合并单元格不保证；
  · 复杂排版（多栏）只能按内容流顺序输出，不保证阅读顺序；
  · 只取前若干内容流，超长文件会截断。
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import struct
import subprocess
import tempfile
import zlib

from ..config import CFG

_OBJ_RE = re.compile(rb"(\d+)\s+0\s+obj\b(.*?)endobj", re.S)
_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\n?endstream", re.S)
_BFCHAR = re.compile(rb"beginbfchar(.*?)endbfchar", re.S)
_BFRANGE = re.compile(rb"beginbfrange(.*?)endbfrange", re.S)
_PAIR = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_RANGE = re.compile(
    rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<([0-9A-Fa-f]+)>|\[(.*?)\])", re.S)


def _hex_to_text(h: bytes) -> str:
    try:
        return bytes.fromhex(h.decode("ascii", "ignore")).decode("utf-16-be", "ignore")
    except Exception:
        return ""


def _inflate(raw: bytes) -> bytes | None:
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS, 15 + 32):
        try:
            return zlib.decompress(raw, wbits)
        except Exception:
            continue
    return None


def _objects(data: bytes) -> dict[int, bytes]:
    return {int(m.group(1)): m.group(2) for m in _OBJ_RE.finditer(data)}


def _stream_body(obj: bytes) -> bytes | None:
    m = _STREAM_RE.search(obj)
    if not m:
        return None
    raw = m.group(1)
    return _inflate(raw) if b"FlateDecode" in obj else raw


def _parse_cmap(body: bytes) -> tuple[dict[int, str], int]:
    """返回 (码→文字, 码宽)。码宽 2 表示 CID 双字节。"""
    cmap: dict[int, str] = {}
    width = 1
    for blk in _BFCHAR.findall(body):
        for src, dst in _PAIR.findall(blk):
            code = int(src, 16)
            width = max(width, 2 if len(src) > 2 else 1)
            cmap[code] = _hex_to_text(dst)
    for blk in _BFRANGE.findall(body):
        for m in _RANGE.finditer(blk):
            lo, hi = int(m.group(1), 16), int(m.group(2), 16)
            width = max(width, 2 if len(m.group(1)) > 2 else 1)
            n = hi - lo
            if n < 0 or n > 65535:
                continue
            if m.group(4):  # <dst> 递进
                base = bytes.fromhex(m.group(4).decode()).decode(
                    "utf-16-be", "ignore")
                if not base:
                    continue
                head, last = base[:-1], ord(base[-1])
                for off in range(n + 1):
                    cmap[lo + off] = head + chr(last + off)
            elif m.group(5) is not None:
                items = re.findall(rb"<([0-9A-Fa-f]+)>", m.group(5))
                for off, it in enumerate(items[:n + 1]):
                    cmap[lo + off] = _hex_to_text(it)
    return cmap, width


def build_font_maps(data: bytes) -> tuple[dict[str, tuple[dict[int, str], int]], dict[int, str]]:
    """
    返回 ({字体资源名: (映射, 码宽)}, 合并映射)。
    资源名来自 /Font << /FT8 12 0 R >>，与内容流里的 /FT8 .. Tf 对应。
    """
    objs = _objects(data)
    # 对象号 → 映射
    obj_map: dict[int, tuple[dict[int, str], int]] = {}
    for num, obj in objs.items():
        m = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", obj)
        if not m:
            continue
        tgt = int(m.group(1))
        target = objs.get(tgt)
        if target is None:
            continue
        body = _stream_body(target)
        if not body:
            continue
        cmap, width = _parse_cmap(body)
        if cmap:
            obj_map[num] = (cmap, width)

    # 资源名 → 映射
    named: dict[str, tuple[dict[int, str], int]] = {}
    for obj in objs.values():
        for fm in re.finditer(rb"/Font\s*<<(.{0,4000}?)>>", obj, re.S):
            for nm, onum in re.findall(rb"/([#\w\-\+\.]+)\s+(\d+)\s+0\s+R", fm.group(1)):
                oi = int(onum)
                if oi in obj_map:
                    named[nm.decode("latin-1")] = obj_map[oi]

    merged: dict[int, str] = {}
    for cm, _w in obj_map.values():
        merged.update(cm)
    return named, merged


def _decode_codes(raw: bytes, cmap: dict[int, str] | None, width: int) -> str:
    out = []
    step = 2 if width == 2 else 1
    for i in range(0, len(raw) - step + 1, step):
        code = int.from_bytes(raw[i:i + step], "big")
        if cmap and code in cmap:
            out.append(cmap[code])
        elif not cmap and 0x4E00 <= code <= 0x9FFF:
            out.append(chr(code))
        elif not cmap and 32 <= code < 127:
            out.append(chr(code))
    return "".join(out)


_LIT_ESC = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b",
            b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}


def _literal_bytes(raw: bytes) -> bytes:
    """还原 PDF 字面量字符串的转义（\\( \\) \\\\ \\ddd 等）。"""
    out = bytearray()
    i = 0
    while i < len(raw):
        if raw[i:i + 1] != b"\\":
            out.extend(raw[i:i + 1])
            i += 1
            continue
        i += 1
        if i >= len(raw):
            break
        e = raw[i:i + 1]
        if e in _LIT_ESC:
            out.extend(_LIT_ESC[e])
            i += 1
        elif e.isdigit():
            j = i
            while j < len(raw) and j < i + 3 and raw[j:j + 1].isdigit():
                j += 1
            out.append(int(raw[i:j], 8) & 0xFF)
            i = j
        elif e in (b"\n", b"\r"):
            i += 1
        else:
            out.extend(e)
            i += 1
    return bytes(out)


_TOKEN = re.compile(
    rb"<([0-9A-Fa-f\s]+)>\s*Tj"
    rb"|\(((?:[^()\\]|\\.)*)\)\s*Tj"
    rb"|\[(.*?)\]\s*TJ"
    rb"|/([#\w\-\+\.]+)\s+[\d.]+\s+Tf"
    rb"|\bET\b|\bTd\b|\bTD\b|\bT\*", re.S)


def _is_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-" or b"%PDF-" in data[:1024]


def _text_streams(objs: dict[int, bytes], limit: int = 60) -> list[bytes]:
    """解压后含文本操作符的内容流，按对象号顺序。"""
    streams: list[bytes] = []
    for num in sorted(objs):
        if b"/ToUnicode" in objs[num]:
            continue
        body = _stream_body(objs[num])
        if not body:
            continue
        if b"Tj" in body or b"TJ" in body:
            streams.append(body)
        if len(streams) >= limit:
            break
    return streams


def extract_text(data: bytes, max_chars: int = 24000) -> str:
    """尽力提取 PDF 文字。失败返回空串。"""
    if not _is_pdf(data):
        return ""
    named, merged = build_font_maps(data)
    objs = _objects(data)
    streams = _text_streams(objs)

    chunks: list[str] = []
    total = 0
    for body in streams:
        cur: tuple[dict[int, str] | None, int] = (
            merged or None, 2 if merged else 1)
        for m in _TOKEN.finditer(body):
            if m.group(4):
                nm = m.group(4).decode("latin-1")
                cur = named.get(nm, cur)
            elif m.group(1) is not None:
                h = re.sub(rb"\s", b"", m.group(1))
                if len(h) % 2:
                    h += b"0"
                chunks.append(_decode_codes(
                    bytes.fromhex(h.decode()), cur[0], cur[1]))
            elif m.group(2) is not None:
                chunks.append(_decode_codes(
                    _literal_bytes(m.group(2)), cur[0], cur[1]))
            elif m.group(3) is not None:
                for sm in re.finditer(rb"<([0-9A-Fa-f\s]+)>|\(((?:[^()\\]|\\.)*)\)", m.group(3)):
                    if sm.group(1) is not None:
                        h = re.sub(rb"\s", b"", sm.group(1))
                        if len(h) % 2:
                            h += b"0"
                        chunks.append(_decode_codes(
                            bytes.fromhex(h.decode()), cur[0], cur[1]))
                    else:
                        chunks.append(_decode_codes(
                            _literal_bytes(sm.group(2)), cur[0], cur[1]))
                chunks.append("")
            elif m.group(0).strip() in (b"Td", b"TD", b"T*"):
                chunks.append(" ")
            elif m.group(0).strip() == b"ET":
                chunks.append("\n")
        chunks.append("\n")
        total = sum(len(c) for c in chunks)
        if total > max_chars:
            break

    text = "".join(chunks)
    text = text.replace("\x00", "")
    lines = []
    for ln in text.split("\n"):
        ln = _tidy(ln)
        if ln:
            lines.append(ln)
    return "\n".join(_merge_fragments(lines))[:max_chars]


_CJK_NEI = re.compile(
    r"(?<=[\u4e00-\u9fff：；，。、（）《》“”])[ ]+(?=[\u4e00-\u9fff：；，。、（）《》“”0-9A-Za-z])")
_DIGIT_NEI = re.compile(r"(?<=\d)[ ]+(?=[\d.%])")


_SENT_END = re.compile(r"[。！？；：!?;:]$")


def _merge_fragments(lines: list[str]) -> list[str]:
    """
    PDF 逐字定位会把一句话拆成多行（甚至每行几个字）。
    这里按标点把碎片拼回句子，否则证据句永远是"（二）公司以集中竞价交易方式回购股份，符合下列要求："这种半句。
    """
    out: list[str] = []
    buf = ""
    for ln in lines:
        buf = (buf + ln) if buf else ln
        if _SENT_END.search(buf) or len(buf) >= 130:
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return out


def _tidy(line: str) -> str:
    """PDF 逐字定位会把中文拆成"证 券 代 码"，这里合回去。"""
    s = re.sub(r"[ \t]{2,}", " ", line).strip()
    s = _CJK_NEI.sub("", s)
    s = _DIGIT_NEI.sub("", s)
    return s


def looks_like_text(text: str, min_cjk: int = 60) -> bool:
    n = len(re.findall(r"[\u4e00-\u9fff]", text or ""))
    return n >= min_cjk


# ---------------------------------------------------------------- 表格与图片 OCR

_RUN = re.compile(
    rb"<(?P<hex>[0-9A-Fa-f\s]+)>\s*Tj"
    rb"|\((?P<lit>(?:[^()\\]|\\.)*)\)\s*Tj"
    rb"|\[(?P<arr>.*?)\]\s*TJ"
    rb"|(?:-?[\d.]+\s+){4}(?P<tx>-?[\d.]+)\s+(?P<ty>-?[\d.]+)\s+Tm"
    rb"|(?P<dx>-?[\d.]+)\s+(?P<dy>-?[\d.]+)\s+(?P<tdop>Td|TD)"
    rb"|/(?P<font>[#\w\-\+\.]+)\s+(?P<size>\d+(?:\.\d+)?)\s+Tf"
    rb"|\b(?P<star>T\*)\b|\bBT\b|\bET\b", re.S)

_NUM_CELL = re.compile(
    r"^[¥￥$]?-?\d[\d,]*(?:\.\d+)?(?:%|万元|亿元|元|万|亿|吨|台|套|个)?$")


def _num(raw: bytes | None, default: float = 0.0) -> float:
    try:
        return float(raw.decode("ascii")) if raw is not None else default
    except (AttributeError, ValueError):
        return default


def _decode_run_text(g: dict, cur: tuple[dict[int, str] | None, int]) -> str:
    if g["hex"] is not None:
        h = re.sub(rb"\s", b"", g["hex"])
        if len(h) % 2:
            h += b"0"
        return _decode_codes(bytes.fromhex(h.decode()), cur[0], cur[1])
    if g["lit"] is not None:
        return _decode_codes(_literal_bytes(g["lit"]), cur[0], cur[1])
    if g["arr"] is not None:
        text = ""
        for sm in re.finditer(rb"<([0-9A-Fa-f\s]+)>|\(((?:[^()\\]|\\.)*)\)", g["arr"]):
            if sm.group(1) is not None:
                h = re.sub(rb"\s", b"", sm.group(1))
                if len(h) % 2:
                    h += b"0"
                text += _decode_codes(bytes.fromhex(h.decode()),
                                      cur[0], cur[1])
            else:
                text += _decode_codes(_literal_bytes(sm.group(2)),
                                      cur[0], cur[1])
        return text
    return ""


def _positioned_runs(body: bytes, named, merged) -> list[tuple[float, float, str]]:
    """按 Tm / Td / TD / T* 追踪文字坐标，供表格聚类用（不处理旋转）。"""
    cur: tuple[dict[int, str] | None, int] = (
        merged or None, 2 if merged else 1)
    size, x, y, lead = 10.0, 0.0, 0.0, 0.0
    runs: list[tuple[float, float, str]] = []
    for m in _RUN.finditer(body):
        g = m.groupdict()
        if g["font"]:
            cur = named.get(g["font"].decode("latin-1"), cur)
        elif g["size"]:
            size = _num(g["size"], 10.0) or 10.0
        elif g["tx"] is not None:
            x, y = _num(g["tx"]), _num(g["ty"])
        elif g["dx"] is not None:
            dx, dy = _num(g["dx"]), _num(g["dy"])
            x, y = x + dx, y + dy
            if g["tdop"] == b"TD":
                lead = -dy
        elif g["star"]:
            y -= lead
        else:
            text = _decode_run_text(g, cur).strip()
            if text:
                runs.append((x, y, text))
            x += len(text) * size * 0.55
    return runs


def _row_groups(runs, tolerance: float = 4.0) -> list[list[str]]:
    """同一 y 的文字归一行，按 x 排序；只保留 3—12 个短单元格的行。"""
    items = [(x, y, t) for x, y, t in runs if 0 < len(t) <= 24]
    items.sort(key=lambda it: (-it[1], it[0]))
    groups: list[list[tuple[float, float, str]]] = []
    for it in items:
        if groups and abs(groups[-1][-1][1] - it[1]) <= tolerance:
            groups[-1].append(it)
        else:
            groups.append([it])
    rows: list[list[str]] = []
    for group in groups:
        group.sort(key=lambda it: it[0])
        cells: list[str] = []
        for _x, _y, text in group:
            if text not in cells:
                cells.append(text)
        if 3 <= len(cells) <= 12:
            rows.append(cells)
    return rows


def extract_table_rows(data: bytes, max_rows: int = 40) -> list[list[str]]:
    """按文本坐标聚类还原简单表格的行列结构。

    只认“至少两行、每行 3—12 个短单元格、多数行含数字”的布局；普通段落
    不会被当成表格。复杂合并单元格与旋转排版不保证。
    """
    if not _is_pdf(data):
        return []
    named, merged = build_font_maps(data)
    objs = _objects(data)
    rows: list[list[str]] = []
    for body in _text_streams(objs):
        rows.extend(_row_groups(_positioned_runs(body, named, merged)))
        if len(rows) >= max_rows:
            break
    rows = rows[:max_rows]
    if len(rows) < 2:
        return []
    numeric = sum(1 for row in rows if any(_NUM_CELL.match(cell)
                  for cell in row))
    if numeric < max(1, len(rows) // 2):
        return []
    return rows


def format_table(rows: list[list[str]]) -> str:
    return "\n".join(" | ".join(row) for row in rows)


_IMG_OBJ = re.compile(rb"/Subtype\s*/Image")


def _image_png(obj: bytes, raw: bytes) -> bytes:
    """Flate 原始像素包成 PNG 交给 tesseract；只支持 8 位灰度 / RGB。"""
    wm = re.search(rb"/Width\s+(\d+)", obj)
    hm = re.search(rb"/Height\s+(\d+)", obj)
    if not wm or not hm or b"/DecodeParms" in obj:
        return b""
    w, h = int(wm.group(1)), int(hm.group(1))
    if b"/DeviceGray" in obj:
        channels, ctype = 1, 0
    elif b"/DeviceRGB" in obj:
        channels, ctype = 3, 2
    else:
        return b""
    stride = w * channels
    if w <= 0 or h <= 0 or len(raw) < stride * h:
        return b""
    scan = b"".join(b"\x00" + raw[y * stride:(y + 1) * stride]
                    for y in range(h))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b""))


def embedded_images(data: bytes, limit: int = 6) -> list[bytes]:
    """抽取可 OCR 的页内图片：JPEG 原样，Flate 灰度 / RGB 像素包成 PNG。"""
    if not _is_pdf(data):
        return []
    images: list[bytes] = []
    for obj in _objects(data).values():
        if not _IMG_OBJ.search(obj):
            continue
        body = _stream_body(obj)
        if not body:
            continue
        if b"/DCTDecode" in obj and body[:2] == b"\xff\xd8":
            images.append(body)
        elif b"/FlateDecode" in obj:
            png = _image_png(obj, body)
            if png:
                images.append(png)
        if len(images) >= limit:
            break
    return images


def _ocr_argv() -> list[str]:
    """OCR 命令：MINGJIAN_OCR_CMD 可带参数（如 tesseract --psm 6），留空找 PATH。"""
    raw = CFG.ocr_cmd.strip()
    if not raw:
        exe = shutil.which("tesseract")
        return [exe] if exe else []
    try:
        parts = shlex.split(raw, posix=(os.name != "nt"))
    except ValueError:
        return [raw]
    if os.name == "nt":
        parts = [p[1:-1] if len(p) > 1 and p[0] == p[-1]
                 == '"' else p for p in parts]
    return [p for p in parts if p]


def _run_ocr(path: str, argv: list[str], lang: str, timeout: float) -> str:
    """调用 tesseract（命令行风格：<cmd> <图片> stdout -l <语言>）；失败返回空串。"""
    try:
        r = subprocess.run([*argv, path, "stdout", "-l", lang],
                           capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    if r.returncode != 0:
        return ""
    return r.stdout.decode("utf-8", "ignore")


def ocr_text(data: bytes) -> tuple[str, str]:
    """对页内图片跑本机 tesseract。返回 (文字, 失败原因)。"""
    images = embedded_images(data)
    if not images:
        return "", "没有可 OCR 的内嵌图片"
    argv = _ocr_argv()
    if not argv:
        return "", "未安装 tesseract（可用 MINGJIAN_OCR_CMD 指定路径）"
    out: list[str] = []
    for image in images[:max(1, int(CFG.ocr_max_pages))]:
        suffix = ".jpg" if image[:2] == b"\xff\xd8" else ".png"
        try:
            tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        except OSError:
            return "", "无法创建 OCR 临时文件"
        try:
            tmp.write(image)
            tmp.close()
            text = _run_ocr(tmp.name, argv, CFG.ocr_lang, CFG.ocr_timeout)
        finally:
            tmp.close()
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        if text.strip():
            out.append(text.strip())
    if not out:
        return "", "OCR 未识别出文字"
    return "\n".join(out), ""


def read_document(data: bytes) -> dict:
    """PDF 读取总入口：文本层 → 表格行列 → OCR 兜底。

    返回 {"ok", "text", "via", "note"}；via 为 text / table / ocr / empty。
    表格与 OCR 都是尽力而为：未装 tesseract 时扫描件仍标记为图片型。
    """
    text = extract_text(data)
    rows = extract_table_rows(data)
    table = format_table(rows)
    if table:
        text = (text + "\n\n" if text.strip() else "") + "【表格】\n" + table
    strong = looks_like_text(text)
    if strong or table:
        note = "自解析（ToUnicode）" + (" + 表格" if table else "")
        return {"ok": True, "text": text, "via": "text" if strong else "table",
                "note": note, "rows": len(rows)}
    ocr, why = ocr_text(data)
    if ocr.strip():
        merged = ocr.strip() + (("\n\n【表格】\n" + table) if table else "")
        return {"ok": True, "text": merged, "via": "ocr", "note": "OCR（tesseract）",
                "rows": len(rows)}
    note = "未取到文本层（疑似扫描件）" + (f"；{why}" if why else "")
    return {"ok": False, "text": text, "via": "empty", "note": note, "rows": len(rows)}
