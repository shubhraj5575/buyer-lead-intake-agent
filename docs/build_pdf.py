"""Render docs/WRITEUP.md to a clean, paginated PDF with reportlab.

    python3 docs/build_pdf.py            # -> docs/WRITEUP.pdf

Kept intentionally small: it handles exactly the Markdown subset the writeup uses
(headings, paragraphs, bullet/numbered lists, one table, fenced code, rules, inline
**bold** and `code`). reportlab is the only third-party dependency and is used for
nothing else in the project.
"""

import os
import re
import sys

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                TableStyle, ListFlowable, ListItem, HRFlowable,
                                Preformatted)

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "WRITEUP.md")
OUT = os.path.join(HERE, "WRITEUP.pdf")

_BOX = str.maketrans({"─": "-", "│": "|", "├": "+", "└": "+", "▶": ">", "·": "-"})


def _inline(text: str) -> str:
    """Markdown inline -> reportlab mini-markup (escape first, then tag)."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"`(.+?)`", r'<font face="Courier" size="8.5">\1</font>', text)
    # markdown link [text](url) -> text (url)
    text = re.sub(r"\[(.+?)\]\((.+?)\)", r"\1 (\2)", text)
    return text


def build():
    with open(SRC, encoding="utf-8") as fh:
        lines = fh.read().split("\n")

    ss = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=ss["BodyText"], fontSize=9.3, leading=13,
                          spaceAfter=5, alignment=TA_LEFT)
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontSize=17, spaceAfter=4, leading=20)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=12.5, spaceBefore=10,
                        spaceAfter=4, textColor=colors.HexColor("#1a3c5e"))
    h3 = ParagraphStyle("h3", parent=ss["Heading3"], fontSize=10.5, spaceBefore=6,
                        spaceAfter=3, textColor=colors.HexColor("#33475b"))
    sub = ParagraphStyle("sub", parent=body, fontSize=9, textColor=colors.grey,
                         spaceAfter=8)
    cell = ParagraphStyle("cell", parent=body, fontSize=7.8, leading=10, spaceAfter=0)
    cellb = ParagraphStyle("cellb", parent=cell, fontName="Helvetica-Bold")
    code = ParagraphStyle("code", parent=ss["Code"], fontSize=7.6, leading=9.5,
                          backColor=colors.HexColor("#f4f6f8"), borderPadding=5,
                          leftIndent=2)

    flow = []
    para_buf: list[str] = []

    def flush():
        if para_buf:
            flow.append(Paragraph(_inline(" ".join(para_buf)), body))
            para_buf.clear()

    i = 0
    first_h1 = True
    while i < len(lines):
        line = lines[i]

        # fenced code block
        if line.strip().startswith("```"):
            flush()
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i].translate(_BOX))
                i += 1
            i += 1
            flow.append(Preformatted("\n".join(buf), code))
            flow.append(Spacer(1, 5))
            continue

        # table block
        if line.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[-:\s|]+\|\s*$", lines[i + 1]):
            flush()
            header = [c.strip() for c in line.strip().strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            data = [[Paragraph(_inline(c), cellb) for c in header]]
            for r in rows:
                data.append([Paragraph(_inline(c), cell) for c in r])
            ncol = len(header)
            widths = ([0.7, 0.82, 1.9, 2.93] if ncol == 4 else [6.35 / ncol] * ncol)
            t = Table(data, colWidths=[w * inch for w in widths], repeatRows=1)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1a3c5e")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9d3dd")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f8")]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ]))
            flow.append(t)
            flow.append(Spacer(1, 6))
            continue

        stripped = line.strip()
        if stripped == "---":
            flush()
            flow.append(Spacer(1, 3))
            flow.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#c9d3dd")))
            flow.append(Spacer(1, 3))
        elif stripped.startswith("# "):
            flush()
            flow.append(Paragraph(_inline(stripped[2:]), h1 if first_h1 else h2))
            first_h1 = False
        elif stripped.startswith("## "):
            flush()
            flow.append(Paragraph(_inline(stripped[3:]), h2))
        elif stripped.startswith("### "):
            flush()
            flow.append(Paragraph(_inline(stripped[4:]), h3))
        elif stripped.startswith("**Shubhraj"):
            flush()
            flow.append(Paragraph(_inline(stripped), sub))
        elif re.match(r"^[-*] ", stripped) or re.match(r"^\d+\. ", stripped):
            flush()
            items = []
            numbered = bool(re.match(r"^\d+\. ", stripped))
            while i < len(lines) and (re.match(r"^[-*] ", lines[i].strip()) or re.match(r"^\d+\. ", lines[i].strip())):
                txt = re.sub(r"^([-*]|\d+\.)\s+", "", lines[i].strip())
                items.append(ListItem(Paragraph(_inline(txt), body), leftIndent=14))
                i += 1
            if numbered:
                flow.append(ListFlowable(items, bulletType="1", start=1, leftIndent=12,
                                         bulletFontSize=9, bulletDedent=12))
            else:
                flow.append(ListFlowable(items, bulletType="bullet", leftIndent=12,
                                         bulletFontSize=7, bulletDedent=10))
            continue
        elif stripped == "":
            flush()
        else:
            para_buf.append(stripped)
        i += 1

    flush()

    doc = SimpleDocTemplate(OUT, pagesize=letter, topMargin=0.6 * inch,
                            bottomMargin=0.6 * inch, leftMargin=0.7 * inch,
                            rightMargin=0.7 * inch, title="Buyer Lead Intake Agent — Writeup",
                            author="Shubhraj Bhartiya")
    doc.build(flow)
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    try:
        build()
    except Exception as e:  # pragma: no cover
        print(f"PDF build failed: {e}", file=sys.stderr)
        sys.exit(1)
