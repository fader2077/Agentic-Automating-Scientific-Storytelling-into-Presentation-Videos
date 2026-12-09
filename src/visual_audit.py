"""VisualAuditorAgent: a local vision model reviews OCR crops and rendered slides.

Two passes, both through Ollama with a vision-capable model (default qwen3.6:27b):
1. audit_assets: look at every OCR crop once and drop watermarks, logos, blank or
   mislabeled crops (MinerU sometimes hangs a "Table N" caption on the wrong picture).
2. audit_slides: look at each rendered slide that carries a figure and report whether
   the figure supports the slide, whether text overflows, and whether the figure is
   too small to read. The caller turns findings into repairs and re-renders.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PIL import Image

from pipeline_utils import PipelineError, emit_event, extract_json, ollama_generate

USABLE_CONTENT = {"table", "chart", "diagram", "photo"}


def ask_vision(prompt: str, image_path: str | Path, model: str, base_url: str) -> dict[str, Any]:
    image = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
    raw = ollama_generate("/no_think\n" + prompt, model=model, base_url=base_url, temperature=0.0, top_p=0.9, images=[image])
    return extract_json(raw)


def audit_assets(assets: list[dict[str, Any]], model: str, base_url: str, cache_path: Path) -> list[dict[str, Any]]:
    """Return the assets the vision model accepts; verdicts are cached per image path."""
    cache: dict[str, Any] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    kept = []
    for asset in assets:
        image = str(asset.get("image") or "")
        if not image or asset.get("kind") in {"equation", "interline_equation", "formula"}:
            kept.append(asset)  # equations are rendered LaTeX crops; text rules already gate them
            continue
        if image not in cache:
            prompt = f"""
This image was cropped by OCR from a page of a research paper.
OCR caption: "{(asset.get('caption') or '')[:300]}"
Return ONLY JSON:
{{"content": "table | chart | diagram | photo | watermark | logo | text | blank | other",
  "readable": true or false,
  "matches_caption": true or false,
  "describes": "one sentence: what the image actually shows, with dataset and metric names you can read"}}
"matches_caption" is false when the caption describes something the image does not show.
""".strip()
            try:
                cache[image] = ask_vision(prompt, image, model, base_url)
            except (PipelineError, OSError) as exc:
                cache[image] = {"error": str(exc)[:300]}
            cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
        verdict = cache[image]
        if "error" in verdict:
            kept.append(asset)  # vision call failed: keep the text-based decision
            continue
        content = str(verdict.get("content", "")).strip().lower()
        # Only the content type decides: a table that does not print its dataset name still
        # "mismatches" its caption, so matches_caption is too strict to act on here.
        if content in USABLE_CONTENT:
            describes = str(verdict.get("describes") or "")
            kept.append({**asset, "body": f"{asset.get('body') or ''} {describes}".strip(), "vision": verdict})
        else:
            emit_event("info", "visual_audit", f"Dropped OCR asset {asset.get('id')}: {content or 'unknown'}", verdict)
    return kept


def choose_figures(
    slides: list[dict[str, Any]],
    assets: list[dict[str, Any]],
    model: str,
    base_url: str,
) -> dict[int, str | None] | None:
    """Ask the text model to pick at most one figure per slide (each figure used once).

    Returns {slide index: asset id or None}, or None if the model output is unusable,
    in which case the caller keeps the keyword scorer.
    """
    usable = [a for a in assets if a.get("id") and a.get("kind") not in {"equation", "interline_equation", "formula"}]
    if not usable:
        return None
    slide_lines = "\n".join(
        f"S{index}: {slide['title']} | " + " / ".join(slide["bullets"]) for index, slide in enumerate(slides)
    )
    asset_lines = "\n".join(
        f"{asset['id']}: {(asset.get('caption') or '')[:160]} | seen: {(asset.get('vision') or {}).get('describes', '')[:160]}"
        for asset in usable
    )
    prompt = f"""
/no_think
Assign figures and tables from a paper to the slides of a talk about that paper.
Return ONLY JSON: {{"assignments": {{"S0": "asset id or null", "S1": "asset id or null", ...}}}} with every slide key.
Rules:
- A figure goes on a slide only if it is direct evidence for that slide's bullets: the same experiment,
  metric and dataset (e.g. the false-positive-rate table on the false-positive slide, the inference-time
  table on the efficiency slide, the method diagram on the method overview slide).
- Each asset id may be used at most once. Use null when nothing fits; do not decorate slides.
- Ablation tables go only on ablation slides; main comparison tables go on main-results slides.

Slides (id: title | bullets):
{slide_lines}

Assets (id: caption | what a vision model saw in the image):
{asset_lines}
""".strip()
    try:
        raw = ollama_generate(prompt, model=model, base_url=base_url, temperature=0.0, top_p=0.9, num_ctx=16384)
        mapping = extract_json(raw).get("assignments") or {}
    except PipelineError:
        return None
    valid = {asset["id"] for asset in usable}
    chosen: dict[int, str | None] = {}
    used: set[str] = set()
    for index in range(len(slides)):
        value = mapping.get(f"S{index}")
        asset_id = str(value) if value not in (None, "", "null") else None
        if asset_id not in valid or asset_id in used:
            asset_id = None
        if asset_id:
            used.add(asset_id)
        chosen[index] = asset_id
    return chosen


def audit_slide(slide: dict[str, Any], asset: dict[str, Any], slide_png: Path, model: str, base_url: str) -> dict[str, Any]:
    bullets = "\n".join(f"- {bullet}" for bullet in slide["bullets"])
    prompt = f"""
You are a strict reviewer checking one presentation slide before it goes into a 720p video.
Slide title: {slide['title']}
Slide bullets:
{bullets}
Figure caption from the paper: "{(asset.get('caption') or '')[:300]}"
Return ONLY JSON, filling the fields in this order:
{{"figure_shows": "which experiment, variable, metric and dataset the figure itself reports",
  "bullets_claim": "which experiment, metric and dataset the bullets talk about",
  "figure_supports_slide": true or false,
  "text_overflow": true or false,
  "figure_too_small_to_read": true or false}}
- figure_supports_slide is true if the figure is direct evidence for at least one bullet: the same
  kind of experiment and metric, on a dataset the bullets mention (or the bullets name no dataset).
  It is false for a different experiment (for example an ablation on data size when the bullets
  compare detection methods), a dataset the bullets do not mention, or a decorative/unrelated image.
- text_overflow: text runs off the slide, overlaps the figure, or is cut off.
- figure_too_small_to_read: at this resolution you cannot read the numbers or labels in the figure.
""".strip()
    with Image.open(slide_png) as image:  # judge at the resolution viewers get
        video_frame = slide_png.with_name(f"audit_{slide_png.name}")
        image.convert("RGB").resize((1280, 720)).save(video_frame)
    try:
        return ask_vision(prompt, video_frame, model, base_url)
    finally:
        video_frame.unlink(missing_ok=True)


def shrink_text(slide: dict[str, Any]) -> str | None:
    """One step of text reduction: smaller font first, then drop the last bullet (keep at least 3)."""
    if not slide.get("compact"):
        slide["compact"] = True
        return "compact_text"
    if len(slide["bullets"]) > 3:
        slide["bullets"] = slide["bullets"][:-1]
        return "drop_bullet"
    return None


def review_and_repair(
    plan: dict[str, Any],
    assigned: list[dict[str, Any] | None],
    slide_img_dir: Path,
    first_content_page: int,
    banned: dict[int, set[str]],
    approved: dict[int, str],
    model: str,
    base_url: str,
    final: bool = False,
    overflow: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Audit slides not yet approved; mutate plan/banned with repairs. Returns findings that triggered a repair.

    On the final round a replacement figure would go out unchecked, so a rejected figure is
    removed instead of swapped.
    """
    repairs = []
    overflow = overflow or set()
    for index, (slide, asset) in enumerate(zip(plan["slides"], assigned)):
        page = first_content_page + index
        if page in overflow:  # measured from the PDF, so it covers text-only slides too
            action = shrink_text(slide)
            if action:
                repairs.append({"slide": index, "title": slide["title"], "asset": (asset or {}).get("id"), "actions": [action], "finding": "text_overflow (pdf)"})
                continue
        if not asset:
            continue
        key = f"{asset['id']}|{slide.get('layout', '')}|{slide.get('compact', False)}"
        if approved.get(index) == key:
            continue
        png = slide_img_dir / f"{page}.png"
        try:
            finding = audit_slide(slide, asset, png, model, base_url)
        except (PipelineError, OSError) as exc:
            emit_event("info", "visual_audit", f"Slide {index} audit failed; keeping it.", {"error": str(exc)[:300]})
            approved[index] = key
            continue
        actions = []
        if finding.get("figure_supports_slide") is False:
            if final:
                slide["no_figure"] = True
                slide.pop("layout", None)
                actions.append("remove_figure")
            else:
                banned.setdefault(index, set()).add(asset["id"])
                actions.append("swap_figure")
        elif finding.get("figure_too_small_to_read") is True and slide.get("layout") != "stacked":
            slide["layout"] = "stacked"
            actions.append("stacked_layout")
        if finding.get("text_overflow") is True and "remove_figure" not in actions and "swap_figure" not in actions:
            action = shrink_text(slide)
            if action:
                actions.append(action)
        if actions:
            repairs.append({"slide": index, "title": slide["title"], "asset": asset["id"], "actions": actions, "finding": finding})
        else:
            approved[index] = key
    return repairs
