from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import fitz
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline_utils import PipelineError, clean_dir, run
from ocr_assets import assign_visual_assets, normalize_latex_text


GREEK = "alpha|beta|gamma|delta|epsilon|theta|lambda|mu|sigma|tau|phi|psi|omega|Delta|Sigma|Omega"
SAFE_MATH = re.compile(r"\$(?=\S)((?:[A-Za-z0-9_^{}, .+\-=()|:]|\\(?:" + GREEK + r")\b)+)(?<=\S)\$")

BARE_SUBSCRIPT = re.compile(r"(?<![\w$\{])([A-Za-z])_([A-Za-z0-9]+(?::[A-Za-z0-9]+)?)(?![\w$}])")


def tex_escape(text: str) -> str:
    """Escape for LaTeX, keeping simple inline math like $s_{i,l,k}$ that is known to compile."""
    # A lone letter with a subscript (M_T, P_1:T) is notation the model left bare: typeset it as math.
    # Identifiers such as PASS_TO_PASS or top_k start with a longer word and stay text.
    text = BARE_SUBSCRIPT.sub(r"$\1_{\2}$", text)
    parts = SAFE_MATH.split(text)
    if len(parts) > 1:
        return "".join(
            f"${part}$" if index % 2 and part.count("{") == part.count("}")
            else (" " if part[:1].isspace() else "") + _escape_plain(part) + (" " if part[-1:].isspace() else "")
            for index, part in enumerate(parts)
        )
    return _escape_plain(text)


def _escape_plain(text: str) -> str:
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", normalize_latex_text(text))  # pdflatex halts on control chars
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(ch, ch) for ch in text)


def latex_image_path(path_text: str) -> str:
    return Path(path_text).resolve().as_posix()


# Metropolis with an academic navy/orange palette: flat title bar, thin progress bar, Fira Sans.
# The footline stays 6pt text at the bottom: slides.overflowing_pages relies on that.
ACADEMIC_THEME = [
    r"\documentclass[aspectratio=169,10pt]{beamer}",
    r"\usetheme[progressbar=frametitle,numbering=fraction,block=fill,sectionpage=none]{metropolis}",
    r"\usepackage[T1]{fontenc}",
    r"\usepackage[utf8]{inputenc}",
    r"\usepackage[sfdefault,lining]{FiraSans}",
    r"\usepackage{booktabs}",
    r"\usepackage{graphicx}",
    r"\definecolor{Navy}{HTML}{1B2A41}",
    r"\definecolor{Accent}{HTML}{E07A1F}",
    r"\definecolor{Ink}{HTML}{23272F}",
    r"\definecolor{Muted}{HTML}{6B7280}",
    r"\setbeamercolor{frametitle}{bg=Navy,fg=white}",
    r"\setbeamercolor{normal text}{fg=Ink,bg=white}",
    r"\setbeamercolor{alerted text}{fg=Accent}",
    r"\setbeamercolor{progress bar}{fg=Accent,bg=Navy!70}",
    r"\setbeamercolor{title separator}{fg=Accent}",
    r"\setbeamercolor{itemize item}{fg=Accent}",
    r"\setbeamercolor{itemize subitem}{fg=Accent}",
    r"\setbeamercolor{framesubtitle}{fg=Muted}",
    r"\setbeamercolor{page number in head/foot}{fg=Muted}",
    r"\setbeamerfont{frametitle}{size=\large,series=\bfseries}",
    r"\setbeamerfont{framesubtitle}{size=\footnotesize,shape=\scshape}",
    r"\setbeamerfont{page number in head/foot}{size=\tiny}",
    r"\setbeamerfont{itemize/enumerate body}{size=\small}",
    r"\setbeamertemplate{itemize item}{\small\raise0.15ex\hbox{$\blacktriangleright$}}",
    r"\usepackage{amssymb}",
    # Footer: talk section on the left (set before each frame with \talksection), page fraction on the right.
    # The footline is SUBTITLE_BAND of the page tall, so frame content never sits under the burned-in subtitles.
    r"\newcommand{\talksectionname}{}",
    r"\newcommand{\talksection}[1]{\renewcommand{\talksectionname}{#1}}",
    r"\setbeamertemplate{footline}{\vbox to 0.15\paperheight{\vfill\hbox to\paperwidth{"
    r"\usebeamerfont{page number in head/foot}\usebeamercolor[fg]{page number in head/foot}"
    r"\hspace*{1.2em}\talksectionname\hfill\insertframenumber/\inserttotalframenumber\hspace*{1.2em}}\vspace*{1.6ex}}}",
]
SUBTITLE_BAND = 0.15  # bottom share of the slide kept free for subtitles; matches the footline height above


def write_beamer(
    plan: dict[str, Any],
    tex_path: Path,
    ocr_assets: list[dict[str, Any]] | None = None,
    banned: dict[int, set[str]] | None = None,
) -> list[dict[str, Any] | None]:
    """Write slides.tex; returns the asset chosen for each content slide.

    `banned` maps a content-slide index to asset ids the visual audit rejected for it.
    Slides may carry "compact" (smaller text) and "layout": "stacked" (figure below bullets).
    """
    slides = plan["slides"]
    ocr_assets = ocr_assets or []
    assigned_assets = assign_visual_assets(slides, ocr_assets, banned)
    lines = [
        *ACADEMIC_THEME,
        f"\\title{{{tex_escape(plan['title'])}}}",
        f"\\author{{{tex_escape(plan.get('authors') or 'Generated from paper OCR')}}}",
        r"\date{}",
        r"\begin{document}",
        r"\begin{frame}",
        r"\titlepage",
        r"\end{frame}",
    ]
    section_titles = [section["title"] for section in plan.get("sections") or []]
    roadmap_items = [f"\\item {tex_escape(title)}" for title in section_titles] or [
        r"\item Motivation and problem setting",
        r"\item Method and system design",
        r"\item Experiments, findings, and limitations",
    ]
    if plan.get("one_sentence_summary"):
        lines.extend(
            [
                r"\begin{frame}{Talk Roadmap}",
                r"\small",
                f"\\textbf{{Summary.}} {tex_escape(plan['one_sentence_summary'])}",
                r"\vspace{0.6em}",
                r"\begin{itemize}",
                *roadmap_items,
                r"\end{itemize}",
                r"\end{frame}",
            ]
        )
    for slide, asset in zip(slides, assigned_assets):
        size = r"\footnotesize" if slide.get("compact") else r"\small"
        section = slide.get("section") or ""
        if section.strip().lower() == slide["title"].strip().lower():
            section = ""
        lines.append(f"\\talksection{{{tex_escape(section)}}}")
        lines.extend([f"\\begin{{frame}}{{{tex_escape(slide['title'])}}}", size])
        bullets = [f"\\item {tex_escape(bullet)}" for bullet in slide["bullets"]]
        if not asset:
            lines.extend([r"\begin{itemize}", *bullets, r"\end{itemize}", r"\end{frame}"])
            continue
        # Only the paper's own caption ("Table 1: ..."), with its number in bold; no pipeline labels.
        caption = asset.get("caption") or ""
        label = re.match(r"((?:fig(?:ure)?|table)\.?\s*\d+[a-z]?)\s*[:.]?\s*", caption.strip(), re.IGNORECASE)
        if asset.get("kind") == "equation" or not label:
            asset_note = ""  # no real caption (MinerU fell back to cell text): printing it is noise
        else:
            rest = short_caption(caption.strip()[label.end():])
            asset_note = f"{{\\scriptsize\\textbf{{{tex_escape(label.group(1))}.}} {tex_escape(rest)}}}"
        image = latex_image_path(asset["image"])
        if slide.get("layout") == "stacked" or image_aspect(asset["image"]) >= WIDE_IMAGE_ASPECT:
            # Wide tables are unreadable at half width: bullets on top, figure across the slide.
            lines.extend(
                [
                    r"\footnotesize",
                    r"\begin{itemize}",
                    *bullets[:2],
                    r"\end{itemize}",
                    r"\vspace{0.3em}",
                    r"\centering",
                    f"\\includegraphics[width=0.92\\linewidth,height=0.50\\textheight,keepaspectratio]{{{image}}}\\par",
                    r"\vspace{0.2em}",
                    asset_note,
                    r"\end{frame}",
                ]
            )
            continue
        # Near-square images are limited by height, not width: give them the taller box and a wider column.
        tall = image_aspect(asset["image"]) < TALL_IMAGE_ASPECT
        lines.extend(
            [
                r"\begin{columns}[T,totalwidth=\textwidth]",
                r"\begin{column}{0.40\textwidth}" if tall else r"\begin{column}{0.47\textwidth}",
                r"\begin{itemize}",
                *bullets,
                r"\end{itemize}",
                r"\end{column}",
                r"\begin{column}{0.58\textwidth}" if tall else r"\begin{column}{0.50\textwidth}",
                r"\centering",
                f"\\includegraphics[width=\\linewidth,height={0.62 if tall else 0.53}\\textheight,keepaspectratio]{{{image}}}\\par",
                r"\vspace{0.2em}",
                asset_note,
                r"\end{column}",
                r"\end{columns}",
                r"\end{frame}",
            ]
        )
    lines.append(r"\end{document}")
    tex_path.parent.mkdir(parents=True, exist_ok=True)
    tex_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return assigned_assets


WIDE_IMAGE_ASPECT = 2.3
TALL_IMAGE_ASPECT = 1.6


def image_aspect(path_text: str) -> float:
    try:
        with Image.open(path_text) as image:
            return image.width / max(1, image.height)
    except OSError:
        return 1.0


def short_caption(caption: str, limit: int = 150) -> str:
    caption = " ".join(caption.split())
    if len(caption) <= limit:
        return caption
    return caption[:limit].rsplit(" ", 1)[0].rstrip(",;:.") + "..."


def compile_beamer(tex_path: Path) -> Path:
    for _ in range(2):
        run(
            [
                "pdflatex",
                "-interaction=nonstopmode",
                "-halt-on-error",
                tex_path.name,
            ],
            cwd=tex_path.parent,
            timeout=180,
        )
    pdf_path = tex_path.with_suffix(".pdf")
    if not pdf_path.exists():
        raise PipelineError(f"Beamer PDF missing after compile: {pdf_path}")
    return pdf_path


VIDEO_SIZE = (1280, 720)  # media.build_page_clips and the cursor overlay both work in this pixel space


def render_slide_images(pdf_path: Path, slide_img_dir: Path) -> int:
    """Render each page at exactly the video size: no upscaling blur, cursor coordinates match the video."""
    clean_dir(slide_img_dir)
    with fitz.open(pdf_path) as doc:
        for index, page in enumerate(doc, start=1):
            zoom = fitz.Matrix(VIDEO_SIZE[0] / page.rect.width, VIDEO_SIZE[1] / page.rect.height)
            pix = page.get_pixmap(matrix=zoom, alpha=False)
            pix.save(str(slide_img_dir / f"{index}.png"))
        return doc.page_count


FOOTLINE_FONT_MAX = 6.5  # Madrid footline text is 6pt; body text is 7pt and up


def overflowing_pages(pdf_path: Path) -> set[int]:
    """1-based pages whose body text runs into the subtitle band or off the page (Beamer never warns about this)."""
    pages = set()
    with fitz.open(pdf_path) as doc:
        for number, page in enumerate(doc, start=1):
            spans = [
                span for block in page.get_text("dict")["blocks"] if block["type"] == 0
                for line in block["lines"] for span in line["spans"] if span["text"].strip()
            ]
            footline_top = page.rect.height * (1 - SUBTITLE_BAND)
            body_bottom = max((span["bbox"][3] for span in spans if span["size"] >= FOOTLINE_FONT_MAX), default=0.0)
            if body_bottom > footline_top - 1.0:
                pages.add(number)
    return pages


def write_script(plan: dict[str, Any], script_path: Path) -> None:
    pages = []
    pages.append(
        "\n".join(
            [
                f"Today I present {plan['title']}. | title area",
                "I will summarize the paper's motivation, method, evidence, and limitations. | center of slide",
            ]
        )
    )
    if plan.get("one_sentence_summary"):
        roadmap = plan["one_sentence_summary"].strip()
        titles = [section["title"] for section in plan.get("sections") or []]
        if len(titles) >= 2:
            roadmap += f" The talk has {len(titles)} parts: {', '.join(titles[:-1])}, and {titles[-1]}."
        pages.append(f"{roadmap} | main bullet list")
    for slide in plan["slides"]:
        speaker = re.sub(r"\s+", " ", slide["speaker"]).strip()
        if not speaker.endswith((".", "!", "?")):
            speaker += "."
        pages.append(f"{speaker} | {slide['cursor_hint']}")
    script_path.write_text("\n###\n".join(pages) + "\n", encoding="utf-8")
