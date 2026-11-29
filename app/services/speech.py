"""Read-aloud audio for browsers that have no voice for the plan's language.

Browsers speak with the voices of the device, and many have none for Indian languages: Chrome on
a desktop, for one, has no Tamil voice. For those, the server speaks with eSpeak NG
(https://github.com/espeak-ng/espeak-ng), a free speech engine that runs offline and has voices
for English and all ten Indian languages the plan is written in. The text goes to no other
service.

eSpeak NG runs as a separate program. The text goes in on stdin, never as an argument and with
markup off, so it can't pass options or commands. Runs are limited in length, time and number
at once, and their audio is cached.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import struct
from asyncio.subprocess import DEVNULL, PIPE

from app.schemas import Language
from app.services.cache import TTLCache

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


class SpeechError(Exception):
    """The server could not produce speech (eSpeak NG missing, failed or too slow)."""


def fix_wav_sizes(audio: bytes) -> bytes:
    """Fill in the sizes that eSpeak NG leaves open when it writes a WAV file to a pipe.

    Some browsers refuse to play, or to seek in, a WAV file whose header claims more data
    than it has.
    """
    if len(audio) < 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise SpeechError("eSpeak NG did not produce a WAV file")
    data = audio.find(b"data", 12)
    if data < 0 or data + 8 > len(audio):
        raise SpeechError("eSpeak NG produced a WAV file without audio")
    fixed = bytearray(audio)
    fixed[4:8] = struct.pack("<I", len(audio) - 8)
    fixed[data + 4 : data + 8] = struct.pack("<I", len(audio) - data - 8)
    return bytes(fixed)


class SpeechService:
    def __init__(
        self,
        *,
        cache_ttl: int,
        command: str = ESPEAK,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self._program = shutil.which(command)
        self._timeout = timeout
        self._slots = asyncio.Semaphore(MAX_AT_ONCE)
        self._cache: TTLCache[tuple[Language, str], bytes] = TTLCache(
            cache_ttl, max_entries=CACHED_CLIPS
        )

    @property
    def available(self) -> bool:
        return self._program is not None

    async def speak(self, text: str, language: Language) -> bytes:
        """WAV audio of ``text`` read in ``language``."""
        digest = hashlib.sha256(text.encode()).hexdigest()
        return await self._cache.get_or_load(
            (language, digest), lambda: self._synthesise(text, language)
        )

    async def _synthesise(self, text: str, language: Language) -> bytes:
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
