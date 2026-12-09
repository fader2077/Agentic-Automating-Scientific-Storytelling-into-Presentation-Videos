from __future__ import annotations

import math
from typing import Any


# Measured F5TTS natural speaking rate with the fallback reference voice (2026-12-04):
# 1.3 words/s on a 3-minute talk, 1.46 words/s on a 19-minute talk.
SPEECH_WORDS_PER_SECOND = 1.4
MAX_TALK_MINUTES = 60
TITLE_WORDS = 48


def clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def choose_total_slides(desired_minutes: int, requested_total_slides: int | None) -> int:
    if requested_total_slides:
        return int(clamp(requested_total_slides, 5, 80))
    minutes = max(1, int(desired_minutes))
    if minutes <= 3:
        return int(clamp(2 + minutes * 3, 8, 11))
    if minutes <= 6:
        return 12
    # Long talks: roughly one slide per minute, e.g. 20 min -> 26, 30 -> 35, 50 -> 53.
    return int(clamp(round(minutes * 0.9) + 8, 14, 60))


def build_pacing_plan(desired_minutes: int, requested_total_slides: int | None = None) -> dict[str, Any]:
    """Slide count and per-slide word budget for a talk of the requested length.

    F5TTS speaks at its natural speed; the talk length is controlled by the script word budget.
    """
    minutes = int(desired_minutes)
    target_seconds = float(max(60, minutes * 60))
    total_slides = choose_total_slides(minutes, requested_total_slides)
    content_slides = max(1, total_slides - 2)
    target_total_words = int(clamp(target_seconds * SPEECH_WORDS_PER_SECOND, 200, MAX_TALK_MINUTES * 60 * SPEECH_WORDS_PER_SECOND))
    return {
        "desired_minutes": minutes,
        "requested_total_slides": requested_total_slides,
        "total_slides": total_slides,
        "content_slides": content_slides,
        "target_seconds": target_seconds,
        "min_seconds": float(max(45, minutes * 60 - 60)),
        "max_seconds": float(minutes * 60 + 60),
        "target_total_words": target_total_words,
        "title_words": TITLE_WORDS,
        "words_per_slide": int(clamp(math.floor((target_total_words - TITLE_WORDS) / content_slides), 22, 140)),
    }


if __name__ == "__main__":
    plan = build_pacing_plan(20)
    assert (plan["total_slides"], plan["content_slides"], plan["words_per_slide"]) == (26, 24, 68), plan
    print("pacing_ok")
