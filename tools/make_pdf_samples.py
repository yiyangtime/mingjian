"""生成 PDF 自测样例（纯标准库，不依赖第三方库或外部工具）。

跑法：python tools/make_pdf_samples.py

产物已随仓库提交，selftest_all.py 直接读取，不需要本机安装 tesseract：
  tools/selftest_samples/表格样例.pdf    文本层 + 三列表格（含小数、百分比）
  tools/selftest_samples/扫描件样例.pdf  只有一张灰度图片，没有文本层

样例刻意做小：只为验证 ToUnicode 还原、表格坐标聚类与图片兜底路径，
不代表真实公告的排版复杂度。
"""
from __future__ import annotations

import pathlib
import zlib

OUT = pathlib.Path(__file__).resolve().parent / "selftest_samples"


def pdf_bytes(objects: dict[int, bytes]) -> bytes:
    """按对象号拼出一份带 xref 的最小 PDF。"""
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for num in sorted(objects):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode() + objects[num] + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for num in sorted(objects):
        out += f"{offsets[num]:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def stream(data: bytes, extra: bytes = b"") -> bytes:
    """压缩后的流对象；/Length 按压缩后长度写。"""
    packed = zlib.compress(data)
    return (b"<< /Length " + str(len(packed)).encode() + extra
            + b" /Filter /FlateDecode >>\nstream\n" + packed + b"\nendstream")


def text_pdf() -> bytes:
    rows = [
        ("项目", "2024年", "2025年"),
        ("营业收入（万元）", "12300.50", "15800.20"),
        ("归母净利润（万元）", "1200.30", "1650.80"),
        ("研发投入（万元）", "800.00", "1050.00"),
        ("毛利率", "21.5%", "24.8%"),
    ]
    chars = sorted({c for row in rows for cell in row for c in cell})
    code = {c: i + 1 for i, c in enumerate(chars)}
    cmap = (b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            + f"{len(chars)} beginbfchar\n".encode()
            + b"".join(f"<{code[c]:04X}> <{ord(c):04X}>\n".encode()
                       for c in chars)
            + b"endbfchar\nendcmap\nend\nend\n")

    lines = [b"BT", b"/F1 9 Tf"]
    for r, row in enumerate(rows):
        y = 750 - r * 24
        for c, cell in enumerate(row):
            x = 60 + c * 150
            h = "".join(f"{code[ch]:04X}" for ch in cell)
            lines.append(f"1 0 0 1 {x} {y} Tm <{h}> Tj".encode())
    lines.append(b"ET")

    return pdf_bytes({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"),
        4: stream(b"\n".join(lines)),
        5: (b"<< /Type /Font /Subtype /Type0 /BaseFont /SimSun "
            b"/Encoding /Identity-H /DescendantFonts [7 0 R] /ToUnicode 6 0 R >>"),
        6: stream(cmap),
        7: (b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /SimSun "
            b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
            b"/Supplement 0 >> >>"),
    })


def scan_pdf() -> bytes:
    """无文本层：整页只有一张 8 位灰度图（几行模拟文字的黑块）。"""
    w, h = 300, 120
    pixels = bytearray()
    for y in range(h):
        band = (20 <= y < 40) or (60 <= y < 80)
        for x in range(w):
            ink = band and 20 <= x < 280 and (x // 6) % 3 != 0
            pixels.append(30 if ink else 250)

    return pdf_bytes({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /XObject << /Im1 5 0 R >> >> /Contents 4 0 R >>"),
        4: stream(b"q 595 0 0 842 0 0 cm /Im1 Do Q"),
        5: stream(bytes(pixels),
                  extra=(f" /Type /XObject /Subtype /Image /Width {w} "
                         f"/Height {h} /ColorSpace /DeviceGray "
                         f"/BitsPerComponent 8").encode()),
    })


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in (("表格样例.pdf", text_pdf()), ("扫描件样例.pdf", scan_pdf())):
        path = OUT / name
        path.write_bytes(data)
        print(f"{path.name}  {len(data)} 字节")


if __name__ == "__main__":
    main()
