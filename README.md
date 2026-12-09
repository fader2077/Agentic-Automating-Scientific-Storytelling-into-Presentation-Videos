# Agentic Automating Scientific Storytelling into Presentation Videos

A local control room with two supported modes:

1. Single PDF scientific-paper-to-video generation.
2. Multi-source AIMOOC course-package generation.

The single-PDF pipeline uses MinerU OCR, local Ollama planning, Beamer slides, F5TTS narration, cursor grounding, subtitles, and ffmpeg MP4 composition. The AIMOOC pipeline keeps those capabilities available as lesson-level renderers while adding source manifests, course specs, course plans, lesson artifacts, feedback versions, avatar manifests, SQLite project state, and a React/Tailwind course-builder UI.

## Features

- Upload paper PDFs from the browser.
- Queue real jobs and inspect job state, task history, and event replay.
- Select local Ollama text and vision models from a dropdown populated from `http://127.0.0.1:11434/api/tags`.
- Configure temperature, top-p, max tokens, system prompt, and local Ollama URL.
- Choose slide style templates with visual previews: Clean Academic, Dense Methods, Visual Results, and Teaching Walkthrough.
- Run MinerU OCR and expose extracted figures, tables, charts, code blocks, and formulas in the UI.
- Generate Beamer slides with OCR-grounded visual assets.
- Export an editable `slides.pptx`: the same slides as native text, narration as speaker notes, an appendix with every figure and table the paper yields, and the paper's reference list.
- Generate slide narration, subtitles, cursor paths, per-slide speech, and final MP4.
- Inspect every tool stage used by the runtime.
- Use `/aimooc` for multi-source course building with React, Tailwind CSS, SQLite project history, feedback revisions, and avatar-mode selection.
- Switch between the original single-PDF video generator and the multi-source AIMOOC builder from `http://127.0.0.1:8008`.
- Add a presenter-card avatar overlay to the final single-PDF MP4 and to AIMOOC lesson videos. The default local avatar lookup path is `web/avatar/kafka.jpg`.
- Generate a real AIMOOC teaching video directly from multiple selected PDF sources. The system merges selected PDFs into `source_bundle.pdf`, runs the real OCR-to-video pipeline, then attaches the resulting `video.mp4` and avatar-integrated `avatar_video.mp4` to lesson artifacts.
- Review the generated multi-source course video directly in the `/aimooc` Active Package panel, including base MP4, slides, subtitles, script, `sat.json`, and run log links.

## Pipeline

`src/real_pipeline.py` runs one sequential pipeline; each stage feeds the next:

```text
MinerU OCR (ocr_assets.py) -> pacing (pacing.py) -> slide plan with Ollama (deck_plan.py)
  -> Beamer slides + vision audit (slides.py, visual_audit.py) -> F5TTS narration (speech_synth.py)
  -> forced-aligned subtitles and translation (media.py) -> grounded cursor (cursor_grounding.py) -> ffmpeg MP4
```

The web UI shows these stages live as a flow diagram. There is no agent framework: the only model calls are the Ollama
planning/review/translation prompts and the vision audit, and the stages always run in this order.

## Tools

The runtime tool registry lives in `src/tools/manifest.json`. Current tools include PDF manifest reading, MinerU OCR routing, OCR asset normalization, section planning, Ollama dispatch, Beamer writing, figure grounding, subtitle alignment, F5TTS queueing, cursor routing, slide rendering, ffmpeg packaging, and MP4 verification.

AIMOOC tools add batch source manifests, course spec writing, course planning, lesson packaging, feedback mapping, revision packaging, avatar direction, and avatar rendering.

## AIMOOC Course Packages

The multi-source pipeline writes:

```text
result/aimooc_projects/<project_id>/
  source_manifest.json
  course_spec.json
  course_plan.json
  avatar_config.json
  course_package_manifest.json
  course_video_manifest.json
  generated_course_video/
    3_merage.mp4
    sat.json
    latex_proj/slides.pdf
    slides.pptx
  module_01_lesson_01/
    slides.json
    script.json
    quiz.json
    lesson_manifest.json
    video.mp4
    avatar_video.mp4
    avatar_manifest.json
  feedback_rounds/
  versions/
    v001_initial/
```

Source roles are `primary`, `reference`, `prerequisite`, `assignment`, and `reading`. Each source also has priority, title, and notes. Feedback revisions create new version directories instead of overwriting the base package.

When `render_videos=true`, the AIMOOC API has two paths:

1. If `lesson_video_task_id` is supplied, it reuses that completed single-PDF task video as the lesson video source.
2. If `lesson_video_task_id` is empty, it merges all selected PDF sources into `source_bundle.pdf` and runs `src/real_pipeline.py` on that multi-source bundle.

The lesson package then writes both `video.mp4` and `avatar_video.mp4`, plus an `avatar_manifest.json` that records the source video, avatar image, backend, and position. The full course-level render metadata is stored in `course_video_manifest.json`.

The `/aimooc` page exposes this course-level render in the Active Package panel. If `render_videos=true` and the completed-task selector is empty, the UI is not only packaging lesson JSON; it runs the multi-source PDF video path and returns clickable/previewable video artifacts.

## Avatar and Talking-Head Integration

The avatar layer follows Paper2Video's module separation: slides, subtitles, speech, cursor, and base video are rendered first; presenter media is added after that merge step. Paper2Video's public README describes the full path as LaTeX paper sources plus reference image/audio, then Slides -> Subtitles -> Speech -> Cursor -> Talking Head -> Merge, with Hallo2 as the documented talking-head backend.

This repository supports:

- `presenter_card`: stable local overlay using `web/avatar/kafka.jpg`.
- `talking_head`: optional external hook. Set `AIMOOC_TALKING_HEAD_CMD` or `AvatarConfig.talking_head_command` with placeholders `{source_video}`, `{output_video}`, `{ref_image}`, `{ref_audio}`, and `{lesson_dir}`. If the hook is not configured, the renderer falls back to `presenter_card` and records the fallback reason in `avatar_manifest.json`.

## Runtime Controls

`Runtime Controls` are count budgets used by the web monitor for visible stage progress. Raising a count keeps that stage open longer in the monitor and task replay. It does not force real OCR, Ollama, TTS, LaTeX, or ffmpeg to take that exact amount of time. Real runtime depends on GPU, document length, model speed, OCR complexity, and speech duration.

The requested `Target length (minutes)` controls desired talk length and slide budget. The planner currently maps this to a bounded academic deck size, then the narration stage expands or trims speaker text. Actual final video length may still differ because F5TTS speech speed and slide count determine the final MP4 duration.

## OCR Visual Grounding

`src/real_pipeline.py` builds an OCR asset manifest from MinerU content JSON, then scores figures, tables, charts, and formulas against each slide before Beamer rendering. The scorer prefers result tables/charts for experiment slides, method/framework figures for system slides, and only allows formulas on formula-oriented slides. Generic OCR fragments, equations without slide matches, logos, watermarks, headers, footers, notation lists, missing images, and low-information captions are filtered before selection.

Visual labels are inferred from captions as well as MinerU asset type, so a table misclassified as a chart is still rendered as `OCR Table`. If the model under-produces slides, the normalizer adds natural discussion/takeaway slides instead of placeholder evidence text. Script expansion also rewrites terse bullet fragments into more natural narration clauses before TTS.

## Runtime Layout

- `web/app.py`: FastAPI control room, queue, task state, artifacts, settings, and web routes.
- `web/static/`: browser UI for upload, settings, model/style selectors, history, replay, tools, OCR assets, and output preview.
- `web/test_api.py`: backend and API smoke tests.
- `src/real_pipeline.py`: real OCR-to-video pipeline entrypoint (`run_pipeline`, CLI). Re-exports the stage functions below so `src.real_pipeline.*` entrypoints keep working.
- `src/pipeline_utils.py`: subprocess/JSON/event helpers, reference-voice resolution, Ollama client.
- `src/ocr_assets.py`: MinerU OCR, OCR asset manifest, visual asset scoring and selection. Figures and tables are re-cropped from the original PDF at about 288 dpi using MinerU's boxes, after removing any image repeated on half the pages (watermarks, logos). MinerU output is cached in `result/.mineru_cache/` by PDF hash, so re-running the same paper skips OCR.
- `src/deck_plan.py`: deck prompt, slide/word budgets, narration expansion, plan validation. After long decks are written part by part, the model reviews the whole deck once and any slide that only recaps, links or previews other slides is rewritten from its part's source.
- `src/pptx_export.py`: editable PowerPoint export (python-pptx). Re-export a finished job with `python src/pptx_export.py result/web_jobs/<id>`.
- `src/slides.py`: Beamer writing/compilation, slide images, script file. Academic Metropolis theme (navy/orange, Fira Sans, section name in the footer); figures carry only the paper's own caption. Wide tables switch to a stacked layout (two bullets, table across the slide). The bottom 15% of every slide is kept free for the burned-in subtitles. Simple inline math such as `$s_{i,l,k}$` is kept as math.
- `src/visual_audit.py`: the local vision model (`--vision_model`, default `--model`) drops watermark/logo/blank OCR crops, the text model assigns at most one figure per slide, then rendered slides are reviewed at 720p and repaired (swap or remove a wrong figure, stacked layout, smaller text, drop a bullet) for up to `--visual_audit_rounds` rounds (default 3, `0` disables). Text overflow into the footline is also measured from the PDF itself, so text-only slides are checked without the vision model. Slides are rendered at exactly 1280x720, the video size, so cursor coordinates match the video. Results: `visual_audit_assets.json`, `visual_audit.json`.
- `src/media.py`: audio timing, subtitles (SRT), page clips, subtitle burn-in. Subtitles are timed by forced alignment of the known narration to the audio (torchaudio wav2vec2), so a cue appears when its first word is spoken. `--subtitle_language bilingual` (default) adds a Traditional Chinese line, translated per slide by the Ollama model and split at Chinese punctuation to follow the English cues. Translation runs while F5TTS synthesizes; OpenCC `s2tw` normalizes the script, and lines with leftover ordinary English words are re-translated once.
- `src/cursor_grounding.py`: the cursor follows the narration. Each sentence is matched to the slide line or figure it shares the most words with (positions read from the Beamer PDF) and the cursor moves there when the sentence starts.
- `src/aimooc_pipeline.py`: multi-source AIMOOC package builder and lesson video packager.
- `src/avatar_renderer.py`: presenter-card avatar overlay and lesson avatar manifest writer.
- `src/cursor_router.py`: deterministic cursor route generation through `build_cursor_timeline`.
- `src/cursor_overlay.py`: cursor overlay rendering through `render_cursor_overlay_timeline`.
- `src/speech_synth.py`: F5TTS per-slide speech generation through `synthesize_slide_audio`.
- `src/pacing.py`: slide count and per-slide word budget for the requested talk length.
- `src/tools/manifest.json`: runtime tool registry.

Runtime/generated data is ignored by git:

- `result/`
- `web/data/uploads/`
- `web/data/tasks/`
- `web/server*.log`
- local voice samples under `assets/demo/`

## Requirements

Install these on the local machine:

- Python 3.12
- CUDA-capable PyTorch for GPU OCR/TTS/cursor workloads
- MinerU CLI (the pipeline prefers the `mineru` next to its own Python, so a stale one earlier on `PATH` is ignored; MinerU needs `transformers<5`)
- Ollama running locally at `http://127.0.0.1:11434`
- Ollama model `qwen3.6:27b` or another selected local text model
- Optional local vision model listed by Ollama for future vision calls
- F5TTS dependencies
- ffmpeg and ffprobe
- LaTeX distribution with `pdflatex`

The web worker chooses the pipeline Python in this order:

1. `PIPELINE_RUNTIME_PYTHON` environment variable, if set.
2. Repository `.runtime_env\Scripts\python.exe`, if present.
3. Repository `.venv\Scripts\python.exe`, if present.
4. The Python executable that started FastAPI.

For real TTS runs, use a Python environment with `whisperx` and `f5_tts` installed. `whisperx` is only needed when `--ref_text` is missing; F5TTS is needed for speech synthesis.

The preferred reference voice path is:

```text
assets/demo/reference.wav
```

If that file is missing, `src/real_pipeline.py` first uses the bundled F5TTS `basic_ref_en.wav` with its matching clean transcript, `Some call me nature, others call me mother nature.` If the bundled reference is unavailable, the pipeline creates a neutral `reference_fallback.wav` inside the job result directory so F5TTS does not fail with `FileNotFoundError`. Contaminated demo wording is filtered before synthesis. Voice quality is better when a real reference wav and matching transcript are provided.

Cursor overlay does not require a repository image asset. `src/cursor_overlay.py` draws the cursor directly with an ffmpeg `drawbox` filter from `cursor.json`.

The requested duration is treated as a pacing target, not a hard fill requirement; outputs may finish up to about one minute short to preserve natural speech. `src/pacing.py` chooses the final slide count, content-slide budget and per-slide word budget. If the user selects 12 slides, the pipeline targets 12 final Beamer pages including title and roadmap. F5TTS now runs at natural speed with one synthesis call per slide, matching the earlier stable voice behavior and avoiding artificial pauses around punctuation, hyphenated terms, or acronyms. Duration is controlled by the script word budget instead of slowing the synthesizer or padding silence. Long talks raise the script word budget so the narration reaches the target by adding natural teaching context, not by stretching audio. The planner expands short narration with varied academic bridge sentences and avoids repeated checklist openers. Burned-in subtitles are generated from a WhisperX ASR pass over the generated audio when available, then widened and held through each slide's narration window so spoken words and visible subtitles stay aligned.

Narration mode is explicit. Single-PDF runs use `--narration_mode paper`, so generated scripts use presentation/paper wording and avoid course-only phrases such as "at this point in the lesson." AIMOOC multi-source runs call the same renderer with `--narration_mode course`, so lesson wording is allowed only for teaching-video packages.

## Run Web UI

```powershell
$env:PIPELINE_RUNTIME_PYTHON = ".\.runtime_env\Scripts\python.exe"
.\.venv\Scripts\python.exe -m uvicorn web.app:app --host 127.0.0.1 --port 8008
```

Open:

```text
http://127.0.0.1:8008
```

Open AIMOOC mode:

```text
http://127.0.0.1:8008/aimooc
```

The AIMOOC frontend source is in `web/frontend` and builds to `web/static/aimooc`:

```powershell
cd web\frontend
npm install
npm run build
```

## Run Pipeline Directly

```powershell
.\.venv\Scripts\python.exe src\real_pipeline.py `
  --paper_pdf path\to\paper.pdf `
  --result_dir result\job_manual `
  --desired_minutes 3 `
  --goal_prompt "Create a rigorous academic presentation." `
  --model qwen3.6:27b `
  --ollama_url http://127.0.0.1:11434 `
  --temperature 0.2 `
  --top_p 0.9 `
  --mineru_method ocr `
  --ref_audio assets\demo\reference.wav `
  --ref_text "Reference speaker transcript." `
  --avatar_mode presenter_card `
  --avatar_image web\avatar\kafka.jpg
```

## Run AIMOOC Pipeline Directly

```powershell
.\.venv\Scripts\python.exe src\aimooc_pipeline.py `
  --source_manifest result\project_001\source_manifest.json `
  --course_spec result\project_001\course_spec.json `
  --result_dir result\project_001 `
  --avatar_config result\project_001\avatar_config.json `
  --render_media `
  --generate_video_from_sources `
  --avatar_image web\avatar\kafka.jpg
```

To reuse an existing single-PDF task video instead of generating from selected PDFs:

```powershell
.\.venv\Scripts\python.exe src\aimooc_pipeline.py `
  --source_manifest result\project_001\source_manifest.json `
  --course_spec result\project_001\course_spec.json `
  --result_dir result\project_001 `
  --render_media `
  --lesson_video_source result\job_manual\avatar_video.mp4 `
  --avatar_image web\avatar\kafka.jpg
```

For feedback revisions:

```powershell
.\.venv\Scripts\python.exe src\aimooc_pipeline.py `
  --source_manifest result\project_001\source_manifest.json `
  --course_spec result\project_001\course_spec.json `
  --feedback_round result\project_001\feedback_rounds\round_002.json `
  --resume_from result\project_001\versions\v001_initial `
  --result_dir result\project_001\versions\v002_feedback
```

## Test

```powershell
.\.venv\Scripts\python.exe -m py_compile src\real_pipeline.py src\cursor_router.py src\cursor_overlay.py src\speech_synth.py web\app.py web\test_api.py
.\.venv\Scripts\python.exe web\test_api.py
cd web\frontend
npm audit
npm run build
```

`web/test_api.py` creates temporary fixture artifacts under ignored runtime directories and removes them after success. It also verifies GPU availability, settings, model/style APIs, skill editing roundtrip, OCR assets, artifacts, task history, replay, TTS reference fallback creation, avatar overlay rendering, and AIMOOC video packaging.

Latest local validation on 2026-06-17:

- `npm install`: up to date, 0 vulnerabilities.
- `npm run build`: React/Tailwind AIMOOC UI built to `web/static/aimooc`.
- `python -m py_compile`: passed for core pipeline, AIMOOC, avatar, web, and tests.
- `python web/test_api.py`: passed.
- Single-PDF real generation: `result/web_jobs/validation_single_15m_22_avatar_after_multisource/avatar_video.mp4`, 22 Beamer pages, 840.1 seconds, avatar overlay enabled.
- AIMOOC multi-source real generation: `result/aimooc_validation_multisource_15m_22_avatar`, two source PDFs merged into `source_bundle.pdf`, 22 Beamer pages, 840.133 seconds base course video, 840.108 seconds lesson `avatar_video.mp4`, OpenClaw adapter trace, and `course_video_manifest.json`.
- Running web server: `http://127.0.0.1:8008`, `/` and `/aimooc` returned HTTP 200, GPU detected as NVIDIA GeForce RTX 4090.

## Authorship

Repository commits should use only:

```text
fader2077 <fader2077.ai14@nycu.edu.tw>
```
