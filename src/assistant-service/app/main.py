"""ToneAtlas assistant service.

Suggests starting knob settings for a song and a signal chain (pedals -> amp)
using a local language model served by Ollama. The answer is grounded with a
small knowledge base (knowledge.json) and with presets already saved by users
(retrieval-augmented generation), and it is always validated before returning.
"""
import json
import os
import re
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen2.5:3b")
PRESETS_URL = os.getenv("PRESETS_URL", "http://localhost:3000")
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "300"))
MAX_EXAMPLES = 3
MAX_TONE_NOTES = 3

KNOWLEDGE = json.loads((Path(__file__).parent / "knowledge.json").read_text(encoding="utf-8"))


class Gear(BaseModel):
    id: str
    name: str = Field(..., min_length=1, max_length=120)
    type: str = Field(..., pattern="^(amp|pedal)$")
    controls: list[str] = Field(..., min_length=1, max_length=12)


class SongInfo(BaseModel):
    id: Optional[int] = None
    title: str = Field(..., min_length=1, max_length=300)
    artist: str = Field("", max_length=300)
    album: Optional[str] = None
    year: Optional[int] = None


class SuggestRequest(BaseModel):
    song: SongInfo
    pedals: list[Gear] = Field(default_factory=list, max_length=8)
    amp: Gear
    style: str = Field("", max_length=200)


class GearSuggestion(BaseModel):
    id: str
    name: str
    settings: dict[str, float]


class SuggestResponse(BaseModel):
    pedals: list[GearSuggestion]
    amp: GearSuggestion
    explanation: str
    sources: list[str]
    warnings: list[str] = []
    model: str
    verified: bool = False


app = FastAPI(
    title="ToneAtlas assistant service",
    description="AI suggestions of starting settings for a signal chain, using a local LLM (Ollama).",
    version="1.0.0",
)


@app.get("/health")
def health():
    status = {"status": "ok", "service": "assistant", "model": LLM_MODEL, "ollama": "down", "model_ready": False}
    try:
        response = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        response.raise_for_status()
        names = {model.get("name") for model in response.json().get("models", [])}
        status["ollama"] = "ok"
        status["model_ready"] = LLM_MODEL in names or f"{LLM_MODEL}:latest" in names
    except (httpx.HTTPError, ValueError):
        pass
    return status


@app.post("/suggest", response_model=SuggestResponse)
def suggest(request: SuggestRequest):
    chain = [*request.pedals, request.amp]
    tone_notes = find_tone_notes(request.song, request.style)
    examples = find_examples(request.song)
    warnings = chain_warnings(request.pedals, tone_notes)
    messages = build_messages(request, chain, tone_notes, examples, warnings)
    answer = ask_model(messages, response_schema(chain))

    suggestions = [
        GearSuggestion(id=gear.id, name=gear.name, settings=clean_settings(answer.get(f"gear_{index}"), gear.controls))
        for index, gear in enumerate(chain)
    ]
    sources = [f"Tone notes: {note['label']}" for note in tone_notes]
    sources += [f"Saved preset: {example['song_title']} ({chain_text(example)})" for example in examples]
    explanation = str(answer.get("explanation") or "").strip()[:600] or "No explanation given."
    return SuggestResponse(
        pedals=suggestions[:-1],
        amp=suggestions[-1],
        explanation=explanation,
        sources=sources,
        warnings=warnings,
        model=LLM_MODEL,
    )


# ---------- Retrieval (the "R" in RAG) ----------

def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9/ ]+", " ", (text or "").lower()).strip()


def contains_phrase(text: str, phrase: str) -> bool:
    phrase = normalize(phrase)
    return bool(phrase) and re.search(rf"(^| ){re.escape(phrase)}( |$)", text) is not None


def find_tone_notes(song: SongInfo, style: str) -> list[dict]:
    """Pick the knowledge entries that match the song, then the artist, then the genre in the hint."""
    title, artist, hint = normalize(song.title), normalize(song.artist), normalize(style)
    song_notes, artist_notes, genre_notes = [], [], []
    for entry in KNOWLEDGE["tones"]:
        artist_match = any(contains_phrase(artist, name) for name in entry.get("artists", []))
        matched_song = next((name for name in entry.get("songs", []) if contains_phrase(title, name)), None)
        if artist_match and matched_song:
            song_notes.append({"label": f"{entry['artists'][0]} - {matched_song}", "notes": entry["notes"], "uses": entry.get("uses", [])})
        elif artist_match and not entry.get("songs"):
            artist_notes.append({"label": f"{entry['artists'][0]} (general)", "notes": entry["notes"], "uses": entry.get("uses", [])})
        elif any(contains_phrase(hint, genre) for genre in entry.get("genres", [])):
            genre_notes.append({"label": f"{entry['genres'][0]} (genre)", "notes": entry["notes"], "uses": entry.get("uses", [])})
    if not song_notes and not artist_notes and artist:
        # Unknown song of a known artist: use any entry of that artist as a general hint.
        for entry in KNOWLEDGE["tones"]:
            if any(contains_phrase(artist, name) for name in entry.get("artists", [])):
                artist_notes.append({"label": f"{entry['artists'][0]} (general)", "notes": entry["notes"], "uses": []})
                break
    return (song_notes + artist_notes + genre_notes)[:MAX_TONE_NOTES]


def find_examples(song: SongInfo) -> list[dict]:
    """Presets saved by users for the same song (first) or the same artist."""
    try:
        response = httpx.get(f"{PRESETS_URL}/presets", timeout=5)
        response.raise_for_status()
        presets = [p for p in response.json() if p.get("amp")]
    except (httpx.HTTPError, ValueError):
        return []
    same_song = [p for p in presets if song.id is not None and p.get("song_id") == song.id]
    artist = normalize(song.artist)
    same_artist = [p for p in presets if p not in same_song and artist and normalize(p.get("song_artist", "")) == artist]
    return (same_song + same_artist)[:MAX_EXAMPLES]


def chain_text(preset: dict) -> str:
    items = [*preset.get("pedals", []), preset["amp"]]
    return " -> ".join(item.get("name", "?") for item in items)


def describe_example(preset: dict) -> str:
    items = [*preset.get("pedals", []), preset["amp"]]
    gear = "; ".join(
        f"{item.get('name')}: " + ", ".join(f"{k} {v}" for k, v in (item.get("settings") or {}).items())
        for item in items
    )
    return f"- {preset.get('song_title')} by {preset.get('song_artist') or 'unknown'}: {gear}"


# ---------- Rule-based checks (deterministic, not done by the model) ----------

CHAIN_ORDER = ["wah", "drive", "fuzz", "modulation", "delay"]
CATEGORY_LABEL = {"wah": "wah", "drive": "overdrive/distortion", "fuzz": "fuzz", "modulation": "modulation (chorus, phaser)", "delay": "delay"}
def gear_category(gear: Gear) -> str:
    return KNOWLEDGE["gear"].get(gear.name, {}).get("category", gear.type)


def chain_warnings(pedals: list[Gear], tone_notes: list[dict]) -> list[str]:
    warnings = []
    for first, second in zip(pedals, pedals[1:]):
        a, b = gear_category(first), gear_category(second)
        if a in CHAIN_ORDER and b in CHAIN_ORDER and CHAIN_ORDER.index(a) > CHAIN_ORDER.index(b) and {a, b} != {"drive", "fuzz"}:
            warnings.append(
                f"Pedal order: {first.name} ({CATEGORY_LABEL[a]}) is before {second.name} ({CATEGORY_LABEL[b]}). "
                f"Usually {CATEGORY_LABEL[b]} goes first."
            )
    present = {gear_category(pedal) for pedal in pedals}
    needed = []
    for note in tone_notes:
        needed += [category for category in note.get("uses", []) if category not in needed]
    for category in needed:
        satisfied = category in present or (category == "drive" and "fuzz" in present)
        if not satisfied:
            warnings.append(f"The reference tone uses a {CATEGORY_LABEL[category]} pedal and your chain has none.")
    return warnings


# ---------- Generation ----------

SYSTEM_PROMPT = """You are an experienced guitar tech helping a guitarist get close to a recorded tone.
You suggest STARTING settings for every knob of the guitarist's own signal chain (guitar -> pedals in order -> amp).
Rules:
- Every knob goes from 0 to 10 (0 = fully counterclockwise, 5 = noon, 10 = maximum). Use steps of 0.5.
- These numbers are knob positions, not units: never talk about ms, dB, Hz or percentages. Say "time at 6", not "6 ms".
- Use the reference notes and saved presets when they are relevant; they are more reliable than your memory.
- If a pedal does not fit the song, set it to a subtle or neutral setting and say so.
- The reference notes override your habits. For example, if they say the mids are not scooped, do not scoop them.
- If you are not sure about the song, base the settings on the artist's style or the genre and say that it is a guess.
- The explanation says WHY these settings fit this song (the sound you are aiming for). Do not just define what each knob does.
- If there are warnings about the chain, take them into account and mention the most important one briefly.
- The explanation is short: at most 3 sentences, in English, practical, without markdown.
Answer only with the JSON object requested."""


def build_messages(request: SuggestRequest, chain: list[Gear], tone_notes: list[dict], examples: list[dict], warnings: list[str]) -> list[dict]:
    song = request.song
    lines = [f'Song: "{song.title}" by {song.artist or "unknown artist"}'
             + (f" ({song.album}, {song.year})" if song.album and song.year else "")]
    if request.style.strip():
        lines.append(f"Part of the song or sound wanted: {request.style.strip()}")
    lines.append("")
    lines.append("Signal chain (use these exact keys in the answer):")
    for index, gear in enumerate(chain):
        role = "amp" if gear.type == "amp" else f"pedal {index + 1}"
        info = KNOWLEDGE["gear"].get(gear.name, {})
        lines.append(f"- gear_{index}: {gear.name} ({role}). {info.get('description', '')}")
        for control in gear.controls:
            meaning = info.get("controls", {}).get(control, "")
            lines.append(f"    - {control}" + (f": {meaning}" if meaning else ""))
    if tone_notes:
        lines.append("")
        lines.append("Reference notes about this tone:")
        lines.extend(f"- {note['notes']}" for note in tone_notes)
    if warnings:
        lines.append("")
        lines.append("Warnings about the guitarist's chain:")
        lines.extend(f"- {warning}" for warning in warnings)
    if examples:
        lines.append("")
        lines.append("Presets other users saved (real examples):")
        lines.extend(describe_example(example) for example in examples)
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


def response_schema(chain: list[Gear]) -> dict:
    """JSON schema that forces the model to answer with one number per existing knob."""
    properties = {
        f"gear_{index}": {
            "type": "object",
            "properties": {control: {"type": "number", "minimum": 0, "maximum": 10} for control in gear.controls},
            "required": list(gear.controls),
        }
        for index, gear in enumerate(chain)
    }
    properties["explanation"] = {"type": "string"}
    return {"type": "object", "properties": properties, "required": list(properties)}


def ask_model(messages: list[dict], schema: dict) -> dict:
    try:
        response = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": LLM_MODEL,
                "messages": messages,
                "stream": False,
                "format": schema,
                "options": {"temperature": 0.3},
            },
            timeout=LLM_TIMEOUT_SECONDS,
        )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="The AI model took too long to answer. Try again.")
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The AI assistant is not available (Ollama is not running).")
    if response.status_code == 404:
        raise HTTPException(
            status_code=503,
            detail=f"The AI model '{LLM_MODEL}' is not downloaded yet. It downloads automatically on the first start; try again in a few minutes.",
        )
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"The AI model answered with an error ({response.status_code}).")
    try:
        content = response.json()["message"]["content"]
        answer = json.loads(content)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=502, detail="The AI model gave an answer that is not valid JSON. Try again.")
    if not isinstance(answer, dict):
        raise HTTPException(status_code=502, detail="The AI model gave an unexpected answer. Try again.")
    return answer


def clean_settings(raw, controls: list[str]) -> dict[str, float]:
    """Keep only real knobs, clamp to 0-10 and round to steps of 0.5. Missing knobs go to noon (5)."""
    raw = raw if isinstance(raw, dict) else {}
    settings = {}
    for control in controls:
        value = raw.get(control)
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = 5.0
        number = min(10.0, max(0.0, number))
        settings[control] = round(number * 2) / 2
    return settings
