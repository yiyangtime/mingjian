"""
最小 DOCX 生成器：标准库 zipfile + XML，不引入 python-docx。

只覆盖报告需要的元素：标题、正文、引用、有序/无序列表、表格、分隔线与行内加粗。
版式按 A4、2cm 页边距；中文字体走 styles.xml 的 eastAsia（等线），
标题层级与正文样式固定，保证 Word 打开即可交付，不需要再手工排版。
"""
from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults>
  <w:rPrDefault><w:rPr>
    <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="等线"/>
    <w:sz w:val="22"/><w:szCs w:val="22"/>
    <w:lang w:val="en-US" w:eastAsia="zh-CN"/>
  </w:rPr></w:rPrDefault>
  <w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="336" w:lineRule="auto"/></w:pPr></w:pPrDefault>
</w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal">
  <w:name w:val="Normal"/><w:qFormat/>
</w:style>
<w:style w:type="paragraph" w:styleId="Heading1">
  <w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
  <w:pPr><w:keepNext/><w:spacing w:before="240" w:after="200"/><w:outlineLvl w:val="0"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="36"/><w:szCs w:val="36"/><w:color w:val="1F2937"/></w:rPr>
</w:style>
<w:style w:type="paragraph" w:styleId="Heading2">
  <w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
  <w:pPr><w:keepNext/><w:spacing w:before="280" w:after="140"/><w:outlineLvl w:val="1"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="30"/><w:szCs w:val="30"/><w:color w:val="1F2937"/></w:rPr>
</w:style>
<w:style w:type="paragraph" w:styleId="Heading3">
  <w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
  <w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/><w:outlineLvl w:val="2"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/><w:color w:val="374151"/></w:rPr>
</w:style>
<w:style w:type="paragraph" w:styleId="Quote">
  <w:name w:val="Quote"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:ind w:left="284" w:right="284"/><w:spacing w:after="80"/></w:pPr>
  <w:rPr><w:color w:val="6B7280"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr>
</w:style>
</w:styles>"""

_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_SECT = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
         '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
         'w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>')


def _run(text: str, *, bold: bool = False, italic: bool = False) -> str:
    rpr = ""
    if bold or italic:
        rpr = "<w:rPr>" + ("<w:b/>" if bold else "") + ("<w:i/>" if italic else "") + "</w:rPr>"
    return f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _inline(text: str, *, bold: bool = False) -> str:
    """行内 **加粗**：报告里的强调只用了这一种记号，按两段交替切即可。"""
    parts = text.split("**")
    out = []
    for i, part in enumerate(parts):
        if part:
            out.append(_run(part, bold=bold or i % 2 == 1))
    return "".join(out)


def _para(runs: str, *, style: str = "", align: str = "", after: int | None = None,
          before: int | None = None, indent: int = 0, border: bool = False) -> str:
    ppr = []
    if style:
        ppr.append(f'<w:pStyle w:val="{style}"/>')
    if align:
        ppr.append(f'<w:jc w:val="{align}"/>')
    if border:
        ppr.append('<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="D1D5DB"/></w:pBdr>')
    if indent:
        ppr.append(f'<w:ind w:left="{indent}" w:hanging="{max(0, indent - 284)}"/>')
    if after is not None or before is not None:
        a = f' w:after="{after}"' if after is not None else ""
        b = f' w:before="{before}"' if before is not None else ""
        ppr.append(f"<w:spacing{b}{a}/>")
    p = f"<w:pPr>{''.join(ppr)}</w:pPr>" if ppr else ""
    return f"<w:p>{p}{runs}</w:p>"


def _cell(text: str, width: int, *, header: bool = False) -> str:
    shade = '<w:shd w:val="clear" w:color="auto" w:fill="F2F4F7"/>' if header else ""
    tcpr = f'<w:tcW w:w="{width}" w:type="dxa"/>{shade}<w:vAlign w:val="center"/>'
    runs = _inline(text, bold=header) or _run("")
    return f"<w:tc><w:tcPr>{tcpr}</w:tcPr>{_para(runs, after=0)}</w:tc>"


def _table(rows: list[list[str]]) -> str:
    cols = max(len(r) for r in rows)
    width = 9638 // max(cols, 1)
    borders = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    grid = "".join(f'<w:gridCol w:w="{width}"/>' for _ in range(cols))
    body = []
    for i, row in enumerate(rows):
        cells = (row + [""] * cols)[:cols]
        body.append("<w:tr>" + "".join(_cell(c, width, header=i == 0) for c in cells) + "</w:tr>")
    return (f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>'
            f"<w:tblBorders>{borders}</w:tblBorders></w:tblPr>"
            f"<w:tblGrid>{grid}</w:tblGrid>{''.join(body)}</w:tbl>")


class Docx:
    """按块累积正文，最后打包成 docx 字节。"""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def heading(self, text: str, level: int = 2) -> None:
        lv = max(1, min(3, level))
        self._parts.append(_para(_inline(text), style=f"Heading{lv}"))

    def para(self, text: str = "", *, style: str = "", italic: bool = False,
             align: str = "", indent: int = 0) -> None:
        runs = _run(text, italic=True) if italic else _inline(text)
        self._parts.append(_para(runs, style=style, align=align, indent=indent))

    def bullet(self, text: str, level: int = 0) -> None:
        mark = "• " if level == 0 else "– "
        self._parts.append(_para(_run(mark + text), indent=284 + level * 284, after=60))

    def numbered(self, mark: str, text: str) -> None:
        self._parts.append(_para(_inline(f"{mark} {text}"), indent=284, after=60))

    def quote(self, text: str) -> None:
        self._parts.append(_para(_inline(text), style="Quote"))

    def table(self, rows: list[list[str]]) -> None:
        if rows:
            self._parts.append(_table(rows))
            self._parts.append(_para("", after=40))

    def hr(self) -> None:
        self._parts.append(_para(_run(""), border=True, after=120))

    def to_bytes(self) -> bytes:
        doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               f"<w:document {_NS}><w:body>{''.join(self._parts)}{_SECT}</w:body></w:document>")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CT)
            z.writestr("_rels/.rels", _RELS)
            z.writestr("word/document.xml", doc)
            z.writestr("word/styles.xml", _STYLES)
            z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        return buf.getvalue()
