from __future__ import annotations

import json
import os
import re
import sys

from pathlib import Path
from typing import Any, Callable
from opencc import OpenCC

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline_utils import PipelineError, extract_json, ffprobe_duration, ollama_generate, run, write_json


def numeric_wav_files(audio_dir: Path) -> list[Path]:
    return sorted(audio_dir.glob("*.wav"), key=lambda item: int(item.stem) if item.stem.isdigit() else item.stem)


def atempo_filter(speed: float) -> str:
    factors: list[float] = []
    remaining = speed
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    factors.append(remaining)
    return ",".join(f"atempo={factor:.6g}" for factor in factors)


def condition_audio_files(audio_dir: Path) -> dict[str, Any]:
    files = numeric_wav_files(audio_dir)
    if not files:
        return {"changed": False, "files": 0}

    audio_filter = "loudnorm=I=-18:TP=-2.5:LRA=11,alimiter=limit=0.82:attack=5:release=100:level=false"
    for wav_path in files:
        temp_path = wav_path.with_suffix(".conditioned.wav")
        run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(wav_path),
                "-filter:a",
                audio_filter,
                str(temp_path),
            ],
            timeout=180,
        )
        os.replace(temp_path, wav_path)
    return {"changed": True, "files": len(files), "filter": audio_filter}


MAX_SLIDE_PAUSE = 1.5


def normalize_audio_total_duration(audio_dir: Path, desired_minutes: int) -> dict[str, Any]:
    files = numeric_wav_files(audio_dir)
    durations = [ffprobe_duration(path) for path in files]
    original_total = sum(durations)
    requested_total = max(30.0, float(desired_minutes) * 60.0)
    allowed_shortfall = 60.0 if desired_minutes >= 3 else 0.0
    target_total = max(30.0, requested_total - allowed_shortfall)
    if not files or original_total <= 0:
        return {
            "changed": False,
            "original_total": round(original_total, 3),
            "target_total": round(target_total, 3),
            "requested_total": round(requested_total, 3),
        }

    slide_pause = 0.0
    if original_total < target_total:
        # A short talk gets a natural beat after each slide (max 1.5 s) rather than slowed speech.
        slide_pause = min(MAX_SLIDE_PAUSE, (target_total - original_total) / len(files))
        for wav_path in files:
            temp_path = wav_path.with_suffix(".padded.wav")
            run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav_path), "-af", f"apad=pad_dur={slide_pause:.3f}", str(temp_path)],
                timeout=180,
            )
            os.replace(temp_path, wav_path)
        original_total += slide_pause * len(files)

    speed = original_total / target_total
    if 0.98 <= speed <= 1.08 or slide_pause:
        if slide_pause:
            return {
                "changed": True,
                "mode": "slide_pauses",
                "slide_pause": round(slide_pause, 3),
                "original_total": round(original_total, 3),
                "target_total": round(target_total, 3),
                "requested_total": round(requested_total, 3),
                "speed": round(speed, 3),
            }
        return {
            "changed": False,
            "mode": "natural",
            "original_total": round(original_total, 3),
            "target_total": round(target_total, 3),
            "requested_total": round(requested_total, 3),
            "speed": round(speed, 3),
        }

    if speed < 0.98:
        return {
            "changed": False,
            "mode": "short_natural",
            "original_total": round(original_total, 3),
            "target_total": round(target_total, 3),
            "requested_total": round(requested_total, 3),
            "speed": round(speed, 3),
            "reason": "Accepted shorter natural narration instead of adding silence or slowing synthesized speech.",
        }

    if original_total <= requested_total + 30.0:
        return {
            "changed": False,
            "mode": "accepted_slow_natural",
            "original_total": round(original_total, 3),
            "target_total": round(target_total, 3),
            "requested_total": round(requested_total, 3),
            "speed": round(speed, 3),
            "reason": "Accepted slower natural narration instead of speeding speech.",
        }

    if speed > 1.25:
        return {
            "changed": False,
            "mode": "no_aggressive_speedup",
            "original_total": round(original_total, 3),
            "target_total": round(target_total, 3),
            "requested_total": round(requested_total, 3),
            "speed": round(speed, 3),
            "reason": "Skipped aggressive speed-up to preserve voice quality.",
        }

    audio_filter = atempo_filter(speed)
    for wav_path in files:
        temp_path = wav_path.with_suffix(".normalized.wav")
        run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(wav_path),
                "-filter:a",
                audio_filter,
                str(temp_path),
            ],
            timeout=180,
        )
        os.replace(temp_path, wav_path)
    normalized_total = sum(ffprobe_duration(path) for path in files)
    return {
        "changed": True,
        "mode": "safe_atempo",
        "original_total": round(original_total, 3),
        "target_total": round(target_total, 3),
        "requested_total": round(requested_total, 3),
        "normalized_total": round(normalized_total, 3),
        "speed": round(speed, 3),
        "filter": audio_filter,
    }


def split_subtitle_cues(text: str, max_words: int = 7, max_chars: int = 52) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", text) if item.strip()]
    cues: list[str] = []
    for sentence in sentences or [text]:
        words = sentence.split()
        groups: list[list[str]] = []
        current: list[str] = []
        for word in words:
            candidate = " ".join(current + [word])
            if current and (len(candidate) > max_chars or len(current) >= max_words):
                groups.append(current)
                current = [word]
            else:
                current.append(word)
        if current:
            groups.append(current)
        groups = balance_groups(words, len(groups), max_words, max_chars) or groups
        cues.extend(format_subtitle_cue(" ".join(group), max_chars=max_chars) for group in groups)
    return [cue for cue in cues if cue]


def balance_groups(words: list[str], count: int, max_words: int, max_chars: int) -> list[list[str]] | None:
    """Same number of cues as greedy filling, but even lengths: no one-word tail like "limitations." alone."""
    if count <= 1:
        return None
    total = sum(len(word) + 1 for word in words)
    groups, current, size = [], [], 0
    for index, word in enumerate(words):
        current.append(word)
        size += len(word) + 1
        remaining_groups = count - len(groups) - 1
        if remaining_groups and size >= total * (len(groups) + 1) / count and len(words) - index - 1 >= remaining_groups:
            groups.append(current)
            current = []
    groups.append(current)
    fits = all(group and len(group) <= max_words and len(" ".join(group)) <= max_chars for group in groups)
    return groups if fits and len(groups) == count else None


def compact_slide_captions(text: str, max_cues: int = 2, max_words: int = 7, max_chars: int = 44) -> list[str]:
    captions: list[str] = []
    seen: set[str] = set()
    sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text).strip()) if item.strip()]
    for sentence in sentences or [text]:
        caption = sentence.replace("\n", " ")
        words = caption.split()[:max_words]
        caption = " ".join(words).rstrip(".,;:")
        if len(caption) > max_chars:
            caption = caption[:max_chars].rsplit(" ", 1)[0].rstrip(".,;:")
        key = caption.lower()
        if caption and key not in seen:
            captions.append(caption)
            seen.add(key)
        if len(captions) >= max_cues:
            break
    return captions


def compact_slide_caption(text: str, max_words: int = 7, max_chars: int = 44) -> str:
    captions = compact_slide_captions(text, max_cues=1, max_words=max_words, max_chars=max_chars)
    return captions[0] if captions else ""


def format_subtitle_cue(text: str, max_chars: int = 74) -> str:
    words = text.split()
    if len(" ".join(words)) <= max_chars:
        return " ".join(words)
    lines: list[str] = []
    current: list[str] = []
    line_limit = max(24, max_chars // 2)
    for word in words:
        candidate = " ".join(current + [word])
        if current and len(candidate) > line_limit and not lines:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    lines.append(" ".join(current))
    return "\n".join(lines)  # at most two lines and never drops words: subtitle timing counts every word


_ALIGNER: dict[str, Any] = {}


def word_timings(wav_path: Path, words: list[str]) -> list[tuple[float, float]] | None:
    """Cached by file, size and mtime: the cursor and subtitle steps align the same audio."""
    stat = Path(wav_path).stat()
    key = (str(wav_path), stat.st_size, stat.st_mtime_ns, tuple(words))
    cache = _ALIGNER.setdefault("cache", {})
    if key not in cache:
        cache[key] = _align_words(Path(wav_path), words)
    return cache[key]


def _align_words(wav_path: Path, words: list[str]) -> list[tuple[float, float]] | None:
    """Forced-align known words to the audio (wav2vec2 CTC); returns (start, end) seconds per word.

    Words with no letters (numbers, symbols) get times interpolated from their neighbours.
    Returns None if alignment is unavailable, so callers fall back to length-proportional timing.
    """
    try:
        import soundfile
        import torch
        import torchaudio
        from torchaudio.functional import forced_align, merge_tokens

        if "model" not in _ALIGNER:
            bundle = torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H
            device = "cuda" if torch.cuda.is_available() else "cpu"
            _ALIGNER.update(
                model=bundle.get_model().to(device).eval(),
                rate=bundle.sample_rate,
                vocab={label: index for index, label in enumerate(bundle.get_labels())},
                device=device,
            )
        model, vocab, device = _ALIGNER["model"], _ALIGNER["vocab"], _ALIGNER["device"]
        audio, rate = soundfile.read(str(wav_path), dtype="float32", always_2d=True)
        wave = torch.from_numpy(audio.mean(axis=1)).unsqueeze(0)
        seconds = wave.shape[1] / rate
        wave = torchaudio.functional.resample(wave, rate, _ALIGNER["rate"])
        word_tokens = [[vocab[ch] for ch in word.upper() if ch in vocab and ch not in "-|"] for word in words]
        targets = [token for tokens in word_tokens for token in tokens]
        if not targets:
            return None
        with torch.inference_mode():
            emission, _ = model(wave.to(device))
            emission = torch.log_softmax(emission, dim=-1).cpu()
        aligned, scores = forced_align(emission, torch.tensor([targets], dtype=torch.int32), blank=0)
        spans = merge_tokens(aligned[0], scores[0].exp())
    except Exception:
        return None
    if len(spans) != len(targets):
        return None
    frame = seconds / emission.shape[1]
    times: list[tuple[float, float] | None] = []
    cursor = 0
    for tokens in word_tokens:
        if not tokens:
            times.append(None)
            continue
        word_spans = spans[cursor:cursor + len(tokens)]
        cursor += len(tokens)
        times.append((word_spans[0].start * frame, word_spans[-1].end * frame))
    return _fill_gaps(times, seconds)


def _fill_gaps(times: list[tuple[float, float] | None], seconds: float) -> list[tuple[float, float]]:
    filled: list[tuple[float, float]] = []
    for index, item in enumerate(times):
        if item is not None:
            filled.append(item)
            continue
        before = filled[-1][1] if filled else 0.0
        after = next((t[0] for t in times[index + 1:] if t is not None), seconds)
        filled.append((before, max(before, after)))
    return filled


def proportional_word_timings(words: list[str], start: float, end: float) -> list[tuple[float, float]]:
    """Fallback: F5TTS paces speech by text length, so time ~ characters (plus one for the space)."""
    weights = [len(word) + 1 for word in words]
    total = sum(weights) or 1
    times, clock = [], start
    for weight in weights:
        step = (end - start) * weight / total
        times.append((clock, clock + step))
        clock += step
    return times


def cues_from_word_timings(cues: list[str], times: list[tuple[float, float]], slide_end: float) -> list[tuple[float, float, str]]:
    """Each cue starts at its first spoken word and stays up until the next cue starts (or the slide ends)."""
    entries: list[tuple[float, float, str]] = []
    position = 0
    for cue in cues:
        count = len(cue.split())
        span = times[position:position + count] or [times[-1]]
        position += count
        entries.append((span[0][0], span[-1][1], cue))
    result = []
    for index, (start, end, cue) in enumerate(entries):
        if index + 1 < len(entries):
            next_start = entries[index + 1][0]
            end = next_start if next_start - end < 1.0 else end + 0.3  # hold through short pauses
        else:
            end = min(slide_end, end + 0.5)
        result.append((start, max(end, start + 0.3), cue))
    return result


def sentence_split(text: str) -> list[str]:
    return [item.strip() for item in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if item.strip()]


TAIWAN = OpenCC("s2tw")  # script only: the phrase dictionary (s2twp) turns ML terms like 激活/擴展 into 啟用/擴充套件


def translate_sentences_zh(sentences: list[str], model: str, base_url: str, earlier: list[str] | None = None) -> list[str] | None:
    """Traditional Chinese for each English sentence (one Ollama call per slide); None if unusable.
    `earlier` holds already translated lines of the same talk, so each concept keeps one Chinese term."""
    if not sentences:
        return []
    numbered = json.dumps(sentences, ensure_ascii=False, indent=0)
    prompt = (
        "/no_think\nTranslate each English sentence of an academic talk into natural Traditional Chinese "
        "as used by researchers in Taiwan, with Taiwan terminology rather than mainland China terminology.\n"
        "Translate every ordinary English word. Keep in English ONLY "
        "proper names, dataset names, metrics and abbreviations.\n"
        "Do not add the English word in parentheses after a Chinese term.\n"
        'Return ONLY JSON: {"zh": [one translation per input sentence, same order, same count]}.\n'
        + ("Earlier lines of this talk; use the same Chinese term for each concept:\n" + "\n".join(earlier) + "\n" if earlier else "")
        + f"Sentences:\n{numbered}"
    )
    best, leaked = None, []
    for _ in range(2):  # one retry, naming the ordinary English words that leaked through
        retry_note = f"\nYour previous answer left these words untranslated; translate them: {', '.join(leaked)}" if leaked else ""
        try:
            raw = ollama_generate(prompt + retry_note, model=model, base_url=base_url, temperature=0.1, top_p=0.9)
            result = extract_json(raw).get("zh")
        except PipelineError:
            continue
        if not isinstance(result, list) or len(result) != len(sentences):
            continue
        best = [TAIWAN.convert(" ".join(str(item).split())) for item in result]
        leaked = sorted({word for item in best for word in leaked_english(item)})
        if not leaked:
            break
    return best


def prefetching_translator(translate: Callable[[list[str], list[str]], list[str] | None]):
    """(prefetch, lookup): prefetch(page_texts) fills a sentence cache (run it in a thread while TTS works);
    lookup(sentences) answers from the cache and only calls `translate` for sentences it has not seen."""
    cache: dict[str, str] = {}
    done: list[str] = []  # translations so far, passed on so terminology stays consistent

    def key(sentence: str) -> str:  # TTS text normalization changes hyphens and punctuation, not words
        return re.sub(r"[^a-z0-9]", "", sentence.lower())

    def prefetch(page_texts: list[str]) -> None:
        for text in page_texts:
            sentences = sentence_split(text)
            zh = translate(sentences, done[-20:]) if sentences else None
            if zh:
                cache.update(zip(map(key, sentences), zh))
                done.extend(zh)

    def lookup(sentences: list[str]) -> list[str] | None:
        if sentences and all(key(sentence) in cache for sentence in sentences):
            return [cache[key(sentence)] for sentence in sentences]
        return translate(sentences, done[-20:])

    return prefetch, lookup


def leaked_english(text: str) -> list[str]:
    """Ordinary lowercase English words left in a Chinese line (names and acronyms are capitalized)."""
    return re.findall(r"(?<![A-Za-z\-])[a-z]{3,}(?![A-Za-z\-\d])", text)


ZH_BREAKS = "，。、；：！？,;:"


def split_zh(text: str, weights: list[int]) -> list[str]:
    """Split a Chinese sentence into len(weights) pieces sized like the English cues.

    Cuts only at punctuation near the proportional point; when there is none, every cue shows the
    whole sentence (never a cut through a word like 推|論, never an empty line).
    """
    if len(weights) <= 1:
        return [text]
    clauses = [clause for clause in re.findall(f"[^{ZH_BREAKS}]+[{ZH_BREAKS}]*", text) if clause.strip()]
    if len(clauses) <= 1:
        return [text] * len(weights)
    # Each clause sits at a relative position (its midpoint); each cue covers a relative span.
    positions, offset = [], 0
    for clause in clauses:
        positions.append((offset + len(clause) / 2) / len(text))
        offset += len(clause)
    total = sum(weights) or 1
    bounds, consumed = [], 0
    for weight in weights:
        bounds.append((consumed / total, (consumed + weight) / total))
        consumed += weight
    pieces, last = [], 0
    for low, high in bounds:
        inside = [i for i, position in enumerate(positions) if low <= position < high or (high == 1 and position == 1)]
        if inside:
            last = inside[-1]
            pieces.append("".join(clauses[i] for i in inside).strip())
        else:
            pieces.append(clauses[last].strip())  # keep showing the clause still being spoken
    return pieces


def group_timings(times: list[tuple[float, float]], counts: list[int]) -> list[tuple[float, float]]:
    """Merge spoken-word timings into displayed-word timings; counts[i] spoken words make displayed word i."""
    grouped, index = [], 0
    for count in counts:
        if count:
            grouped.append((times[index][0], times[index + count - 1][1]))
            index += count
        else:  # a bare dash is not spoken
            at = grouped[-1][1] if grouped else times[0][0]
            grouped.append((at, at))
    return grouped


def build_srt_from_speech_manifest(
    manifest_path: Path,
    audio_dir: Path,
    srt_path: Path,
    translate: Callable[[list[str]], list[str] | None] | None = None,
) -> bool:
    """Subtitles timed by forced alignment. With `translate`, each cue gets a Chinese line above the English."""
    if not manifest_path.exists():
        return False
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    slides = manifest.get("slides")
    if not isinstance(slides, list) or not slides:
        return False

    entries = []
    current = 0.0
    for slide_idx, slide in enumerate(slides):
        wav = audio_dir / f"{slide_idx}.wav"
        slide_duration = ffprobe_duration(wav)
        chunks = [chunk for chunk in slide.get("chunks", []) if str(chunk.get("text") or "").strip()]
        # One chunk per slide (the normal F5 path): align the whole wav, timings come from the real audio.
        times = None
        if len(chunks) == 1:
            spoken = str(chunks[0]["text"]).split()
            times = word_timings(wav, spoken)
            counts = chunks[0].get("spoken_counts")
            if chunks[0].get("display") and counts and times and len(times) == len(spoken) == sum(counts):
                times = group_timings(times, counts)  # show "39.6%", timed over "39 point six percent"
                chunks = [{**chunks[0], "text": chunks[0]["display"]}]
        for chunk in chunks:
            text = str(chunk["text"]).strip()
            sentences = sentence_split(text)
            # Cues never cross a sentence, so each cue knows its sentence (for the Chinese line).
            per_sentence = [split_subtitle_cues(sentence, max_words=12 if translate else 14, max_chars=70 if translate else 84) for sentence in sentences]
            cues = [cue for group in per_sentence for cue in group]
            if not cues:
                continue
            words = text.split()
            if times is None or len(times) != len(words):
                chunk_start = float(chunk.get("start", 0.0))
                chunk_end = min(slide_duration, max(chunk_start + 0.4, float(chunk.get("end", 0.0))))
                times = proportional_word_timings(words, chunk_start, chunk_end)
            lines = cues
            zh = translate(sentences) if translate else None
            if zh:
                lines = []
                for group, zh_sentence in zip(per_sentence, zh):
                    pieces = split_zh(zh_sentence, [len(cue.split()) for cue in group])
                    lines.extend(f"{piece}\n{cue.replace(chr(10), ' ')}" for piece, cue in zip(pieces, group))
            for (start, end, _), line in zip(cues_from_word_timings(cues, times, slide_duration), lines):
                entries.append((len(entries) + 1, current + start, current + end, line))
            times = None
        current += slide_duration

    write_srt_entries(entries, srt_path)
    return bool(entries)


def build_srt_from_audio_transcript(audio_dir: Path, srt_path: Path, transcript_path: Path) -> bool:
    files = numeric_wav_files(audio_dir)
    if not files:
        return False
    try:
        import torch
        import whisperx
    except Exception:
        return False

    device = "cuda" if torch.cuda.is_available() else "cpu"
    compute_type = "float16" if device == "cuda" else "int8"
    try:
        model = whisperx.load_model("large-v2", device=device, compute_type=compute_type)
    except Exception:
        return False

    entries: list[tuple[int, float, float, str]] = []
    transcript_slides: list[dict[str, Any]] = []
    entry_idx = 1
    current = 0.0
    align_cache: dict[str, tuple[Any, Any]] = {}
    for slide_idx, wav_path in enumerate(files):
        slide_duration = ffprobe_duration(wav_path)
        slide_entries: list[tuple[float, float, str]] = []
        try:
            result = model.transcribe(str(wav_path), language="en")
            language = result.get("language", "en")
            segments = result.get("segments", [])
            if language not in align_cache:
                align_cache[language] = whisperx.load_align_model(language_code=language, device=device)
            model_a, metadata = align_cache[language]
            aligned = whisperx.align(segments, model_a, metadata, str(wav_path), device)
            segments = aligned.get("segments", segments)
        except Exception:
            current += slide_duration
            continue

        slide_segments = []
        for segment in segments:
            text = re.sub(r"\s+", " ", str(segment.get("text") or "")).strip()
            if not text:
                continue
            start = current + max(0.0, float(segment.get("start", 0.0)))
            end = current + min(slide_duration, max(float(segment.get("end", 0.0)), float(segment.get("start", 0.0)) + 0.5))
            end = min(current + slide_duration, max(start + 0.5, end))
            cues = split_subtitle_cues(text, max_words=18, max_chars=116)
            if not cues:
                continue
            cue_duration = max(0.5, (end - start) / len(cues))
            for cue_idx, cue in enumerate(cues):
                cue_start = start + cue_idx * cue_duration
                cue_end = min(end, cue_start + cue_duration)
                slide_entries.append((cue_start, cue_end, cue))
            slide_segments.append({"text": text, "start": round(start - current, 3), "end": round(end - current, 3)})
        for local_idx, (start, end, cue) in enumerate(slide_entries):
            if local_idx == 0:
                start = current + 0.05
            if local_idx + 1 < len(slide_entries):
                end = max(end, slide_entries[local_idx + 1][0])
            else:
                end = max(end, current + slide_duration - 0.05)
            entries.append((entry_idx, start, min(current + slide_duration, end), cue))
            entry_idx += 1
        transcript_slides.append({"slide_index": slide_idx, "audio_file": str(wav_path), "segments": slide_segments})
        current += slide_duration

    if not entries:
        return False
    write_srt_entries(entries, srt_path)
    write_json(
        transcript_path,
        {
            "source": "whisperx_asr",
            "device": device,
            "audio_dir": str(audio_dir),
            "slides": transcript_slides,
        },
    )
    return True


def write_srt_entries(entries: list[tuple[int, float, float, str]], srt_path: Path) -> None:
    def fmt(seconds: float) -> str:
        ms = int(round(seconds * 1000))
        h, rem = divmod(ms, 3600_000)
        m, rem = divmod(rem, 60_000)
        s, ms = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    content = []
    for idx, start, end, text in entries:
        content.extend([str(idx), f"{fmt(start)} --> {fmt(end)}", text, ""])
    srt_path.write_text("\n".join(content), encoding="utf-8")


def build_srt_from_script(script_path: Path, audio_dir: Path, srt_path: Path) -> None:
    pages = [p.strip() for p in script_path.read_text(encoding="utf-8").split("###") if p.strip()]
    current = 0.0
    entries = []
    entry_idx = 1
    for slide_idx, page in enumerate(pages):
        wav = audio_dir / f"{slide_idx}.wav"
        duration = ffprobe_duration(wav)
        slide_end = current + duration
        text_parts = []
        for line in page.splitlines():
            if "|" in line:
                text_parts.append(line.split("|", 1)[0].strip())
        text = " ".join(text_parts).strip()
        captions = compact_slide_captions(text)
        if captions:
            visible_start = current + min(0.2, duration * 0.03)
            visible_end = slide_end - min(0.2, duration * 0.03)
            visible_duration = max(0.5, visible_end - visible_start)
            segment = visible_duration / len(captions)
            for cue_idx, caption in enumerate(captions):
                start = visible_start + cue_idx * segment
                end = visible_start + (cue_idx + 1) * segment
                entries.append((entry_idx, start, min(slide_end, end), caption))
                entry_idx += 1
        current = slide_end

    write_srt_entries(entries, srt_path)


def build_page_clips(result_dir: Path, slide_count: int) -> Path:
    list_path = result_dir / "concat_list.txt"
    list_path.write_text("", encoding="ascii")
    for slide_idx in range(1, slide_count + 1):
        slide_path = result_dir / "slide_imgs" / f"{slide_idx}.png"
        audio_path = result_dir / "audio" / f"{slide_idx - 1}.wav"
        out_path = result_dir / f"page_{slide_idx:03d}.mp4"
        duration = ffprobe_duration(audio_path)
        run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-loop",
                "1",
                "-t",
                f"{duration:.3f}",
                "-i",
                str(slide_path),
                "-i",
                str(audio_path),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-vf",
                "scale=1280:720,setsar=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "30",
                "-preset",
                "fast",
                "-crf",
                "23",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-shortest",
                str(out_path),
            ],
            timeout=180,
        )
        with list_path.open("a", encoding="ascii") as handle:
            handle.write(f"file '{out_path.as_posix()}'\n")

    merged = result_dir / "1_merage.mp4"
    run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "30",
            "-preset",
            "fast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(merged),
        ],
        timeout=300,
    )
    return merged


def burn_subtitles(video_in: Path, srt_path: Path, video_out: Path) -> None:
    style = (
        # JhengHei covers Chinese and Latin; a 40%-black box keeps lines readable over slide content.
        "FontName=Microsoft JhengHei,FontSize=12,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H66000000,BackColour=&H66000000,"
        "BorderStyle=3,Outline=2,Shadow=0,Alignment=2,"
        "MarginL=24,MarginR=24,MarginV=10"
    )
    sub_path = srt_path.resolve().as_posix().replace(":", "\\:").replace("'", "\\'")
    run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "warning",
            "-i",
            str(video_in),
            "-vf",
            f"subtitles='{sub_path}':force_style='{style}'",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "fast",
            "-crf",
            "23",
            "-c:a",
            "copy",
            str(video_out),
        ],
        timeout=300,
    )
