"""Read-aloud audio from eSpeak NG, run as a separate program (a fake one here)."""

from __future__ import annotations

import base64
import json
import struct
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.schemas import SPEECH_MAX_CHARS, Language
from app.services.speech import (
    ESPEAK_VOICES,
    GEMINI_TTS_MODELS,
    SpeechError,
    SpeechService,
    fix_wav_sizes,
    pcm_to_wav,
)
from tests.conftest import ClientFactory

TAMIL = "இன்று காற்று மாசு அதிகம்."


def sizes(audio: bytes) -> tuple[int, int]:
    data = audio.find(b"data")
    riff = struct.unpack("<I", audio[4:8])[0]
    return riff, struct.unpack("<I", audio[data + 4 : data + 8])[0]


def test_every_plan_language_has_a_voice() -> None:
    assert set(ESPEAK_VOICES) == set(Language)


def test_wav_sizes_are_filled_in() -> None:
    header = b"RIFF\xff\xff\xff\xffWAVEfmt " + struct.pack("<I", 16) + bytes(16)
    audio = header + b"data\xff\xff\xff\xff" + bytes(100)
    fixed = fix_wav_sizes(audio)
    assert sizes(fixed) == (len(audio) - 8, 100)
    assert len(fixed) == len(audio)
    for broken in (b"", b"not a wav file", header, header + b"data"):
        with pytest.raises(SpeechError):
            fix_wav_sizes(broken)


async def test_speaks_through_espeak_and_caches(fake_espeak: Path) -> None:
    speech = SpeechService(cache_ttl=60, command=str(fake_espeak))
    assert speech.available
    audio = await speech.speak(TAMIL, Language.TA)
    assert audio[:4] == b"RIFF"
    assert sizes(audio) == (len(audio) - 8, 2 * len(TAMIL.encode()))
    # The voice and speed are arguments; the text only ever goes in on stdin.
    args = fake_espeak.with_suffix(".args").read_text().split()
    assert args == ["-v", "ta", "-s", "150", "-b", "1", "--stdin", "--stdout"]
    fake_espeak.with_suffix(".args").unlink()
    assert await speech.speak(TAMIL, Language.TA) == audio  # cached: eSpeak NG isn't run again
    assert not fake_espeak.with_suffix(".args").exists()


@pytest.mark.parametrize(
    ("text", "limit", "reason"),
    [("FAIL", 5.0, "exit code 3"), ("SLOW", 0.3, "too long"), ("JUNK", 5.0, "WAV")],
)
async def test_espeak_failures_are_reported(
    fake_espeak: Path, text: str, limit: float, reason: str
) -> None:
    speech = SpeechService(cache_ttl=60, command=str(fake_espeak), timeout=limit)
    with pytest.raises(SpeechError, match=reason):
        await speech.speak(text, Language.EN)


async def test_without_espeak() -> None:
    speech = SpeechService(cache_ttl=60, command="aircompass-no-such-program")
    assert not speech.available
    with pytest.raises(SpeechError, match="not installed"):
        await speech.speak("Hello", Language.EN)


def test_speech_endpoint(client: TestClient) -> None:
    response = client.post("/api/speech", json={"text": TAMIL, "language": "ta"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.content[:4] == b"RIFF"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body",
    [
        {"text": "", "language": "ta"},
        {"text": "​​", "language": "ta"},  # nothing visible
        {"text": "x" * (SPEECH_MAX_CHARS + 1), "language": "ta"},
        {"text": "Hello", "language": "fr"},
        {"text": "Hello", "language": "ta", "voice": "anything"},
    ],
)
def test_speech_endpoint_validation(client: TestClient, body: dict[str, object]) -> None:
    assert client.post("/api/speech", json=body).status_code == 422


def test_speech_endpoint_when_the_server_cannot_speak(make_client: ClientFactory) -> None:
    client = make_client()
    response = client.post("/api/speech", json={"text": "FAIL", "language": "en"})
    assert response.status_code == 503
    assert response.json() == {"detail": "This server can't read the plan aloud right now."}


def gemini_answer(audio: bytes, mime: str) -> dict[str, object]:
    data = base64.b64encode(audio).decode()
    return {
        "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": mime, "data": data}}]}}]
    }


async def test_gemini_reads_first_and_espeak_is_the_backup(fake_espeak: Path) -> None:
    pcm = bytes(range(256)) * 4
    sent: list[httpx.Request] = []

    def gemini(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        text = json.loads(request.content)["contents"][0]["parts"][0]["text"]
        if "QUOTA" in text:
            return httpx.Response(429, json={"error": {"message": "quota"}})
        if "WAVE" in text:
            return httpx.Response(200, json=gemini_answer(pcm_to_wav(pcm, 16_000), "audio/wav"))
        if "EMPTY" in text:
            return httpx.Response(200, json=gemini_answer(b"", "audio/L16;rate=24000"))
        return httpx.Response(200, json=gemini_answer(pcm, "audio/L16;codec=pcm;rate=24000"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(gemini)) as client:
        speech = SpeechService(
            cache_ttl=60, command=str(fake_espeak), client=client, gemini_key="test-key"
        )
        assert speech.available
        audio = await speech.speak(TAMIL, Language.TA)
        assert audio == pcm_to_wav(pcm, 24_000)
        assert sizes(audio) == (len(audio) - 8, len(pcm))
        assert sent[0].headers["x-goog-api-key"] == "test-key"
        assert "key" not in str(sent[0].url)
        assert await speech.speak("WAVE", Language.EN) == pcm_to_wav(pcm, 16_000)
        # A spent quota or an empty answer: eSpeak NG (the fake) reads instead.
        for text in ("QUOTA", "EMPTY"):
            backup = await speech.speak(text, Language.EN)
            assert sizes(backup)[1] == 2 * len(text)
        # Gemini's audio is cached; eSpeak NG's stand-in isn't, so Gemini is asked again.
        asked = len(sent)
        assert await speech.speak(TAMIL, Language.TA) == audio
        assert len(sent) == asked
        await speech.speak("QUOTA", Language.EN)
        assert len(sent) == asked + len(GEMINI_TTS_MODELS)
