"""Speech to text for captions.

Uses a local Whisper model if `faster-whisper` is installed (free, private, needs a few GB of RAM),
otherwise Gemini (the free Google AI Studio key from Settings). The transcript is in SOURCE seconds,
so captions stay in sync after any cut or speed change.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path


def _audio_file(src: Path, out: Path) -> Path:
    # mono 16 kHz speech-quality audio: ~240 KB per minute
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                    "-b:a", "32k", str(out)], check=True)
    return out


def _whisper(src: Path) -> list[dict]:
    from faster_whisper import WhisperModel   # optional dependency
    model = WhisperModel(os.environ.get("CUTSMITH_WHISPER_MODEL", "small"), compute_type="int8")
    segments, _ = model.transcribe(str(src), word_timestamps=True, vad_filter=True)
    words = []
    for seg in segments:
        for w in seg.words or []:
            words.append({"start": float(w.start), "end": float(w.end), "text": w.word.strip()})
    return words


def _gemini(src: Path, duration: float) -> list[dict]:
    from .plugins import GeminiPlanner, gemini_key
    if not gemini_key():
        raise RuntimeError("Captions need speech recognition: add a free Gemini key in Settings "
                           "(or install faster-whisper on the server).")
    with tempfile.TemporaryDirectory() as tmp:
        audio = _audio_file(src, Path(tmp) / "speech.mp3")
        data = base64.b64encode(audio.read_bytes()).decode()
    if len(data) > 18_000_000:
        raise RuntimeError("This video is too long for Gemini captions (about 70 minutes max).")
    g = GeminiPlanner()                        # reuses key, endpoint, model pick and error messages
    g.timeout = 600
    schema = {"type": "object", "properties": {"segments": {"type": "array", "items": {
        "type": "object", "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                                         "text": {"type": "string"}},
        "required": ["start", "end", "text"]}}}, "required": ["segments"]}
    body = {
        "contents": [{"role": "user", "parts": [
            {"inlineData": {"mimeType": "audio/mpeg", "data": data}},
            {"text": f"Transcribe all speech in this {duration:.0f}-second audio, word for word, in the language "
                     "spoken. Return short segments (one phrase, at most about 8 words each) with start and end "
                     "times in seconds from the start of the audio. Skip music and silence. Return an empty list "
                     "if nobody speaks."}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseJsonSchema": schema},
    }
    from .plugins import _gemini_thinking
    if (thinking := _gemini_thinking(g.model)):
        body["generationConfig"]["thinkingConfig"] = thinking
    try:
        out = g._call("POST", f"models/{g.model}:generateContent", body)
    except Exception as exc:
        if "thinking" in str(exc).lower():
            body["generationConfig"].pop("thinkingConfig", None)
            out = g._call("POST", f"models/{g.model}:generateContent", body)
        else:
            raise
    parts = (out.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    segs = json.loads(text or "{}").get("segments", [])
    return [{"start": float(s["start"]), "end": float(s["end"]), "text": str(s["text"]).strip()}
            for s in segs if str(s.get("text", "")).strip()]


def to_words(segments: list[dict]) -> list[dict]:
    """Split phrase segments into words, sharing each segment's time by word length."""
    words = []
    for s in segments:
        toks = s["text"].split()
        if not toks:
            continue
        if len(toks) == 1:
            words.append(dict(s))
            continue
        total = sum(len(t) + 1 for t in toks)
        t, span = s["start"], max(s["end"] - s["start"], 0.05)
        for tok in toks:
            d = span * (len(tok) + 1) / total
            words.append({"start": round(t, 3), "end": round(t + d, 3), "text": tok})
            t += d
    return words


def clean(words: list[dict], duration: float) -> list[dict]:
    out = []
    for w in sorted(words, key=lambda w: w["start"]):
        s, e = max(0.0, w["start"]), min(duration, w["end"])
        if e - s < 0.02 or not w["text"]:
            continue
        if out and s < out[-1]["end"]:
            s = out[-1]["end"]
            if e - s < 0.02:
                continue
        out.append({"start": round(s, 3), "end": round(e, 3), "text": w["text"]})
    return out


def transcribe(src: Path, duration: float) -> dict:
    """{'engine': ..., 'words': [{start, end, text}]} in source seconds."""
    from importlib.util import find_spec
    if find_spec("faster_whisper"):
        engine, words = "whisper", _whisper(src)
    else:
        engine, words = "gemini", to_words(_gemini(src, duration))
    return {"engine": engine, "words": clean(words, duration)}


def caption_lines(words: list[dict], max_words: int = 5, max_gap: float = 0.8) -> list[dict]:
    """Group words into caption lines: at most max_words, breaking at pauses and sentence ends."""
    max_words = max(1, min(int(max_words), 12))
    lines, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w["start"] - cur[-1]["end"] > max_gap
                    or re.search(r"[.!?]$", cur[-1]["text"])):
            lines.append(cur)
            cur = []
        cur.append(w)
    if cur:
        lines.append(cur)
    return [{"start": l[0]["start"], "end": l[-1]["end"], "text": " ".join(w["text"] for w in l)} for l in lines]
