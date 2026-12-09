from __future__ import annotations

import importlib.util
import json
import math
import re
import shutil
import struct
import subprocess
import time
import urllib.request
import wave

from pathlib import Path
from typing import Any


DEFAULT_MODEL = "qwen3.6:27b"


DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"


F5_BASIC_REF_TEXT = "Some call me nature, others call me mother nature."


FALLBACK_REF_TEXT = "This is a calm academic reference voice for clear presentation narration."


class PipelineError(RuntimeError):
    pass


def run(cmd: list[str], cwd: Path | None = None, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        stdout = result.stdout or ""
        stderr = result.stderr or ""
        raise PipelineError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\nSTDOUT:\n"
            + stdout[-4000:]
            + "\nSTDERR:\n"
            + stderr[-4000:]
        )
    return result


def clean_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def sanitize_reference_text(ref_text: str | None) -> str | None:
    if ref_text is None:
        return None
    if is_contaminated_reference_text(ref_text):
        return FALLBACK_REF_TEXT
    cleaned = re.sub(r"\b24\s*[-/]\s*7\b", "all day", ref_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\btwenty\s+four\s+seven\b", "all day", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or None


def is_contaminated_reference_text(ref_text: str | None) -> bool:
    if ref_text is None:
        return False
    return bool(
        re.search(
            r"show\s+runs|sports\s+and\s+politics|hosted\s+by\s+someone|\b24\s*[-/]\s*7\b|\btwenty\s+four\s+seven\b",
            ref_text,
            flags=re.IGNORECASE,
        )
    )


def write_fallback_reference_audio(path: Path, duration_seconds: float = 3.6, sample_rate: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    escaped_path = str(path).replace("'", "''")
    escaped_text = FALLBACK_REF_TEXT.replace("'", "''")
    powershell = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = -1; $s.Volume = 95; "
        f"$s.SetOutputToWaveFile('{escaped_path}'); "
        f"$s.Speak('{escaped_text}'); "
        "$s.Dispose();"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", powershell],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if path.exists() and path.stat().st_size > 1000:
            return
    except Exception:
        pass

    total_samples = int(duration_seconds * sample_rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        frames = bytearray()
        for index in range(total_samples):
            sample = int(0.08 * 32767 * math.sin(2 * math.pi * 220 * index / sample_rate))
            frames.extend(struct.pack("<h", sample))
        handle.writeframes(bytes(frames))


def ensure_reference_audio(ref_audio: str, result_dir: Path) -> Path:
    candidate = Path(ref_audio)
    if candidate.exists():
        return candidate
    package_ref = find_f5_reference_audio()
    if package_ref is not None:
        return package_ref
    fallback = result_dir / "reference_fallback.wav"
    if not fallback.exists():
        write_fallback_reference_audio(fallback)
    return fallback


def find_f5_reference_audio() -> Path | None:
    try:
        spec = importlib.util.find_spec("f5_tts")
    except (ModuleNotFoundError, ValueError):
        return None
    if not spec or not spec.submodule_search_locations:
        return None
    package_root = Path(next(iter(spec.submodule_search_locations)))
    candidate = package_root / "infer" / "examples" / "basic" / "basic_ref_en.wav"
    return candidate if candidate.exists() else None


def resolve_reference_voice(ref_audio: str, ref_text: str | None, result_dir: Path) -> tuple[Path, str | None]:
    requested = Path(ref_audio)
    if requested.exists():
        return requested, sanitize_reference_text(ref_text) or FALLBACK_REF_TEXT
    package_ref = find_f5_reference_audio()
    if package_ref is not None:
        if ref_text is None or is_contaminated_reference_text(ref_text):
            return package_ref, F5_BASIC_REF_TEXT
        return package_ref, sanitize_reference_text(ref_text) or F5_BASIC_REF_TEXT
    fallback = ensure_reference_audio(ref_audio, result_dir)
    return fallback, sanitize_reference_text(ref_text) or FALLBACK_REF_TEXT


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def emit_event(kind: str, step: str, message: str, data: dict[str, Any] | None = None) -> None:
    payload = {
        "kind": kind,
        "step": step,
        "message": message,
        "data": data or {},
        "timestamp": time.time(),
    }
    print("PIPELINE_EVENT " + json.dumps(payload, ensure_ascii=False), flush=True)


def ensure_ollama_model(model: str, base_url: str) -> None:
    tags_url = base_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(tags_url, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise PipelineError(f"Ollama is not reachable at {base_url}: {exc}") from exc

    models = {item.get("name") for item in payload.get("models", [])}
    if model not in models:
        raise PipelineError(f"Required Ollama model is missing: {model}. Available: {sorted(models)}")


def ollama_generate(
    prompt: str,
    model: str,
    base_url: str,
    temperature: float = 0.2,
    top_p: float = 0.9,
    timeout: int = 900,
    num_ctx: int = 8192,
    images: list[str] | None = None,
) -> str:
    body = {
        "model": model,
        "prompt": prompt,
        "stream": True,
        "think": False,
        **({"images": images} if images else {}),
        "options": {
            "temperature": temperature,
            "top_p": top_p,
            "num_ctx": num_ctx,
        },
    }
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/generate",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            chunks: list[str] = []
            thinking_chunks: list[str] = []
            raw_lines: list[str] = []
            for line in response:
                decoded = line.decode("utf-8", errors="ignore").strip()
                if not decoded:
                    continue
                raw_lines.append(decoded)
                payload = json.loads(decoded)
                chunks.append(payload.get("response", ""))
                thinking_chunks.append(payload.get("thinking", ""))
    except urllib.error.HTTPError as exc:
        raise PipelineError(f"Ollama HTTP error: {exc.read().decode('utf-8', errors='ignore')}") from exc
    except json.JSONDecodeError as exc:
        raise PipelineError(f"Ollama returned invalid JSON line: {exc}") from exc
    except Exception as exc:
        raise PipelineError(f"Ollama generation failed: {exc}") from exc
    text = "".join(chunks)
    if not text.strip():
        text = "".join(thinking_chunks)
    if not text.strip():
        diagnostics = "\n".join(raw_lines[-5:])
        raise PipelineError(f"Ollama returned an empty response. Last payload lines:\n{diagnostics}")
    return text


def extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise PipelineError("No JSON object found in model response.")
    raw = text[start : end + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        # Models copy LaTeX from the paper (\mathcal, top-\(k\)): keep such backslashes as literal text.
        repaired = re.sub(r'\\(?![\\"/bfnrtu])', r"\\\\", raw)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            raise PipelineError(f"Invalid JSON from model: {exc}\n{raw[:2000]}") from exc


def ffprobe_duration(path: Path) -> float:
    result = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        timeout=30,
    )
    return float(result.stdout.strip())
