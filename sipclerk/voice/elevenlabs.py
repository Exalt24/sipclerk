"""ElevenLabs as a voice: `elevenlabs` or `elevenlabs:<voice id>` anywhere a voice name is taken.

Audio comes from the streaming text to speech endpoint as 8 kHz linear PCM, the telephone leg's own rate, so nothing is resampled. Every finished
sentence is written to disk and never paid for twice, and one run sends no more than a set number of characters. The sentences a call speaks go to
ElevenLabs, names and an email read-back included, and their audio stays in the cache folder. `sipclerk.voice.models` falls back to the local voice
when a sentence cannot be had, so a call does not go quiet because a service is down.
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx

PREFIX = "elevenlabs"
DEFAULT_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"  # "Sarah", one of the premade voices an account starts with
DEFAULT_MODEL = "eleven_flash_v2_5"  # the low latency model, billed at half a credit a character
BASE_URL = "https://api.elevenlabs.io"
DEFAULT_MAX_CHARS = 3000
CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "models" / "tts-cache" / PREFIX


class ElevenLabsError(RuntimeError):
    """A sentence ElevenLabs did not give. The message never carries the key or the sentence."""


def is_voice(voice: str) -> bool:
    return voice == PREFIX or voice.startswith(PREFIX + ":")


def voice_id(voice: str) -> str:
    return voice.partition(":")[2] or DEFAULT_VOICE_ID


class ElevenLabs:
    def __init__(self, api_key: str, *, cache_dir: Path = CACHE_DIR, max_chars: int = DEFAULT_MAX_CHARS, model: str = DEFAULT_MODEL,
                 client: httpx.AsyncClient | None = None):
        if not api_key:
            raise ElevenLabsError("no API key: set ELEVENLABS_API_KEY")
        self._key, self.cache_dir, self.max_chars, self.model = api_key, Path(cache_dir), max_chars, model
        self.http = client or httpx.AsyncClient(base_url=BASE_URL, timeout=httpx.Timeout(10.0, read=8.0))
        self.requests = 0
        self.characters = 0  # characters sent
        self.cost = 0  # what the service said those requests cost, from its character-cost header
        self.disk_hits = 0
        self.failures = 0

    @classmethod
    def from_env(cls, **kw) -> "ElevenLabs":
        kw.setdefault("max_chars", int(os.environ.get("SIPCLERK_ELEVENLABS_MAX_CHARS", DEFAULT_MAX_CHARS)))
        kw.setdefault("model", os.environ.get("SIPCLERK_ELEVENLABS_MODEL", DEFAULT_MODEL))
        kw.setdefault("cache_dir", Path(os.environ.get("SIPCLERK_TTS_CACHE", CACHE_DIR)))
        return cls(os.environ.get("ELEVENLABS_API_KEY", ""), **kw)

    async def close(self) -> None:
        await self.http.aclose()

    def path(self, sentence: str, voice: str) -> Path:
        key = "\x00".join((self.model, voice_id(voice), sentence))
        return self.cache_dir / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()}.pcm"

    def cached(self, sentence: str, voice: str) -> bool:
        return self.path(sentence, voice).exists()

    def usage(self) -> dict:
        return {"requests": self.requests, "characters": self.characters, "cost": self.cost, "disk_hits": self.disk_hits,
                "failures": self.failures}

    async def stream(self, sentence: str, voice: str) -> AsyncIterator[bytes]:
        """8 kHz PCM for one sentence, as it arrives and always in whole samples. Only a sentence that arrived in full is cached."""
        path = self.path(sentence, voice)
        if path.exists():
            self.disk_hits += 1
            yield path.read_bytes()
            return
        if self.characters + len(sentence) > self.max_chars:
            self.failures += 1
            raise ElevenLabsError(f"the {self.max_chars} character budget of this run is spent")
        self.requests += 1
        self.characters += len(sentence)
        audio, odd = bytearray(), b""
        try:
            async with self.http.stream("POST", f"/v1/text-to-speech/{voice_id(voice)}/stream", params={"output_format": "pcm_8000"},
                                        headers={"xi-api-key": self._key}, json={"text": sentence, "model_id": self.model}) as r:
                if r.status_code != 200:
                    await r.aread()
                    raise ElevenLabsError(f"HTTP {r.status_code}{_reason(r)}")
                self.cost += int(r.headers.get("character-cost") or 0)
                async for piece in r.aiter_bytes():
                    piece = odd + piece
                    whole = len(piece) - len(piece) % 2  # a 16 bit sample can be split across two network reads
                    odd = piece[whole:]
                    if whole:
                        audio += piece[:whole]
                        yield piece[:whole]
            if not audio:
                raise ElevenLabsError("no audio came back")
        except httpx.HTTPError as e:
            self.failures += 1
            raise ElevenLabsError(type(e).__name__) from e
        except ElevenLabsError:
            self.failures += 1
            raise
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(bytes(audio))
        part.replace(path)


def _reason(response: httpx.Response) -> str:
    """The service's own short code for a refusal (`quota_exceeded`, `invalid_api_key`), when it gives one."""
    try:
        detail = response.json()["detail"]
        code = detail.get("status") or detail.get("code")
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""
    return f" {code}" if isinstance(code, str) and code.replace("_", "").isalnum() else ""
