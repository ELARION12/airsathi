"""Read-aloud audio for browsers that have no voice for the plan's language.

Browsers speak with the voices of the device, and many have none for Indian languages: Chrome on
a desktop, for one, has no Tamil voice. For those, the server speaks. When a Gemini key is set it
asks Gemini's speech model, which reads every plan language naturally; the plan text goes to
Google, as the plan request already did. If Gemini fails or runs out of quota, or no key is set,
eSpeak NG (https://github.com/espeak-ng/espeak-ng) reads it instead: a free speech engine that
runs offline and has voices for English and all ten Indian languages the plan is written in.

eSpeak NG runs as a separate program. The text goes in on stdin, never as an argument and with
markup off, so it can't pass options or commands. Runs are limited in length, time and number
at once, and their audio is cached.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import shutil
import struct
from asyncio.subprocess import DEVNULL, PIPE
from typing import NamedTuple

import httpx

from app.schemas import Language
from app.services.cache import TTLCache

logger = logging.getLogger(__name__)

# Each model has its own free quota, so when one is spent the next reads instead.
GEMINI_TTS_MODELS = (
    "gemini-3.8-flash-tts",
    "gemini-3.1-flash-tts-preview",
    "gemini-2.5-flash-preview-tts",
)
GEMINI_TTS_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
GEMINI_VOICE = "Kore"  # a clear, even voice; the model picks up the language from the text
GEMINI_TIMEOUT_SECONDS = 60.0
GEMINI_SAMPLE_RATE = 24_000  # Gemini's raw speech: 16-bit mono PCM at this rate

ESPEAK = "espeak-ng"
ESPEAK_VOICES: dict[Language, str] = {
    Language.EN: "en-us",
    Language.HI: "hi",
    Language.BN: "bn",
    Language.MR: "mr",
    Language.TA: "ta",
    Language.TE: "te",
    Language.KN: "kn",
    Language.GU: "gu",
    Language.PA: "pa",
    Language.ML: "ml",
    Language.UR: "ur",
}
WORDS_PER_MINUTE = 150  # a little slower than eSpeak's default, which is easier to follow
MAX_AT_ONCE = 2  # each run keeps a CPU core busy for a moment
TIMEOUT_SECONDS = 20.0
CACHED_CLIPS = 8  # audio takes about 2.6 MB per minute of speech


class Clip(NamedTuple):
    audio: bytes
    lasting: bool  # False for eSpeak NG standing in for Gemini: worth asking Gemini again


class SpeechError(Exception):
    """The server could not produce speech (no engine, or it failed or was too slow)."""


def fix_wav_sizes(audio: bytes) -> bytes:
    """Fill in the sizes that eSpeak NG leaves open when it writes a WAV file to a pipe.

    Some browsers refuse to play, or to seek in, a WAV file whose header claims more data
    than it has.
    """
    if len(audio) < 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise SpeechError("the audio is not a WAV file")
    data = audio.find(b"data", 12)
    if data < 0 or data + 8 > len(audio):
        raise SpeechError("the WAV file has no audio")
    fixed = bytearray(audio)
    fixed[4:8] = struct.pack("<I", len(audio) - 8)
    fixed[data + 4 : data + 8] = struct.pack("<I", len(audio) - data - 8)
    return bytes(fixed)


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    """Wrap 16-bit mono PCM, as Gemini's speech models return it, in a WAV header."""
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        *(b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16),
        *(b"data", len(pcm)),
    )
    return header + pcm


class SpeechService:
    def __init__(
        self,
        *,
        cache_ttl: int,
        command: str = ESPEAK,
        timeout: float = TIMEOUT_SECONDS,
        client: httpx.AsyncClient | None = None,
        gemini_key: str | None = None,
    ) -> None:
        self._program = shutil.which(command)
        self._timeout = timeout
        self._gemini = (client, gemini_key) if client is not None and gemini_key else None
        self._slots = asyncio.Semaphore(MAX_AT_ONCE)
        self._cache: TTLCache[tuple[Language, str], Clip] = TTLCache(
            cache_ttl, max_entries=CACHED_CLIPS
        )

    @property
    def available(self) -> bool:
        return self._gemini is not None or self._program is not None

    async def speak(self, text: str, language: Language) -> bytes:
        """WAV audio of ``text`` read in ``language``."""
        digest = hashlib.sha256(text.encode()).hexdigest()
        clip = await self._cache.get_or_load(
            (language, digest),
            lambda: self._synthesise(text, language),
            cache_if=lambda clip: clip.lasting,
        )
        return clip.audio

    async def _synthesise(self, text: str, language: Language) -> Clip:
        if self._gemini is not None:
            for model in GEMINI_TTS_MODELS:
                try:
                    return Clip(await self._gemini_speech(*self._gemini, model, text), lasting=True)
                except (httpx.HTTPError, SpeechError, LookupError, TypeError, ValueError) as error:
                    # A spent quota or a slow answer shouldn't silence the plan: the next model,
                    # and in the end eSpeak NG, reads it.
                    logger.warning("Gemini speech (%s) failed: %s", model, type(error).__name__)
            # Quotas refill, so this stand-in isn't cached: the next request asks Gemini again.
            return Clip(await self._espeak(text, language), lasting=False)
        return Clip(await self._espeak(text, language), lasting=True)

    async def _gemini_speech(
        self, client: httpx.AsyncClient, key: str, model: str, text: str
    ) -> bytes:
        body = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": GEMINI_VOICE}}
                },
            },
        }
        response = await client.post(
            GEMINI_TTS_URL.format(model),
            json=body,
            headers={"x-goog-api-key": key},  # in a header, so it never appears in a URL or log
            timeout=GEMINI_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        inline = response.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
        audio = base64.b64decode(inline["data"], validate=True)
        if audio[:4] == b"RIFF":
            return fix_wav_sizes(audio)
        if not audio:
            raise SpeechError("Gemini returned no audio")
        rate = re.search(r"rate=(\d+)", str(inline.get("mimeType", "")))
        return pcm_to_wav(audio, int(rate[1]) if rate else GEMINI_SAMPLE_RATE)

    async def _espeak(self, text: str, language: Language) -> bytes:
        if self._program is None:
            raise SpeechError("eSpeak NG is not installed")
        args = ("-v", ESPEAK_VOICES[language], "-s", str(WORDS_PER_MINUTE), "-b", "1")
        async with self._slots:
            process = await asyncio.create_subprocess_exec(
                self._program, *args, "--stdin", "--stdout", stdin=PIPE, stdout=PIPE, stderr=DEVNULL
            )
            try:
                audio, _ = await asyncio.wait_for(
                    process.communicate(text.encode()), timeout=self._timeout
                )
            except TimeoutError:
                process.kill()
                await process.wait()
                raise SpeechError("eSpeak NG took too long") from None
        if process.returncode != 0:
            raise SpeechError(f"eSpeak NG failed (exit code {process.returncode})")
        return fix_wav_sizes(audio)
