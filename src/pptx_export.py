"""Editable PowerPoint version of the talk: same slides as the Beamer deck, narration as speaker notes,
every figure and table the paper yields in an appendix, and the paper's reference list."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

# Same palette as the Beamer theme in slides.py, so the video and the deck look alike.
NAVY = RGBColor(0x1B, 0x2A, 0x41)
ACCENT = RGBColor(0xE0, 0x7A, 0x1F)
INK = RGBColor(0x23, 0x27, 0x2F)
MUTED = RGBColor(0x6B, 0x72, 0x80)
TINT = RGBColor(0xF1, 0xF4, 0xF8)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Calibri"

SLIDE_W, SLIDE_H = 13.333, 7.5
MARGIN = 0.6
WIDE_ASPECT = 2.3  # same threshold as slides.WIDE_IMAGE_ASPECT: wide tables go below the bullets
REFERENCES_PER_SLIDE = 6
APPENDIX_KINDS = {"table", "image", "chart"}


def build_pptx(
    plan: dict[str, Any],
    assigned: list[dict[str, Any] | None],
    assets: list[dict[str, Any]],
    markdown: str,
    out_path: Path,
) -> dict[str, int]:
    """Write out_path; `assigned` is the figure write_beamer chose for each content slide."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(SLIDE_W), Inches(SLIDE_H)
    blank = prs.slide_layouts[6]
    sections = plan.get("sections") or []

    title_slide(prs.slides.add_slide(blank), plan)
    if sections:
        roadmap_slide(prs.slides.add_slide(blank), sections, plan.get("one_sentence_summary") or "")
    focus = {section["title"]: section.get("focus", "") for section in sections}
    current = None
    for slide_plan, asset in zip(plan["slides"], assigned):
        section = slide_plan.get("section") or ""
        if section and section != current and section in focus:
            current = section
            divider_slide(prs.slides.add_slide(blank), f"Part {list(focus).index(section) + 1}", section, focus[section])
        content_slide(prs.slides.add_slide(blank), slide_plan, asset, len(prs.slides))

    shown = {asset["id"] for asset in assigned if asset}
    appendix = [a for a in assets if a.get("kind") in APPENDIX_KINDS and a.get("image") and Path(a["image"]).exists()]
    if appendix:
        divider_slide(prs.slides.add_slide(blank), "Appendix", "Figures and Tables from the Paper",
                      f"{len(appendix)} figures and tables extracted from the paper; {len(shown)} of them appear in the talk.")
        for asset in sorted(appendix, key=lambda a: (a.get("page") or 0, a["id"])):
            asset_slide(prs.slides.add_slide(blank), asset, asset["id"] in shown, len(prs.slides))

    references = paper_references(markdown)
    for start in range(0, len(references), REFERENCES_PER_SLIDE):
        page = start // REFERENCES_PER_SLIDE + 1
        pages = -(-len(references) // REFERENCES_PER_SLIDE)
        references_slide(prs.slides.add_slide(blank), references[start : start + REFERENCES_PER_SLIDE],
                         f"References ({page}/{pages})" if pages > 1 else "References", len(prs.slides))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return {"slides": len(prs.slides), "appendix_assets": len(appendix), "references": len(references)}


def paper_references(markdown: str) -> list[str]:
    """Entries under the paper's References/Bibliography heading, one per paragraph."""
    match = re.search(r"^#+\s*(?:references|bibliography)\s*$(.*?)(?=^#|\Z)", markdown, re.IGNORECASE | re.MULTILINE | re.DOTALL)
    if not match:
        return []
    entries = [" ".join(entry.split()) for entry in re.split(r"\n\s*\n", match.group(1)) if entry.strip()]
    numbered = [entry for entry in entries if re.match(r"\[\d+\]", entry)]
    # A numbered list ends where OCR runs on into the appendix or a table of contents: keep only numbered entries.
    return numbered if len(numbered) >= len(entries) / 2 else entries


# ---------- slide builders ----------

def title_slide(slide, plan: dict[str, Any]) -> None:
    background(slide, NAVY)
    text(slide, "title", plan["title"], MARGIN, 1.7, SLIDE_W - 2 * MARGIN, 2.0, 36, WHITE, bold=True, anchor=MSO_ANCHOR.BOTTOM)
    if plan.get("authors"):
        text(slide, "authors", plan["authors"], MARGIN, 3.9, SLIDE_W - 2 * MARGIN, 1.0, 14, RGBColor(0xC8, 0xD0, 0xDC))
    if plan.get("one_sentence_summary"):
        text(slide, "summary", plan["one_sentence_summary"], MARGIN, 5.1, SLIDE_W - 2 * MARGIN, 1.4, 16, ACCENT, italic=True)


def roadmap_slide(slide, sections: list[dict[str, Any]], summary: str) -> None:
    slide_title(slide, "Talk Roadmap")
    columns = 2 if len(sections) > 4 else 1
    per_column = -(-len(sections) // columns)
    column_w = (SLIDE_W - 2 * MARGIN - 0.5 * (columns - 1)) / columns
    row_h = min(1.0, 4.9 / per_column)
    for index, section in enumerate(sections):
        x = MARGIN + (index // per_column) * (column_w + 0.5)
        y = 1.6 + (index % per_column) * row_h
        badge = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y + 0.08), Inches(0.55), Inches(0.55))
        badge.name = f"badge {index + 1}"
        fill(badge, ACCENT)
        badge_text = badge.text_frame
        badge_text.text = str(index + 1)
        style_runs(badge_text.paragraphs[0], 16, WHITE, bold=True)
        badge_text.paragraphs[0].alignment = PP_ALIGN.CENTER
        text(slide, f"section {index + 1}", section["title"], x + 0.75, y, column_w - 0.75, row_h - 0.1, 18, INK,
             bold=True, anchor=MSO_ANCHOR.MIDDLE)
    if summary:
        text(slide, "summary", summary, MARGIN, 6.55, SLIDE_W - 2 * MARGIN, 0.6, 13, MUTED, italic=True)


def divider_slide(slide, kicker: str, title: str, focus: str) -> None:
    background(slide, NAVY)
    text(slide, "kicker", kicker.upper(), MARGIN, 2.2, SLIDE_W - 2 * MARGIN, 0.5, 16, ACCENT, bold=True)
    text(slide, "title", title, MARGIN, 2.75, SLIDE_W - 2 * MARGIN, 1.4, 36, WHITE, bold=True)
    if focus:
        text(slide, "focus", focus, MARGIN, 4.3, SLIDE_W - 2 * MARGIN, 1.5, 18, RGBColor(0xC8, 0xD0, 0xDC))


def content_slide(slide, slide_plan: dict[str, Any], asset: dict[str, Any] | None, number: int) -> None:
    slide_title(slide, slide_plan["title"])
    bullets = [str(b) for b in slide_plan.get("bullets") or []]
    body_top, body_bottom = 1.5, 6.75
    if asset and Path(asset["image"]).exists():
        wide = slide_plan.get("layout") == "stacked" or aspect(asset["image"]) >= WIDE_ASPECT
        if wide:
            bullet_list(slide, bullets[:2], MARGIN, body_top, SLIDE_W - 2 * MARGIN, 1.3, 18)
            figure(slide, asset, MARGIN, body_top + 1.45, SLIDE_W - 2 * MARGIN, body_bottom - body_top - 2.15)
        else:
            bullet_list(slide, bullets, MARGIN, body_top, 5.6, body_bottom - body_top, 18)
            figure(slide, asset, 6.6, body_top, SLIDE_W - MARGIN - 6.6, body_bottom - body_top - 0.7)
    else:
        card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(MARGIN), Inches(body_top),
                                      Inches(SLIDE_W - 2 * MARGIN), Inches(body_bottom - body_top))
        card.name = "content card"
        card.adjustments[0] = 0.04
        fill(card, TINT)
        bullet_list(slide, bullets, MARGIN + 0.5, body_top + 0.35, SLIDE_W - 2 * MARGIN - 1.0, body_bottom - body_top - 0.7, 22,
                    anchor=MSO_ANCHOR.MIDDLE)
    footer(slide, slide_plan.get("section") or "", number)
    if slide_plan.get("speaker"):
        slide.notes_slide.notes_text_frame.text = str(slide_plan["speaker"])


def asset_slide(slide, asset: dict[str, Any], shown: bool, number: int) -> None:
    caption = " ".join(str(asset.get("caption") or "").split())
    label = re.match(r"((?:fig(?:ure)?|table)\.?\s*\d+[a-z]?)\s*[:.]?\s*", caption, re.IGNORECASE)
    if not label:  # no real caption (MinerU fell back to cell text): name the asset by its kind only
        caption = ""
    heading = label.group(1).rstrip(".") if label else asset.get("kind", "figure").title()
    rest = caption[label.end():] if label else ""
    slide_title(slide, f"{heading}: {clip(rest, 55)}" if rest else heading)
    place_image(slide, asset["image"], MARGIN, 1.5, SLIDE_W - 2 * MARGIN, 4.3)
    if caption:
        text(slide, "caption", clip(caption, 480), MARGIN, 5.95, SLIDE_W - 2 * MARGIN, 0.85, 12, MUTED)
    source = f"Source: the paper, page {asset['page']}" if asset.get("page") else "Source: the paper"
    footer(slide, source + (" · shown in the talk" if shown else ""), number)


def references_slide(slide, entries: list[str], title: str, number: int) -> None:
    slide_title(slide, title)
    box = text(slide, "references", "", MARGIN, 1.45, SLIDE_W - 2 * MARGIN, 5.35, 14, INK)
    frame = box.text_frame
    for index, entry in enumerate(entries):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = clip(entry, 300)
        style_runs(paragraph, 14, INK)
        paragraph.space_after = Pt(8)
    footer(slide, "Reference list of the paper", number)


# ---------- shape helpers ----------

def slide_title(slide, title: str) -> None:
    text(slide, "title", title, MARGIN, 0.35, SLIDE_W - 2 * MARGIN, 1.0, 30 if len(title) <= 60 else 26, NAVY,
         bold=True, anchor=MSO_ANCHOR.MIDDLE)


def footer(slide, label: str, number: int) -> None:
    text(slide, "footer", clip(label, 110), MARGIN, 6.95, 10.5, 0.35, 11, MUTED)
    text(slide, "slide number", str(number), SLIDE_W - MARGIN - 1.0, 6.95, 1.0, 0.35, 11, MUTED, align=PP_ALIGN.RIGHT)


def text(slide, name: str, value: str, x: float, y: float, w: float, h: float, size: int, color: RGBColor,
         bold: bool = False, italic: bool = False, anchor=MSO_ANCHOR.TOP, align=PP_ALIGN.LEFT):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    box.name = name
    frame = box.text_frame
    frame.word_wrap = True
    frame.vertical_anchor = anchor
    frame.margin_left = frame.margin_right = Emu(0)
    frame.paragraphs[0].text = value
    frame.paragraphs[0].alignment = align
    style_runs(frame.paragraphs[0], size, color, bold, italic)
    return box


def bullet_list(slide, bullets: list[str], x: float, y: float, w: float, h: float, size: int, anchor=MSO_ANCHOR.TOP) -> None:
    box = text(slide, "bullets", "", x, y, w, h, size, INK, anchor=anchor)
    frame = box.text_frame
    for index, bullet in enumerate(bullets):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = bullet
        style_runs(paragraph, size, INK)
        paragraph.space_after = Pt(10)
        p_pr = paragraph._p.get_or_add_pPr()
        p_pr.set("marL", str(Inches(0.3)))
        p_pr.set("indent", str(-Inches(0.3)))
        color = p_pr.makeelement(qn("a:buClr"), {})
        color.append(color.makeelement(qn("a:srgbClr"), {"val": str(ACCENT)}))
        p_pr.append(color)
        p_pr.append(p_pr.makeelement(qn("a:buChar"), {"char": "▪"}))


def figure(slide, asset: dict[str, Any], x: float, y: float, w: float, h: float) -> None:
    left, top, width, height = place_image(slide, asset["image"], x, y, w, h)
    caption = " ".join(str(asset.get("caption") or "").split())
    if caption:
        text(slide, "caption", clip(caption, 200), x, top + height + 0.1, w, 0.6, 11, MUTED)


def place_image(slide, path: str, x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    """Largest copy of the image that fits the box, centred horizontally, top-aligned."""
    ratio = aspect(path)
    width = min(w, h * ratio)
    height = width / ratio
    left = x + (w - width) / 2
    picture = slide.shapes.add_picture(path, Inches(left), Inches(y), Inches(width), Inches(height))
    picture.name = Path(path).stem
    return left, y, width, height


def background(slide, color: RGBColor) -> None:
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = color


def fill(shape, color: RGBColor) -> None:
    shape.fill.solid()
    shape.fill.fore_color.rgb = color
    shape.line.fill.background()
    shape.shadow.inherit = False


def style_runs(paragraph, size: int, color: RGBColor, bold: bool = False, italic: bool = False) -> None:
    for run in paragraph.runs:
        run.font.name, run.font.size, run.font.bold, run.font.italic = FONT, Pt(size), bold, italic
        run.font.color.rgb = color


def aspect(path: str) -> float:
    try:
        with Image.open(path) as image:
            return image.width / max(1, image.height)
    except OSError:
        return 1.0


def clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1].rsplit(" ", 1)[0] + "…"


if __name__ == "__main__":
    # Re-export a finished job: python src/pptx_export.py result/web_jobs/<id>
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from ocr_assets import assign_visual_assets
    from pipeline_utils import DEFAULT_MODEL, DEFAULT_OLLAMA_URL
    from visual_audit import audit_assets

    job = Path(sys.argv[1])
    plan = json.loads((job / "plan.json").read_text(encoding="utf-8"))
    assets = json.loads((job / "ocr_assets.json").read_text(encoding="utf-8"))["assets"]
    # The job's cached verdicts answer every crop, so this keeps what the pipeline kept without model calls.
    assets = audit_assets(assets, DEFAULT_MODEL, DEFAULT_OLLAMA_URL, job / "visual_audit_assets.json")
    markdown = next(job.glob("mineru/*/*/*.md")).read_text(encoding="utf-8")
    print(build_pptx(plan, assign_visual_assets(plan["slides"], assets), assets, markdown, job / "slides.pptx"))
