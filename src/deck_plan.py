from __future__ import annotations

import re
import sys

from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pacing import build_pacing_plan
from pipeline_utils import PipelineError, emit_event, extract_json


def compact_markdown(markdown: str, max_chars: int = 42000) -> str:
    markdown = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    markdown = markdown.strip()
    if len(markdown) <= max_chars:
        return markdown
    head = markdown[: int(max_chars * 0.72)]
    tail = markdown[-int(max_chars * 0.28) :]
    return head + "\n\n[... middle content omitted for context budget ...]\n\n" + tail


def build_deck_prompt(markdown: str, goal_prompt: str, desired_minutes: int, pacing_plan: dict[str, Any]) -> str:
    slide_count = int(pacing_plan["content_slides"])
    total_slides = int(pacing_plan["total_slides"])
    words_per_slide = int(pacing_plan["words_per_slide"])
    return f"""
/no_think
You are generating a real academic presentation-video plan from OCR text.
Return ONLY valid JSON. No markdown fences.

Target:
- {total_slides} final Beamer pages total: 1 title page, 1 roadmap page, and {slide_count} content slides.
- Academic, concise, faithful to the paper.
- Beamer slides will be produced from your JSON.
- Narration must be English, specific, and paced for the requested video length.
- Every slide needs a cursor_hint for visual focus.

User instruction:
{goal_prompt}

JSON schema:
{{
  "title": "paper title",
  "authors": "author names or empty string",
  "one_sentence_summary": "faithful summary",
  "slides": [
    {{
      "title": "slide title",
      "bullets": ["bullet 1", "bullet 2", "bullet 3"],
      "speaker": "one or two concise narration sentences, paced for the requested video length",
      "cursor_hint": "title area | main bullet list | figure area | table area | center of slide"
    }}
  ]
}}

Hard constraints:
- Return {slide_count} content slides exactly.
- Each slide has 2 to 4 bullets.
- Each bullet must be under 18 words.
- Each speaker field must be 1 to 2 sentences and stay near {words_per_slide} spoken words.
- Speaker narration must sound like a natural academic talk, not a checklist.
- Do not start slide narration with repeated evidence labels, ordinal labels, or takeaway labels.
- No invented numeric results unless present in the paper text.
- Avoid citations and bibliography slides.
- Avoid appendix/checklist content.
- Do not return title, agenda, outline, or roadmap as content slides; those pages are generated separately.
- Every slide teaches new content from the paper; no slide that only links, recaps or previews other slides.

OCR text:
{compact_markdown(markdown, max_chars=14000)}
""".strip()


# Above this many content slides one LLM call cannot see the whole paper or write
# enough narration, so planning switches to outline -> per-section generation.
LONG_DECK_MIN_CONTENT_SLIDES = 13
STOP_HEADINGS = re.compile(r"^(references|bibliography|appendix|acknowledg)", re.IGNORECASE)
SKIP_HEADINGS = re.compile(r"^(contents|table of contents|list of (figures|tables|notations|symbols|abbreviations))", re.IGNORECASE)


def split_markdown_sections(markdown: str) -> list[dict[str, str]]:
    """Split OCR markdown into heading sections, dropping OCR-noise headings and back matter."""
    sections: list[dict[str, Any]] = [{"heading": "Front matter", "lines": []}]
    for line in markdown.splitlines():
        match = re.match(r"^#{1,4}\s+(.*)", line)
        heading = match.group(1).strip() if match else ""
        # MinerU emits headings like "# ↑T ]" or "## 8"; only real words make a heading.
        if heading and re.search(r"[A-Za-z]{3,}", heading):
            if STOP_HEADINGS.match(heading):
                break
            sections.append({"heading": heading, "lines": []})
            continue
        if not re.match(r"^\s*!\[", line):
            sections[-1]["lines"].append(line)
    result = []
    for section in sections:
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(section["lines"])).strip()
        if SKIP_HEADINGS.match(section["heading"]) or (not text and section["heading"] == "Front matter"):
            continue
        result.append({"heading": section["heading"], "text": text})
    return result


def build_outline_prompt(sections: list[dict[str, str]], goal_prompt: str, desired_minutes: int, pacing_plan: dict[str, Any]) -> str:
    content_slides = int(pacing_plan["content_slides"])
    digest = "\n".join(
        f"[{idx}] {section['heading']} ({len(section['text'])} chars): {' '.join(section['text'].split())[:420]}"
        for idx, section in enumerate(sections)
    )
    return f"""
/no_think
You are planning a {desired_minutes}-minute formal academic talk about one paper.
Return ONLY valid JSON. No markdown fences.

User instruction:
{goal_prompt}

Plan the talk as 4 to 9 parts that follow the paper's argument
(motivation and problem, background, method in detail, experiments and results, analysis/ablation, limitations and conclusion).
Spend most slides on the method and the experimental evidence. Skip front matter, acknowledgements and references.

JSON schema:
{{
  "title": "paper title",
  "authors": "author names or empty string",
  "one_sentence_summary": "faithful one-sentence summary of the contribution",
  "sections": [
    {{
      "title": "short part title",
      "source_ids": [list of paper section numbers in brackets below that this part is based on],
      "slides": number of slides for this part,
      "focus": "what this part must explain to the audience, one sentence"
    }}
  ]
}}

Hard constraints:
- The "slides" values must add up to exactly {content_slides}.
- Every part uses at least one source id.
- Do not create title, agenda, outline, or references parts.

Paper sections (id, heading, length, opening text):
{digest}
""".strip()


def build_section_prompt(
    plan_head: dict[str, Any],
    part: dict[str, Any],
    source_text: str,
    previous_titles: list[str],
    pacing_plan: dict[str, Any],
    narration_mode: str = "paper",
) -> str:
    words = int(pacing_plan["words_per_slide"])
    outline = "\n".join(f"- {item['title']}: {item.get('focus', '')}" for item in plan_head["sections"])
    previous = "\n".join(f"- {title}" for title in previous_titles) or "- (this is the first part)"
    audience = "students in a course lesson" if narration_mode == "course" else "a research audience at a formal paper presentation"
    return f"""
/no_think
You are writing slides and spoken narration for one part of a formal academic talk to {audience}.
Return ONLY valid JSON. No markdown fences.

Talk: {plan_head['title']}
Summary: {plan_head.get('one_sentence_summary', '')}
Full talk outline:
{outline}

Write the part "{part['title']}". Goal: {part.get('focus', '')}
Slides already covered (do not repeat them):
{previous}

JSON schema:
{{
  "slides": [
    {{
      "title": "specific slide title",
      "bullets": ["bullet 1", "bullet 2", "bullet 3"],
      "speaker": "spoken narration for this slide",
      "cursor_hint": "title area | main bullet list | figure area | table area | center of slide"
    }}
  ]
}}

Hard constraints:
- Return exactly {int(part['slides'])} slides.
- Each slide has 3 to 5 bullets, each under 18 words, with concrete content (names, settings, numbers from the text).
- Each speaker field is {words} to {int(words * 1.2)} spoken English words (longer text is trimmed later; shorter text makes the talk run short).
- Narration explains like a presenter: define terms, walk through how the method works step by step,
  say what each experiment compares and what the numbers show, and link to the previous slide naturally.
- Only use facts and numbers that appear in the source text. Never invent results.
- The speaker field is read aloud: no LaTeX or math markup; say symbols and formulas in plain words.
- Bullets are read on screen: write numbers as digits with their symbols (%, x, decimals), never spelled out.
- No citations, no "in this slide" or "next slide" filler, no repeated sentence openers.
- Every slide teaches new content from the source text; no slide that only links, recaps or previews other slides.

Source text for this part:
{compact_markdown(source_text, max_chars=20000)}
""".strip()


def rebalance_slide_counts(counts: list[int], total: int) -> list[int]:
    counts = [max(1, int(count)) for count in counts][:total]
    while sum(counts) > total:
        counts[counts.index(max(counts))] -= 1
    while sum(counts) < total:
        counts[counts.index(min(counts))] += 1
    return counts


def plan_long_deck(
    markdown: str,
    goal_prompt: str,
    desired_minutes: int,
    pacing_plan: dict[str, Any],
    generate: Any,
    narration_mode: str = "paper",
) -> tuple[dict[str, Any], str]:
    """Outline the talk, then generate each part from its own source sections.

    `generate(prompt) -> str` is the LLM call. Returns (raw plan, raw model log).
    """
    sections = split_markdown_sections(markdown)
    if not sections:
        raise PipelineError("OCR markdown has no usable sections.")
    log: list[str] = []

    def ask_json(prompt: str, label: str) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in (1, 2):
            raw = generate(prompt)
            log.append(f"===== {label} (attempt {attempt}) =====\n{raw}")
            try:
                return extract_json(raw)
            except PipelineError as exc:
                last_error = exc
        raise PipelineError(f"{label}: model did not return JSON twice. {last_error}")

    outline = ask_json(build_outline_prompt(sections, goal_prompt, desired_minutes, pacing_plan), "outline")
    parts = [part for part in outline.get("sections") or [] if isinstance(part, dict) and str(part.get("title") or "").strip()]
    if not parts:
        raise PipelineError("Outline has no sections.")
    content_slides = int(pacing_plan["content_slides"])
    parts = parts[:content_slides]
    for part, count in zip(parts, rebalance_slide_counts([part.get("slides") or 1 for part in parts], content_slides)):
        part["slides"] = count
        part["title"] = str(part["title"]).strip()[:60]
    plan_head = {
        "title": str(outline.get("title") or "Academic Paper Presentation"),
        "authors": str(outline.get("authors") or ""),
        "one_sentence_summary": str(outline.get("one_sentence_summary") or ""),
        "sections": [{"title": part["title"], "focus": str(part.get("focus") or "")} for part in parts],
    }

    slides: list[dict[str, Any]] = []
    sources: dict[str, str] = {}
    for idx, part in enumerate(parts, start=1):
        # The digest shows ids as "[4]" and models echo them in any form: 4, "4", "[4]".
        ids = [int(n) for i in part.get("source_ids") or [] for n in re.findall(r"\d+", str(i)) if int(n) < len(sections)]
        source = "\n\n".join(f"## {sections[i]['heading']}\n{sections[i]['text']}" for i in ids)
        if len(source) < 400:  # bad or missing ids: fall back to the whole paper
            source = "\n\n".join(f"## {s['heading']}\n{s['text']}" for s in sections)
        sources[part["title"]] = source
        emit_event("info", "ollama_plan", f"Writing part {idx}/{len(parts)}: {part['title']}", {"slides": part["slides"]})
        prompt = build_section_prompt(plan_head, part, source, [s["title"] for s in slides], pacing_plan, narration_mode)
        result = ask_json(prompt, f"part {idx}: {part['title']}")
        part_slides = [s for s in result.get("slides") or [] if isinstance(s, dict)][: part["slides"]]
        for slide in part_slides:
            slide["section"] = part["title"]
        slides.extend(part_slides)

    # A part given more slides than its source supports gets padded with recap/preview slides, and neighbouring
    # parts can each re-teach the same material. The model reviews
    # the whole deck once; each slide it flags is rewritten from its part's source with all other titles excluded.
    try:
        flagged = ask_json(build_redundancy_prompt(slides), "redundancy review").get("redundant") or []
    except PipelineError:
        flagged = []
    by_title = {part["title"]: part for part in parts}
    for index in sorted({int(i) for i in flagged if str(i).isdigit() and 0 <= int(i) < len(slides) - 1}):
        part = by_title.get(slides[index].get("section"))
        if not part:
            continue
        others = [s["title"] for j, s in enumerate(slides) if j != index]
        emit_event("info", "ollama_plan", f"Rewriting slide {index + 1} (no new content): {slides[index].get('title')}", {})
        prompt = build_section_prompt(plan_head, {**part, "slides": 1}, sources[part["title"]], others, pacing_plan, narration_mode)
        try:
            new = [s for s in ask_json(prompt, f"rewrite slide {index + 1}").get("slides") or [] if isinstance(s, dict)]
        except PipelineError:
            continue
        taken = {str(s.get("title", "")).strip().lower() for j, s in enumerate(slides) if j != index}
        taken.add(part["title"].lower())
        if new and str(new[0].get("title", "")).strip().lower() not in taken:  # a reused title means nothing new was found
            slides[index] = {**new[0], "section": part["title"]}
    return {**plan_head, "slides": slides}, "\n\n".join(log)


def build_redundancy_prompt(slides: list[dict[str, Any]]) -> str:
    listing = "\n".join(
        f"{index}. {slide.get('title')}: " + " / ".join(str(b) for b in slide.get("bullets") or [])
        for index, slide in enumerate(slides)
    )
    return f"""
/no_think
These are the slides of an academic talk (index. title: bullets).
List the slides that present no new information of their own: they only summarize, recap, link or preview
material covered by other slides, or they teach the same points as an earlier slide (list only the later one).
The last slide of the talk may conclude and is never listed.
Return ONLY JSON: {{"redundant": [indices]}} (empty list if none).

{listing}
""".strip()


def target_content_slide_count(desired_minutes: int, target_slides: int | None = None) -> int:
    return int(build_pacing_plan(desired_minutes, target_slides)["content_slides"])


def target_speaker_words(desired_minutes: int, target_slides: int | None = None) -> int:
    return int(build_pacing_plan(desired_minutes, target_slides)["words_per_slide"])


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", text))


def trim_speaker_text(speaker: str, max_words: int) -> str:
    speaker = re.sub(r"\s+", " ", speaker).strip()
    if word_count(speaker) <= max_words:
        return speaker

    allowance = max_words + 8
    sentences = re.split(r"(?<=[.!?])\s+", speaker)
    kept: list[str] = []
    kept_words = 0
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        sentence_words = word_count(sentence)
        if kept and kept_words + sentence_words > allowance:
            break
        kept.append(sentence)
        kept_words += sentence_words
        if kept_words >= max_words:
            break
    if kept:
        return " ".join(kept).strip()

    words = re.findall(r"\S+", speaker)
    trimmed = " ".join(words[:allowance]).rstrip(".,;:")
    if trimmed and not trimmed.endswith((".", "!", "?")):
        trimmed += "."
    return trimmed


def activity_phrase(text: str) -> str:
    phrase = re.sub(r"\s+", " ", text).strip(" .").lower()
    replacements = {
        "analyzes ": "analyzing ",
        "detects ": "detecting ",
        "filters ": "filtering ",
        "refines ": "refining ",
        "divides ": "dividing ",
        "identifies ": "identifying ",
        "applies ": "applying ",
        "erases ": "erasing ",
        "preserves ": "preserving ",
        "finalizes ": "finalizing ",
        "leverages ": "leveraging ",
        "prevents ": "preventing ",
        "reduces ": "reducing ",
        "maintains ": "maintaining ",
        "outperforms ": "outperforming ",
        "computes ": "computing ",
        "separates ": "separating ",
        "models ": "modeling ",
        "balances ": "balancing ",
        "generates ": "generating ",
        "optimizes ": "optimizing ",
        "minimizes ": "minimizing ",
        "maximizes ": "maximizing ",
    }
    for source, target in replacements.items():
        if phrase.startswith(source):
            return target + phrase[len(source):]
    if phrase.startswith("iteratively evaluates "):
        return "iteratively evaluating " + phrase[len("iteratively evaluates "):]
    return phrase


def focus_phrase(text: str) -> str:
    phrase = re.sub(r"\s+", " ", text).strip(" .").lower()
    phrase = phrase.replace("(gcns)", "GCNs")
    phrase = re.sub(r"^loss component one:\s*", "the stealth loss term ", phrase)
    phrase = re.sub(r"^loss component two:\s*", "the attack loss term ", phrase)
    if phrase.startswith("dataset:"):
        return "the dataset choice, " + phrase.split(":", 1)[1].strip()
    if phrase.startswith("architecture:"):
        return "the model architecture, " + phrase.split(":", 1)[1].strip()
    if phrase.startswith("attack loss maximizes "):
        return "how the attack loss maximizes " + phrase[len("attack loss maximizes "):]
    if phrase.startswith("evaluation should "):
        return "why evaluation should " + phrase[len("evaluation should "):]
    verb_map = {
        "coordinate ": "the need to coordinate ",
        "balance ": "the need to balance ",
        "leverage ": "how it leverages ",
        "model ": "how it models ",
        "minimize ": "how the loss minimizes ",
        "maximize ": "how the loss maximizes ",
        "leverages": "how it leverages",
        "models": "how it models",
        "nodes represent": "how nodes represent",
        "edges encode": "how edges encode",
        "achieves": "how the method achieves",
        "reduces": "how the method reduces",
        "maintains": "how the method maintains",
        "outperforms": "how the method outperforms",
        "evades": "how the attack evades",
        "resists": "how the attack resists",
        "robust against": "the method is robust against",
    }
    for source, target in verb_map.items():
        if phrase.startswith(source):
            return target + phrase[len(source):]
    return phrase


def natural_followup_sentences(slide_title: str, bullets: list[str], desired_minutes: int) -> list[str]:
    '''
    ORIGINAL COMMENTED OUT:

    else:
        templates = [
            (f"This point anchors the slide around {first}.", f"The next detail to watch is {second}."),
            (f"[old audience-facing prompt around {first}]", f"With that context, {second} becomes easier to place."),
            (f"A natural way to read this slide is through {first}.", f"That framing leaves {second} as the supporting detail."),
        ]

    Problem:
    - The old audience-facing prompt was unnatural.
    - It appears in subtitles exactly as seen in your screenshot.
    '''
    clean_bullets = [re.sub(r"\s+", " ", bullet).strip(" .") for bullet in bullets if str(bullet).strip()]
    if not clean_bullets:
        return ["This keeps the talk focused on the paper's central result."]

    title = slide_title.lower()
    first = clean_bullets[0].lower()
    second = clean_bullets[1].lower() if len(clean_bullets) > 1 else first
    first_activity = activity_phrase(first)
    second_activity = activity_phrase(second)
    first_focus = focus_phrase(first)
    second_focus = focus_phrase(second)

    if any(term in title for term in ["problem", "threat", "attack", "vulnerab"]):
        first_fact = first_focus if first_focus.startswith("the fact that") else f"the fact that {first}"
        second_fact = second_focus if second_focus.startswith("the fact that") else f"the fact that {second}"
        return [
            f"This frames the threat model around {first_fact}.",
            f"This also keeps attention on {second_fact}.",
        ]

    if any(term in title for term in ["method", "stage", "framework", "pipeline", "partition", "filter", "unlearning"]):
        return [
            f"In practice, this step focuses on {first_activity}.",
            f"From there, the next design constraint is {second_activity}.",
        ]

    if any(term in title for term in ["experiment", "result", "metric", "setup", "performance"]):
        return [
            f"The comparison should focus on {first_focus}.",
            f"The next check is consistency across the evaluation for {second_focus}.",
        ]

    first_intro = "Start by noting" if first_focus.startswith(("how ", "the need to ")) else "Start by noting that"
    return [
        f"{first_intro} {first_focus}.",
        f"Then connect that to {second_focus}.",
    ]


def teaching_context_sentences(slide_title: str, bullets: list[str], narration_mode: str = "paper") -> list[str]:
    title = re.sub(r"\s+", " ", slide_title).strip()
    clean_bullets = [re.sub(r"\s+", " ", item).strip().rstrip(".") for item in bullets if item.strip()]
    first = clean_bullets[0].lower() if clean_bullets else "the central claim"
    second = clean_bullets[1].lower() if len(clean_bullets) > 1 else "the supporting evidence"
    third = clean_bullets[2].lower() if len(clean_bullets) > 2 else "the limitation to keep in mind"
    lower_title = title.lower()
    if any(term in lower_title for term in ["experiment", "result", "metric", "ablation", "evaluation", "performance"]):
        return [
            f"When reading this result, focus first on how {first} changes the interpretation of the experiment.",
            f"The useful comparison is whether {second} stays consistent when the evaluation setting changes.",
            f"This matters because the claim is only persuasive if {third} does not hide a trade-off.",
        ]
    if any(term in lower_title for term in ["method", "stage", "framework", "pipeline", "algorithm", "filter"]):
        return [
            f"The method is best understood as a sequence of decisions rather than a single black-box operation.",
            f"The first decision controls {first}, while the next one checks whether {second} remains reliable.",
            f"This makes the slide a bridge between the paper's motivation and the concrete implementation details.",
        ]
    if any(term in lower_title for term in ["problem", "motivation", "challenge", "attack", "threat", "vulnerab"]):
        return [
            f"The teaching point is to separate the observable symptom from the underlying cause.",
            f"Here the symptom is {first}, but the deeper issue is how {second} affects the system as a whole.",
            f"Keeping that distinction clear makes the later method and evaluation easier to follow.",
        ]
    if any(term in lower_title for term in ["limitation", "takeaway", "discussion", "future", "conclusion"]):
        return [
            f"The practical takeaway is not that the method is complete, but that it narrows the problem into testable parts.",
            f"A careful reader should ask whether {first} and {second} would still hold under a stronger setting.",
            f"That gives the ending a concrete research direction rather than only a summary of the slide deck.",
        ]
    if narration_mode == "course":
        return [
            f"At this point in the lesson, the important move is to connect {first} with the slide title.",
            f"That connection helps the audience understand why {second} is not just a detail but part of the argument.",
            f"The next slide can then build on this idea without reintroducing the same background again.",
        ]
    return [
        f"At this point in the presentation, connect {first} with the slide title.",
        f"That connection explains why {second} is part of the paper's argument rather than a separate detail.",
        f"The next slide can then build on this idea without repeating the same background.",
    ]


def sanitize_narration_mode_text(text: str, narration_mode: str = "paper") -> str:
    if narration_mode == "course":
        return text
    replacements = {
        r"\bat this point in the lesson\b": "at this point in the presentation",
        r"\bthis lesson\b": "this presentation",
        r"\bthe lesson\b": "the presentation",
        r"\blesson\b": "presentation",
        r"\bcourse sources\b": "paper sources",
        r"\bcourse source\b": "paper source",
        r"\bcourse\b": "paper",
    }
    cleaned = text
    for pattern, replacement in replacements.items():
        cleaned = re.sub(pattern, replacement, cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def expand_speaker_text(
    speaker: str,
    slide_title: str,
    bullets: list[str],
    desired_minutes: int,
    words_per_slide: int | None = None,
    narration_mode: str = "paper",
) -> str:
    speaker = re.sub(r"\s+", " ", speaker).strip()
    speaker = sanitize_narration_mode_text(speaker, narration_mode)
    if not speaker:
        speaker = f"This slide explains {slide_title}."
    if not speaker.endswith((".", "!", "?")):
        speaker += "."

    target_words = words_per_slide or target_speaker_words(desired_minutes)
    # Narration within 75% of budget is real model text; template filler would only make it worse.
    if word_count(speaker) >= target_words * 0.75:
        return trim_speaker_text(speaker, target_words)

    additions = natural_followup_sentences(slide_title, bullets, desired_minutes)
    for addition in additions:
        if word_count(speaker) >= target_words:
            break
        if word_count(speaker) + word_count(addition) <= target_words + 8:
            speaker = f"{speaker} {addition}"
    if word_count(speaker) < target_words:
        for addition in teaching_context_sentences(slide_title, bullets, narration_mode=narration_mode):
            if word_count(speaker) >= target_words:
                break
            if word_count(speaker) + word_count(addition) <= target_words + 12:
                speaker = f"{speaker} {addition}"
    return trim_speaker_text(sanitize_narration_mode_text(speaker, narration_mode), target_words)


def clip_words(text: str, limit: int) -> str:
    """Cut at a word boundary so slides never show half a word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:.-") + "..."


def spoken_text(text: str) -> str:
    """Narration is read by TTS and shown as subtitles: drop LaTeX markup, keep the symbols it wraps."""
    text = re.sub(r"\\[a-zA-Z]+|[{}$\\^_]", " ", text)
    return re.sub(r"\s+([,.;:!?)])", r"\1", " ".join(text.split()))


def validate_plan(plan: dict[str, Any], desired_minutes: int, pacing_plan: dict[str, Any], narration_mode: str = "paper") -> dict[str, Any]:
    title = str(plan.get("title") or "Academic Paper Presentation").strip()
    authors = str(plan.get("authors") or "").strip()
    slides = plan.get("slides")
    if not isinstance(slides, list) or len(slides) < 5:
        raise PipelineError("Model plan has too few slides.")

    max_slides = int(pacing_plan["content_slides"])
    speaker_chars = max(900, int(pacing_plan["words_per_slide"]) * 10)
    normalized = []
    for idx, slide in enumerate(slides, start=1):
        if not isinstance(slide, dict):
            continue
        slide_title = str(slide.get("title") or f"Slide {idx}").strip()
        title_key = re.sub(r"[^a-z0-9]+", " ", slide_title.lower()).strip()
        if title_key in {"title", "title slide", "roadmap", "talk roadmap", "agenda", "outline", "presentation outline"}:
            continue
        bullets_raw = slide.get("bullets") or []
        bullets = [str(item).strip() for item in bullets_raw if str(item).strip()]
        bullets = bullets[:5]
        speaker = spoken_text(str(slide.get("speaker") or f"This slide explains {slide_title}.").strip())
        if len(bullets) < 2:  # borrow the narration's own sentences instead of generic filler bullets
            sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", speaker) if len(item.split()) >= 4]
            bullets.extend(item for item in sentences[: 3 - len(bullets)] if item not in bullets)
        speaker = expand_speaker_text(
            speaker,
            slide_title,
            bullets,
            desired_minutes,
            int(pacing_plan["words_per_slide"]),
            narration_mode=narration_mode,
        )
        cursor_hint = str(slide.get("cursor_hint") or "main bullet list").strip()
        item = {
            "title": clip_words(slide_title, 90),
            "bullets": [clip_words(b, 150) for b in bullets],
            "speaker": speaker[:speaker_chars],
            "cursor_hint": cursor_hint[:80],
        }
        if slide.get("section"):
            item["section"] = str(slide["section"])[:60]
        normalized.append(item)
        if len(normalized) >= max_slides:
            break
    if len(normalized) < 5:
        raise PipelineError("Model plan normalization produced too few slides.")
    result = {
        "title": title[:140],
        "authors": authors[:180],
        "one_sentence_summary": str(plan.get("one_sentence_summary") or "").strip()[:300],
        "slides": normalized,
    }
    used_sections = {slide.get("section") for slide in normalized}
    sections = [s for s in plan.get("sections") or [] if s.get("title") in used_sections]
    if sections:
        result["sections"] = sections
    return result
