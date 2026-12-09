from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import sys

from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline_utils import PipelineError, clean_dir, run, write_json


def run_mineru(pdf_path: Path, output_dir: Path, method: str = "ocr") -> tuple[Path, Path]:
    existing_md = sorted(output_dir.rglob("*.md")) if output_dir.exists() else []
    if existing_md:
        json_files = sorted(output_dir.rglob("*content_list*.json"))
        return existing_md[0], json_files[0] if json_files else existing_md[0]

    # Same PDF bytes + method = same OCR: reuse an earlier run instead of re-running MinerU.
    cache_dir = ROOT / "result" / ".mineru_cache" / f"{hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:20]}-{method}"
    if any(cache_dir.rglob("*.md")):
        clean_dir(output_dir)
        shutil.copytree(cache_dir, output_dir, dirs_exist_ok=True)
        return run_mineru(pdf_path, output_dir, method)
    md_path, json_path = run_mineru_fresh(pdf_path, output_dir, method)
    shutil.copytree(output_dir, cache_dir, dirs_exist_ok=True)
    return md_path, json_path


def run_mineru_fresh(pdf_path: Path, output_dir: Path, method: str) -> tuple[Path, Path]:
    clean_dir(output_dir)
    # Prefer the mineru next to this interpreter: a stale one earlier on PATH may point at a deleted checkout.
    local_exe = Path(sys.executable).with_name("mineru.exe" if sys.platform == "win32" else "mineru")
    try:
        run(
            [
                str(local_exe) if local_exe.exists() else "mineru",
                "-p",
                str(pdf_path),
                "-o",
                str(output_dir),
                "-m",
                method,
                "-b",
                "pipeline",
                "-l",
                "en",
            ],
            timeout=3600,
        )
    except PipelineError:
        md_files = sorted(output_dir.rglob("*.md"))
        json_files = sorted(output_dir.rglob("*content_list*.json"))
        if md_files:
            return md_files[0], json_files[0] if json_files else md_files[0]
        raise
    md_files = sorted(output_dir.rglob("*.md"))
    json_files = sorted(output_dir.rglob("*content_list*.json"))
    if not md_files:
        raise PipelineError(f"MinerU did not produce markdown under {output_dir}")
    return md_files[0], json_files[0] if json_files else md_files[0]


def plain_text(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(plain_text(item) for item in value)
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


UNICODE_LATEX_MAP = {
    "\u00a0": " ",
    "\u03b1": "alpha",
    "\u03b2": "beta",
    "\u03b3": "gamma",
    "\u03b4": "delta",
    "\u03bb": "lambda",
    "\u03bc": "mu",
    "\u03c3": "sigma",
    "\u03c4": "tau",
    "\u03c6": "phi",
    "\u03c8": "psi",
    "\u03c9": "omega",
    "\u0394": "Delta",
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "--",
    "\u2014": "---",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
}


def normalize_latex_text(value: Any) -> str:
    text = plain_text(value)
    for source, target in UNICODE_LATEX_MAP.items():
        text = text.replace(source, target)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def audit_asset_caption(caption: str, kind: str, page: int) -> str:
    caption = normalize_latex_text(caption)
    if not caption:
        return f"OCR {kind} from page {page}"

    cleaned = re.sub(r"[^A-Za-z0-9\s.,;:()/%+\-=]", "", caption)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return f"OCR {kind} from page {page}"

    original_len = max(len(caption), 1)
    retained_ratio = len(cleaned) / original_len
    punct_ratio = len(re.findall(r"[^A-Za-z0-9\s]", cleaned)) / max(len(cleaned), 1)
    words = cleaned.split()

    if retained_ratio < 0.68 or punct_ratio > 0.22:
        return f"OCR {kind} from page {page}"

    if len(words) > 26:
        cleaned = " ".join(words[:26]).rstrip(".,;:") + "."
    elif len(cleaned) > 170:
        cleaned = cleaned[:170].rsplit(" ", 1)[0].rstrip(".,;:") + "."

    if len(cleaned) < 8:
        return f"OCR {kind} from page {page}"
    return cleaned


def _asset_tokens(text: str) -> set[str]:
    stop = {
        "this", "that", "with", "from", "into", "paper", "slide", "video",
        "figure", "table", "image", "result", "method", "using", "used",
        "shown", "shows", "present", "presentation", "model", "models",
        "page", "ocr", "visual", "content", "data",
    }
    return {
        token
        for token in re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{3,}", (text or "").lower())
        if token not in stop and not token.isdigit()
    }


def _slide_allows_equation(slide_text: str) -> bool:
    low = (slide_text or "").lower()
    return any(token in low for token in [
        "equation", "formula", "objective", "loss", "score",
        "metric definition", "optimization", "probability", "gradient",
    ])


def _generic_or_bad_caption(caption: str) -> bool:
    low = (caption or "").lower()
    bad_caption_tokens = [
        "ocr image from page",
        "ocr equation",
        "caption card generated",
        "visual asset unavailable",
        "figure asset unavailable",
        "selected visual aligned",
        "ocr image.",
        "ocr table.",
        "ocr chart.",
        "ocr figure.",
        "ocr chart from page",
        "notation table",
        "list of notation",
        "list of notations",
    ]
    noise_tokens = [
        "logo", "watermark", "seal", "university", "page header", "page footer",
        "copyright", "license", "arxiv", "conference", "proceedings",
    ]
    return any(token in low for token in bad_caption_tokens + noise_tokens)


def _looks_like_noise_asset(asset: dict[str, Any]) -> bool:
    caption = str(asset.get("caption") or "")
    body = str(asset.get("body") or "")
    kind = str(asset.get("kind") or "").lower()
    if _generic_or_bad_caption(caption) or _generic_or_bad_caption(body):
        return True
    if kind in {"equation", "interline_equation", "formula"}:
        latex = body or caption
        if len(latex) < 4 or len(latex) > 360:
            return True
    return False


def is_usable_ocr_asset(asset: dict[str, Any], slide_text: str = "") -> bool:
    kind = str(asset.get("kind") or "").lower()
    image_path = str(asset.get("image") or "")
    caption = str(asset.get("caption") or "")
    body = str(asset.get("body") or "")

    if not image_path:
        return False
    # MinerU sometimes hangs a "Table N" caption on a stray picture (e.g. a page watermark);
    # real tables come through as kind "table", so an image with a table caption is not trusted.
    if kind == "image" and caption.strip().lower().startswith("table"):
        return False
    if _looks_like_noise_asset(asset):
        return False
    if kind in {"equation", "interline_equation", "formula"} and not _slide_allows_equation(slide_text):
        return False
    if len(_asset_tokens(caption + " " + body)) < 2 and kind not in {"table", "chart"}:
        return False
    return True


def _contains_terms(text: str, terms: list[str]) -> bool:
    low = (text or "").lower()
    for term in terms:
        term = term.lower()
        if " " in term:
            if term in low:
                return True
        elif re.search(rf"\b{re.escape(term)}\b", low):
            return True
    return False


def score_visual_asset(slide: dict[str, Any], asset: dict[str, Any]) -> float:
    slide_text = f"{slide.get('title', '')} {' '.join(slide.get('bullets', []))}".lower()
    caption = str(asset.get("caption") or "").lower()
    body = str(asset.get("body") or "").lower()
    asset_text = f"{caption} {body}"
    kind = str(asset.get("kind") or "").lower()

    if not is_usable_ocr_asset(asset, slide_text):
        return -100.0

    score = 0.0
    overlap = _asset_tokens(slide_text) & _asset_tokens(f"{caption} {body}")
    score += min(12.0, len(overlap) * 1.8)

    # Named identifiers such as CIFAR-10 vs CIFAR-100 or ResNet-18: a caption naming a
    # different one than the slide is the wrong table even when the wording overlaps.
    slide_ids = set(re.findall(r"\b[a-z]+-\d+\b", slide_text))
    caption_ids = set(re.findall(r"\b[a-z]+-\d+\b", caption))
    if slide_ids and caption_ids:
        score += 6 if slide_ids & caption_ids else -15
    # "... on the Tiny ImageNet dataset": prefer the table for the dataset the slide talks about.
    dataset = re.search(r"\bon (?:the )?([a-z0-9][a-z0-9 -]{1,30}?) dataset", caption)
    if dataset:
        score += 6 if re.search(rf"\b{re.escape(dataset.group(1).strip())}\b", slide_text) else -6

    result_terms = ["benchmark", "comparison", "result", "results", "effectiveness", "experiment", "setup", "ablation", "asr", "ba", "accuracy"]
    method_terms = ["method", "stage", "framework", "pipeline", "partition", "filter", "unlearning", "architecture", "system"]
    attack_terms = ["attack", "backdoor", "poison", "trigger"]

    is_result_context = _contains_terms(slide_text, result_terms)
    is_method_context = _contains_terms(slide_text, method_terms)
    is_attack_context = _contains_terms(slide_text, attack_terms)

    if is_result_context:
        if kind in {"table", "chart"}:
            score += 10
        elif kind == "image":
            score -= 12

    if is_method_context and not is_result_context:
        if kind == "image" and any(term in asset_text for term in ["framework", "stage", "pipeline", "method", "defense", "trustclip"]):
            score += 10
        elif kind == "chart":
            score -= 4
        elif kind == "table":
            score -= 4

    if is_attack_context:
        if kind == "image" and any(term in asset_text for term in ["poison", "trigger", "backdoor", "attack"]):
            score += 8
        elif kind in {"table", "chart"} and is_result_context:
            score += 2
        elif kind in {"table", "chart"}:
            score -= 16

    if _slide_allows_equation(slide_text):
        if kind in {"equation", "interline_equation", "formula"}:
            score += 8
    elif kind in {"equation", "interline_equation", "formula"}:
        score -= 20

    if re.search(r"\b(fig(?:ure)?|table)\s*\d+", caption):
        score += 2

    return score


def visual_asset_display_kind(asset: dict[str, Any]) -> str:
    kind = str(asset.get("kind") or "").lower()
    caption = str(asset.get("caption") or "")
    body = str(asset.get("body") or "")
    text = f"{caption} {body}".lower()
    if re.search(r"\btable\s*\d*\b", text) or caption.lower().startswith("table "):
        return "Table"
    if re.search(r"\bfig(?:ure)?\s*\d*\b", text) or caption.lower().startswith("figure "):
        return "Figure"
    if kind in {"equation", "interline_equation", "formula"}:
        return "Equation"
    if kind == "table":
        return "Table"
    if kind == "chart":
        return "Chart"
    if kind == "code":
        return "Code"
    return "Image"


def open_pdf_without_watermark(pdf_path: Path) -> Any:
    """Open the paper with any image repeated on at least half the pages (a watermark or logo) removed."""
    try:
        import fitz

        doc = fitz.open(pdf_path)
    except Exception:
        return None
    pages_with = Counter(xref for page in doc for xref in {img[0] for img in page.get_images(full=True)})
    repeated = {xref for xref, count in pages_with.items() if count >= max(3, doc.page_count // 2)}
    for page in doc:
        for xref in {img[0] for img in page.get_images(full=True)} & repeated:
            page.delete_image(xref)
    return doc


def trim_cut_lines(page: Any, rect: Any) -> Any:
    """Move the top/bottom edge past any text line it slices through (half a caption line above a table)."""
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            x0, y0, x1, y1 = line["bbox"]
            if x1 <= rect.x0 or x0 >= rect.x1:
                continue
            if y0 < rect.y0 < y1:
                rect.y0 = y1
            if y0 < rect.y1 < y1:
                rect.y1 = y0
    return rect


def recrop_from_pdf(doc: Any, page_index: int, bbox: list[float], out_path: Path, zoom: float = 4.0) -> str:
    """Crop a figure/table straight from the PDF (vector, ~288 dpi) using MinerU's 0-1000 bbox.

    Sharper than MinerU's raster crop and free of the removed watermark. Returns "" on failure.
    """
    try:
        import fitz

        page = doc[page_index]
        width, height = page.rect.width, page.rect.height
        x0, y0, x1, y1 = (float(value) for value in bbox)
        rect = fitz.Rect(x0 * width / 1000, y0 * height / 1000, x1 * width / 1000, y1 * height / 1000) + (-3, -3, 3, 3)
        rect &= page.rect
        rect = trim_cut_lines(page, rect)
        if rect.is_empty or rect.width < 20 or rect.height < 20:
            return ""
        page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=rect, alpha=False).save(str(out_path))
        return str(out_path)
    except Exception:
        return ""


def build_ocr_assets(
    content_json: Path, latex_dir: Path, manifest_path: Path, pdf_path: Path | None = None
) -> list[dict[str, Any]]:
    '''
    ORIGINAL COMMENTED OUT:

    def build_ocr_assets(content_json, latex_dir, manifest_path):
        supported = {"image", "table", "chart", "code", "equation", "interline_equation"}
        for item in data:
            kind = str(item.get("type", "")).strip()
            raw_caption = item.get("image_caption") or item.get("table_caption") or item.get("text") ...
            caption = audit_asset_caption(raw_caption, kind, page)
            if image_path exists: copy it
            assets.append({"id": ..., "kind": kind, "caption": caption, "image": copied_path, "body": ...})

    Problem:
    - equations, logos, OCR fragments, and generic images all enter the same global pool.
    - no quality/relevance metadata is recorded.
    - later visual selection may pick the first matching kind, even if wrong.
    '''
    if not content_json.exists() or content_json.suffix.lower() != ".json":
        write_json(manifest_path, {"assets": [], "counts": {}, "warnings": ["missing_content_json"]})
        return []

    data = json.loads(content_json.read_text(encoding="utf-8"))
    source_root = content_json.parent
    asset_dir = latex_dir / "ocr_assets"
    asset_dir.mkdir(parents=True, exist_ok=True)

    assets: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    warnings: list[str] = []
    supported = {"image", "table", "chart", "code", "equation", "interline_equation"}
    pdf_doc = open_pdf_without_watermark(pdf_path) if pdf_path else None

    for item in data:
        kind = str(item.get("type", "")).strip()
        if kind not in supported:
            continue

        counts[kind] = counts.get(kind, 0) + 1
        page = int(item.get("page_idx", 0)) + 1
        asset_id = f"{kind}_{counts[kind]:02d}"
        raw_caption = (
            item.get("image_caption")
            or item.get("table_caption")
            or item.get("chart_caption")
            or item.get("code_caption")
            or item.get("text")
            or item.get("table_body")
            or item.get("code_body")
            or item.get("content")
        )
        caption = audit_asset_caption(raw_caption, kind, page)
        body = normalize_latex_text(item.get("table_body") or item.get("code_body") or item.get("content"))[:1000]

        image_path = item.get("img_path")
        copied_path = ""
        if pdf_doc is not None and kind in {"image", "table", "chart"} and item.get("bbox"):
            copied_path = recrop_from_pdf(pdf_doc, page - 1, item["bbox"], asset_dir / f"{asset_id}.png")
        if image_path and not copied_path:
            source_path = (source_root / str(image_path)).resolve()
            if source_path.exists():
                suffix = source_path.suffix.lower() or ".jpg"
                copied_path = str(asset_dir / f"{asset_id}{suffix}")
                shutil.copyfile(source_path, copied_path)

        candidate = {
            "id": asset_id,
            "kind": kind,
            "page": page,
            "caption": caption[:500],
            "image": copied_path,
            "body": body,
            "quality_warnings": [],
        }

        if not copied_path:
            candidate["quality_warnings"].append("missing_image_path")
        if _looks_like_noise_asset(candidate):
            candidate["quality_warnings"].append("noise_or_generic_caption")
        if kind in {"equation", "interline_equation"}:
            candidate["quality_warnings"].append("formula_requires_slide_match")

        # Keep tables/charts/images with real paths. Keep equations only for later explicit formula-matched slides.
        if copied_path and not _generic_or_bad_caption(caption):
            assets.append(candidate)
        else:
            warnings.append(f"dropped_asset:{asset_id}:{','.join(candidate['quality_warnings'])}")

    manifest = {
        "source": str(content_json),
        "asset_dir": str(asset_dir),
        "counts": counts,
        "assets": assets,
        "warnings": warnings,
    }
    write_json(manifest_path, manifest)
    return assets


def select_visual_asset(slide: dict[str, Any], assets: list[dict[str, Any]], used_ids: set[str]) -> dict[str, Any] | None:
    '''
    ORIGINAL COMMENTED OUT:

    def select_visual_asset(slide, assets, used_ids):
        if any(term in text for term in ["benchmark", "dataset", "comparison"]):
            preferred = ["table", "chart", "image"]
        elif any(term in text for term in ["metric", "evaluation", "experiment", "result"]):
            preferred = ["table", "chart", "equation", "image"]
        elif any(term in text for term in ["method", "model", "pipeline", ...]):
            preferred = ["equation", "image", "code", "chart", "table"]
        ...
        return first unused asset matching kind

    Problem:
    - only matches asset kind, not semantic relevance.
    - puts equation before image for method/model slides.
    - can select OCR fragments and logos.
    '''
    slide_text = f"{slide.get('title', '')} {' '.join(slide.get('bullets', []))}".lower()
    min_score = 6.0
    if _contains_terms(slide_text, ["introduction", "background", "motivation", "rise of", "overview"]):
        min_score = 12.0
    if _contains_terms(slide_text, ["stage", "partition", "filter", "unlearning"]):
        min_score = 12.0

    ranked: list[tuple[float, dict[str, Any]]] = []
    for asset in assets:
        asset_id = asset.get("id")
        if not asset_id:
            continue
        if asset_id in used_ids:  # one figure per deck: repeats read as filler
            continue
        score = score_visual_asset(slide, asset)
        if score >= min_score:
            ranked.append((score, asset))

    if not ranked:
        return None

    ranked.sort(key=lambda item: item[0], reverse=True)
    chosen = ranked[0][1]
    used_ids.add(chosen["id"])
    return chosen


def assign_visual_assets(
    slides: list[dict[str, Any]],
    assets: list[dict[str, Any]],
    banned: dict[int, set[str]] | None = None,
) -> list[dict[str, Any] | None]:
    '''
    ORIGINAL COMMENTED OUT:

    selected = [select_visual_asset(slide, assets, used_assets) for slide in slides]
    if any(asset and asset.get("kind") == "equation" for asset in selected):
        return selected
    equation = next((asset for asset in assets if asset.get("kind") == "equation" and asset.get("image")), None)
    if not equation:
        return selected
    replacement_index = 0
    ...
    selected[replacement_index] = equation
    return selected

    Problem:
    - this forced at least one equation into the deck.
    - it caused irrelevant OCR equations such as "sim_before" to appear in introduction slides.
    '''
    banned = banned or {}
    # Model choices (visual_audit.choose_figures) are reserved first so the scorer never reuses them.
    used_assets: set[str] = {
        str(slide["figure"]) for index, slide in enumerate(slides)
        if slide.get("figure") and slide["figure"] not in banned.get(index, set())
    }
    selected: list[dict[str, Any] | None] = []
    for index, slide in enumerate(slides):
        if index == 0:
            selected.append(None)
            continue
        if slide.get("no_figure"):
            selected.append(None)
            continue
        blocked = banned.get(index, set())
        if "figure" in slide and not blocked:  # model choice: trust it, including None
            selected.append(next((a for a in assets if a.get("id") == slide["figure"]), None))
            continue
        candidates = [asset for asset in assets if asset.get("id") not in blocked]
        selected.append(select_visual_asset(slide, candidates, used_assets))
    return selected
