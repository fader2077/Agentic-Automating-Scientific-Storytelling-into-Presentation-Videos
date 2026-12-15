"""Point the cursor at what the narration is talking about.

Each rendered slide is read back from the Beamer PDF: every body text line and every figure
becomes a target with a position. Each narrated sentence (timed by forced alignment of the
narration to the audio) is matched to the target that shares the most content words with it,
and the cursor moves there when the sentence starts. Output has the same shape as
cursor_router.build_cursor_timeline, so cursor_overlay renders it unchanged.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from media import proportional_word_timings, word_timings  # noqa: E402
from pipeline_utils import ffprobe_duration  # noqa: E402

VIDEO_W, VIDEO_H = 1280, 720
FIGURE_WORDS = {"table", "figure", "chart", "plot", "shows", "shown", "results", "compares", "comparison", "diagram"}
STOPWORDS = set(
    "the and for that this with from are was were our their its into than then they them these those there"
    " which while what when where who will would can could should have has had not but also more most such"
    " each other over under between about using used use based all any both only very just".split()
)


def content_words(text: str) -> set[str]:
    words = {word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) >= 3 and word not in STOPWORDS}
    return {word[:-1] if word.endswith("s") and len(word) > 4 else word for word in words}  # crude plural fold


def page_targets(pdf_path: Path) -> list[list[dict[str, Any]]]:
    """Per page: [{"words": set, "point": (x, y)}] in video pixels; body lines first, then figures."""
    import fitz

    pages = []
    with fitz.open(pdf_path) as doc:
        for page in doc:
            sx, sy = VIDEO_W / page.rect.width, VIDEO_H / page.rect.height
            top, bottom = page.rect.height * 0.12, page.rect.height * 0.92  # skip title bar and footer
            lines = []
            for block in page.get_text("dict")["blocks"]:
                if block["type"] != 0:
                    continue
                for line in block["lines"]:
                    text = " ".join(span["text"] for span in line["spans"]).strip()
                    x0, y0, x1, y1 = line["bbox"]
                    if text and top < y0 and y1 < bottom:
                        lines.append({"text": text, "bbox": (x0, y0, x1, y1)})
            targets = [
                {"words": content_words(item["text"]), "point": (max(8, item["bbox"][0] * sx - 18), (item["bbox"][1] + item["bbox"][3]) / 2 * sy)}
                for item in lines
            ]
            for image in page.get_image_info():
                x0, y0, x1, y1 = image["bbox"]
                if (x1 - x0) * (y1 - y0) < page.rect.width * page.rect.height * 0.04:
                    continue  # bullet glyphs, logos
                caption = " ".join(item["text"] for item in lines if y1 - 2 <= item["bbox"][1] <= y1 + 45 and item["bbox"][2] > x0 and item["bbox"][0] < x1)
                targets.append({"words": content_words(caption) | FIGURE_WORDS, "point": ((x0 + x1) / 2 * sx, (y0 + y1) / 2 * sy), "figure": True})
            pages.append([target for target in targets if target["words"]])
    return pages


def best_target(sentence: str, targets: list[dict[str, Any]]) -> dict[str, Any] | None:
    words = content_words(sentence)
    scored = []
    for target in targets:
        overlap = len(words & target["words"])
        if overlap:
            scored.append((overlap / math.sqrt(len(target["words"])), target))
    return max(scored, key=lambda item: item[0])[1] if scored else None


def sentence_spans(words: list[str], times: list[tuple[float, float]]) -> list[tuple[float, str]]:
    sentences, start, current = [], None, []
    for word, (word_start, _) in zip(words, times):
        start = word_start if start is None else start
        current.append(word)
        if word.endswith((".", "!", "?", ";", ":")):
            sentences.append((start, " ".join(current)))
            start, current = None, []
    if current:
        sentences.append((start or 0.0, " ".join(current)))
    return sentences


def build_grounded_cursor(pdf_path: Path, manifest_path: Path, audio_dir: Path, cursor_path: Path) -> int:
    """Write cursor.json; returns the number of cursor moves."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    targets_by_page = page_targets(pdf_path)
    output: list[dict[str, Any]] = []
    clock = 0.0
    for index, slide in enumerate(manifest["slides"]):
        wav = audio_dir / f"{index}.wav"
        duration = ffprobe_duration(wav)
        text = " ".join(str(chunk.get("text") or "") for chunk in slide.get("chunks", [])).strip()
        words = text.split()
        times = word_timings(wav, words) if words else None
        if words and (times is None or len(times) != len(words)):
            times = proportional_word_timings(words, 0.0, duration)
        targets = targets_by_page[index] if index < len(targets_by_page) else []
        point = targets[0]["point"] if targets else (VIDEO_W * 0.3, VIDEO_H * 0.45)
        moves = []
        for start, sentence in sentence_spans(words, times or []):
            target = best_target(sentence, targets)
            point = target["point"] if target else point
            if not moves or moves[-1][1] != point:
                moves.append((start, point, sentence))
        if not moves:
            moves = [(0.0, point, text)]
        for move_index, (start, move_point, sentence) in enumerate(moves):
            end = moves[move_index + 1][0] if move_index + 1 < len(moves) else duration
            output.append(
                {
                    "start": round(clock + (0.0 if move_index == 0 else start), 3),
                    "end": round(clock + end, 3),
                    "text": sentence,
                    "cursor": [round(move_point[0], 1), round(move_point[1], 1)],
                }
            )
        clock += duration
    cursor_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    return len(output)
