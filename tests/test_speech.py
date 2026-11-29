"""Read-aloud audio from eSpeak NG, run as a separate program (a fake one here)."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.schemas import SPEECH_MAX_CHARS, Language
from app.services.speech import ESPEAK_VOICES, SpeechError, SpeechService, fix_wav_sizes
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
