"""Paper-to-video pipeline entrypoint: MinerU OCR, Ollama planning, Beamer, F5TTS, ffmpeg.

Stage code lives in pipeline_utils, ocr_assets, deck_plan, slides and media.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pacing import build_pacing_plan
from avatar_renderer import compose_avatar_overlay, discover_avatar_image
from cursor_overlay import render_cursor_overlay_timeline
from cursor_router import build_cursor_timeline
from cursor_grounding import build_grounded_cursor
from speech_synth import synthesize_slide_audio
from pptx_export import build_pptx
from visual_audit import audit_assets, choose_figures, review_and_repair
from pipeline_utils import (  # noqa: F401  re-exported for src.real_pipeline.* entrypoints and tests
    PipelineError,
    run,
    clean_dir,
    read_text,
    write_json,
    emit_event,
    ffprobe_duration,
    sanitize_reference_text,
    is_contaminated_reference_text,
    write_fallback_reference_audio,
    ensure_reference_audio,
    find_f5_reference_audio,
    resolve_reference_voice,
    ensure_ollama_model,
    ollama_generate,
    extract_json,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    F5_BASIC_REF_TEXT,
    FALLBACK_REF_TEXT,
)
from ocr_assets import (  # noqa: F401  re-exported for src.real_pipeline.* entrypoints and tests
    run_mineru,
    plain_text,
    UNICODE_LATEX_MAP,
    normalize_latex_text,
    audit_asset_caption,
    _asset_tokens,
    _slide_allows_equation,
    _generic_or_bad_caption,
    _looks_like_noise_asset,
    is_usable_ocr_asset,
    _contains_terms,
    score_visual_asset,
    visual_asset_display_kind,
    build_ocr_assets,
    select_visual_asset,
    assign_visual_assets,
)
from deck_plan import (  # noqa: F401  re-exported for src.real_pipeline.* entrypoints and tests
    LONG_DECK_MIN_CONTENT_SLIDES,
    plan_long_deck,
    rebalance_slide_counts,
    split_markdown_sections,
    compact_markdown,
    build_deck_prompt,
    target_content_slide_count,
    target_speaker_words,
    word_count,
    trim_speaker_text,
    activity_phrase,
    focus_phrase,
    natural_followup_sentences,
    teaching_context_sentences,
    sanitize_narration_mode_text,
    expand_speaker_text,
    validate_plan,
)
from slides import (  # noqa: F401  re-exported for src.real_pipeline.* entrypoints and tests
    tex_escape,
    latex_image_path,
    write_beamer,
    compile_beamer,
    render_slide_images,
    overflowing_pages,
    write_script,
)
from media import (  # noqa: F401  re-exported for src.real_pipeline.* entrypoints and tests
    numeric_wav_files,
    atempo_filter,
    condition_audio_files,
    normalize_audio_total_duration,
    split_subtitle_cues,
    compact_slide_captions,
    compact_slide_caption,
    format_subtitle_cue,
    build_srt_from_speech_manifest,
    build_srt_from_audio_transcript,
    write_srt_entries,
    build_srt_from_script,
    translate_sentences_zh,
    prefetching_translator,
    build_page_clips,
    burn_subtitles,
)


def run_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    start = time.time()
    result_dir = Path(args.result_dir).resolve()
    result_dir.mkdir(parents=True, exist_ok=True)
    (result_dir / "latex_proj").mkdir(parents=True, exist_ok=True)

    pdf_path = Path(args.paper_pdf).resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(pdf_path)

    ensure_ollama_model(args.model, args.ollama_url)

    metadata: dict[str, Any] = {
        "mode": "real",
        "model": args.model,
        "ollama_url": args.ollama_url,
        "paper_pdf": str(pdf_path),
        "steps": {},
    }

    t = time.time()
    emit_event("start", "mineru_ocr", "MinerU OCR started.", {"pdf": str(pdf_path)})
    md_path, content_json = run_mineru(pdf_path, result_dir / "mineru", method=args.mineru_method)
    markdown = read_text(md_path)
    ocr_assets = build_ocr_assets(content_json, result_dir / "latex_proj", result_dir / "ocr_assets.json", pdf_path=pdf_path)
    pacing_plan = build_pacing_plan(args.desired_minutes, args.target_slides)
    write_json(result_dir / "agentic_pacing.json", pacing_plan)
    metadata["agentic_pacing"] = pacing_plan
    metadata["steps"]["mineru_ocr"] = {
        "seconds": round(time.time() - t, 3),
        "markdown": str(md_path),
        "content_json": str(content_json),
        "assets": len(ocr_assets),
    }
    emit_event("done", "mineru_ocr", "MinerU OCR completed.", metadata["steps"]["mineru_ocr"])

    t = time.time()
    emit_event("start", "ollama_plan", "Ollama slide planning started.", {"model": args.model, "pacing": pacing_plan})
    if int(pacing_plan["content_slides"]) >= LONG_DECK_MIN_CONTENT_SLIDES:
        raw_json, raw_plan = plan_long_deck(
            markdown,
            args.goal_prompt,
            args.desired_minutes,
            pacing_plan,
            generate=lambda prompt: ollama_generate(
                prompt,
                model=args.model,
                base_url=args.ollama_url,
                temperature=args.temperature,
                top_p=args.top_p,
                num_ctx=16384,
            ),
            narration_mode=args.narration_mode,
        )
    else:
        prompt = build_deck_prompt(markdown, args.goal_prompt, args.desired_minutes, pacing_plan)
        raw_plan = ollama_generate(
            prompt,
            model=args.model,
            base_url=args.ollama_url,
            temperature=args.temperature,
            top_p=args.top_p,
        )
        raw_json = extract_json(raw_plan)
    plan = validate_plan(raw_json, args.desired_minutes, pacing_plan, narration_mode=args.narration_mode)
    write_json(result_dir / "plan.json", plan)
    (result_dir / "ollama_plan_raw.txt").write_text(raw_plan, encoding="utf-8")
    metadata["steps"]["ollama_plan"] = {"seconds": round(time.time() - t, 3), "slides": len(plan["slides"]) + 1}
    emit_event("done", "ollama_plan", "Ollama slide planning completed.", metadata["steps"]["ollama_plan"])

    t = time.time()
    emit_event("start", "beamer", "Beamer rendering started.", {})
    tex_path = result_dir / "latex_proj" / "slides.tex"
    vision_model = args.vision_model or args.model
    rounds = max(0, args.visual_audit_rounds)
    if rounds:
        emit_event("start", "visual_audit", "Vision model is checking OCR crops.", {"model": vision_model})
        before = len(ocr_assets)
        ocr_assets = audit_assets(ocr_assets, vision_model, args.ollama_url, result_dir / "visual_audit_assets.json")
        emit_event("done", "visual_audit", f"Kept {len(ocr_assets)} of {before} OCR assets.", {})
        chosen = choose_figures(plan["slides"], ocr_assets, args.model, args.ollama_url)
        if chosen is not None:
            for index, slide in enumerate(plan["slides"]):
                slide["figure"] = chosen[index]
        emit_event("info", "visual_audit", "Figure assignment.", {"by": "llm" if chosen is not None else "keyword_scorer"})
    banned: dict[int, set[str]] = {}
    approved: dict[int, str] = {}
    audit_rounds: list[dict[str, Any]] = []
    first_content_page = 3 if plan.get("one_sentence_summary") else 2  # title + optional roadmap
    for round_index in range(rounds + 1):
        assigned = write_beamer(plan, tex_path, ocr_assets=ocr_assets, banned=banned)
        pdf_out = compile_beamer(tex_path)
        slide_count = render_slide_images(pdf_out, result_dir / "slide_imgs")
        if round_index == rounds:
            break
        repairs = review_and_repair(
            plan, assigned, result_dir / "slide_imgs", first_content_page, banned, approved, vision_model, args.ollama_url,
            final=round_index == rounds - 1, overflow=overflowing_pages(pdf_out),
        )
        audit_rounds.append({"round": round_index + 1, "repairs": repairs})
        emit_event("info", "visual_audit", f"Audit round {round_index + 1}: {len(repairs)} slide repairs.", {"repairs": repairs})
        if not repairs:
            break
    if rounds:
        write_json(result_dir / "visual_audit.json", audit_rounds)
        write_json(result_dir / "plan.json", plan)
    pptx_path = result_dir / "slides.pptx"
    try:  # editable deck with the same slides, narration as notes, all paper figures/tables and references
        pptx_summary = build_pptx(plan, assigned, ocr_assets, markdown, pptx_path)
    except Exception as exc:  # noqa: BLE001  the PPTX is an extra; its failure must not cost the video
        pptx_summary = {"error": str(exc)[:300]}
        emit_event("info", "beamer", f"PPTX export failed: {exc}", {})
    metadata["steps"]["beamer"] = {
        "seconds": round(time.time() - t, 3),
        "slides_pdf": str(pdf_out),
        "slides_pptx": pptx_summary,
        "slide_count": slide_count,
        "visual_audit_rounds": len(audit_rounds),
        "visual_repairs": sum(len(item["repairs"]) for item in audit_rounds),
    }
    emit_event("done", "beamer", "Beamer rendering completed.", metadata["steps"]["beamer"])

    t = time.time()
    emit_event("start", "script", "Narration script generation started.", {})
    script_path = result_dir / "subtitle_w_cursor.txt"
    write_script(plan, script_path)
    metadata["steps"]["script"] = {"seconds": round(time.time() - t, 3), "script": str(script_path)}
    emit_event("done", "script", "Narration script generation completed.", metadata["steps"]["script"])

    # Subtitle translation runs on Ollama while F5TTS synthesizes (the text model stays loaded anyway).
    translate, translation_thread = None, None
    if getattr(args, "subtitle_language", "bilingual") == "bilingual":
        prefetch, translate = prefetching_translator(lambda s, earlier: translate_sentences_zh(s, args.model, args.ollama_url, earlier))
        pages = [" ".join(line.rsplit(" | ", 1)[0] for line in page.splitlines())
                 for page in script_path.read_text(encoding="utf-8").split("\n###\n")]
        translation_thread = threading.Thread(target=prefetch, args=(pages,), daemon=True)
        translation_thread.start()

    t = time.time()
    emit_event("start", "tts", "F5TTS synthesis started.", {"engine": "F5TTS"})
    audio_dir = result_dir / "audio"
    clean_dir(audio_dir)
    ref_audio_path, ref_text = resolve_reference_voice(args.ref_audio, args.ref_text, result_dir)
    if str(ref_audio_path) != args.ref_audio:
        emit_event("info", "tts", "Reference audio missing; using fallback reference voice.", {"ref_audio": str(ref_audio_path)})
    synthesize_slide_audio(
        model_type="f5",
        script_path=str(script_path),
        speech_save_dir=str(audio_dir),
        ref_audio=str(ref_audio_path),
        ref_text=ref_text,
    )
    audio_conditioning = condition_audio_files(audio_dir)
    duration_fit = normalize_audio_total_duration(audio_dir, args.desired_minutes)
    metadata["steps"]["tts"] = {
        "seconds": round(time.time() - t, 3),
        "audio_files": len(list(audio_dir.glob("*.wav"))),
        "speech_manifest": str(audio_dir / "speech_manifest.json"),
        "agentic_pacing": str(result_dir / "agentic_pacing.json"),
        "audio_conditioning": audio_conditioning,
        "duration_fit": duration_fit,
    }
    emit_event("done", "tts", "F5TTS synthesis completed.", metadata["steps"]["tts"])

    t = time.time()
    emit_event("start", "cursor", "Cursor grounding started.", {})
    cursor_path = result_dir / "cursor.json"
    try:  # follow the narration: each sentence points at the slide line or figure it talks about
        cursor_mode = "grounded"
        build_grounded_cursor(pdf_out, audio_dir / "speech_manifest.json", audio_dir, cursor_path)
    except Exception as exc:  # noqa: BLE001  fixed-position heuristic still gives a usable video
        cursor_mode = "heuristic"
        emit_event("info", "cursor", "Grounded cursor failed; using fixed positions.", {"error": str(exc)[:300]})
        build_cursor_timeline(
            script_path=str(script_path),
            slide_img_dir=str(result_dir / "slide_imgs"),
            slide_audio_dir=str(audio_dir),
            cursor_save_path=str(cursor_path),
            gpu_list=[0],
        )
    metadata["steps"]["cursor"] = {"seconds": round(time.time() - t, 3), "cursor": str(cursor_path), "mode": cursor_mode}
    emit_event("done", "cursor", "Cursor grounding completed.", metadata["steps"]["cursor"])

    t = time.time()
    emit_event("start", "video", "Video composition started.", {})
    srt_path = result_dir / "subtitles.srt"
    transcript_path = result_dir / "audio_transcript.json"
    # The narration text is known, so forced alignment of it (speech manifest) beats re-transcribing with ASR.
    subtitle_source = "speech_manifest"
    if translation_thread:
        translation_thread.join()
    if not build_srt_from_speech_manifest(audio_dir / "speech_manifest.json", audio_dir, srt_path, translate=translate):
        subtitle_source = "asr"
        if not build_srt_from_audio_transcript(audio_dir, srt_path, transcript_path):
            subtitle_source = "script"
            build_srt_from_script(script_path, audio_dir, srt_path)
    merged = build_page_clips(result_dir, slide_count)
    with_cursor = result_dir / "2_merage.mp4"
    try:
        render_cursor_overlay_timeline(
            video_path=str(merged),
            out_video_path=str(with_cursor),
            json_path=str(cursor_path),
            transition_duration=0.1,
            cursor_size=14,
        )
    except UnicodeEncodeError:
        if not with_cursor.exists():
            raise
    base_final_video = result_dir / "3_merage.mp4"
    burn_subtitles(with_cursor, srt_path, base_final_video)
    final_video = base_final_video
    avatar_result: dict[str, object] = {}
    if args.avatar_mode and args.avatar_mode != "none":
        avatar_video = result_dir / "avatar_video.mp4"
        avatar_result = compose_avatar_overlay(
            base_final_video,
            avatar_video,
            avatar_image=args.avatar_image or discover_avatar_image(),
            position=args.avatar_position,
        )
        final_video = avatar_video
    duration = ffprobe_duration(final_video)
    metadata["steps"]["video"] = {
        "seconds": round(time.time() - t, 3),
        "final_video": str(final_video),
        "base_video": str(base_final_video),
        "duration": round(duration, 3),
        "subtitle_source": subtitle_source,
        "avatar": avatar_result,
    }
    emit_event("done", "video", "Video composition completed.", metadata["steps"]["video"])

    metadata["total_seconds"] = round(time.time() - start, 3)
    metadata["artifacts"] = {
        "ocr_markdown": str(md_path),
        "ocr_assets": str(result_dir / "ocr_assets.json"),
        "plan_json": str(result_dir / "plan.json"),
        "slides_tex": str(tex_path),
        "slides_pdf": str(pdf_out),
        "slides_pptx": str(pptx_path) if pptx_path.exists() else "",
        "script": str(script_path),
        "speech_manifest": str(audio_dir / "speech_manifest.json"),
        "audio_transcript": str(transcript_path) if transcript_path.exists() else "",
        "agentic_pacing": str(result_dir / "agentic_pacing.json"),
        "cursor": str(cursor_path),
        "subtitles": str(srt_path),
        "video": str(final_video),
        "base_video": str(base_final_video),
    }
    write_json(result_dir / "sat.json", metadata)
    write_json(result_dir / "token.json", {"model": args.model, "mode": "ollama_api"})
    emit_event("done", "pipeline", "Pipeline completed.", metadata["artifacts"])
    return metadata


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Real paper-to-video pipeline using MinerU, Ollama, Beamer, F5TTS, and ffmpeg.")
    parser.add_argument("--paper_pdf", required=True)
    parser.add_argument("--result_dir", required=True)
    parser.add_argument("--goal_prompt", default="Create a rigorous academic video presentation from this paper.")
    parser.add_argument("--desired_minutes", type=int, default=6)
    parser.add_argument("--target_slides", type=int, default=None)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--ollama_url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--top_p", type=float, default=0.9)
    parser.add_argument("--mineru_method", default="ocr", choices=["ocr", "txt", "auto"])
    parser.add_argument("--narration_mode", default="paper", choices=["paper", "course"])
    parser.add_argument("--ref_audio", default=str(ROOT / "assets" / "demo" / "reference.wav"))
    parser.add_argument("--ref_text", default=None)
    parser.add_argument("--visual_audit_rounds", type=int, default=3, help="Vision-model slide review/repair rounds; 0 disables.")
    parser.add_argument("--subtitle_language", default="bilingual", choices=["en", "bilingual"],
                        help="bilingual adds a Traditional Chinese line (Ollama translation) above each English cue.")
    parser.add_argument("--vision_model", default="", help="Ollama vision model for the audit; defaults to --model.")
    parser.add_argument("--avatar_mode", default="none", choices=["none", "presenter_card"])
    parser.add_argument("--avatar_image", default="")
    parser.add_argument("--avatar_position", default="bottom_right", choices=["bottom_right", "bottom_left"])
    return parser.parse_args()


def main() -> None:
    metadata = run_pipeline(parse_args())
    print(json.dumps(metadata, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
