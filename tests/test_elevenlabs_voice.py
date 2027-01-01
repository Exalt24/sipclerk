"""The ElevenLabs voice, against a stand-in transport: the request it makes, what is cached, what it refuses to spend, and that a sentence it cannot
give is still said."""
from __future__ import annotations

import json

import httpx
import numpy as np
import pytest

from sipclerk.voice import elevenlabs
from sipclerk.voice.models import Models

KEY = "sk_not_a_real_key"
PCM = bytes(range(256)) * 10


class Service:
    """What ElevenLabs answers, and every request it was sent."""

    def __init__(self, status: int = 200, body: bytes = PCM, cut: int = 101):
        self.status, self.body, self.cut = status, body, cut
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": {"status": "quota_exceeded", "message": "no credits"}})

        async def pieces():  # network reads of an odd size, so 16 bit samples are split between them
            for i in range(0, len(self.body), self.cut):
                yield self.body[i:i + self.cut]

        return httpx.Response(200, content=pieces(), headers={"character-cost": "7"})

    def client(self, tmp_path, **kw) -> elevenlabs.ElevenLabs:
        http = httpx.AsyncClient(base_url=elevenlabs.BASE_URL, transport=httpx.MockTransport(self.handle))
        return elevenlabs.ElevenLabs(KEY, cache_dir=tmp_path, client=http, **kw)


async def collect(client, sentence="Thanks.", voice="elevenlabs") -> list[bytes]:
    return [chunk async for chunk in client.stream(sentence, voice)]


def test_a_voice_name_picks_the_service_and_the_voice():
    assert elevenlabs.is_voice("elevenlabs") and elevenlabs.is_voice("elevenlabs:abc")
    assert not elevenlabs.is_voice("af_heart") and not elevenlabs.is_voice("elevenlabsish")
    assert elevenlabs.voice_id("elevenlabs") == elevenlabs.DEFAULT_VOICE_ID and elevenlabs.voice_id("elevenlabs:abc") == "abc"


async def test_the_request_asks_for_telephone_audio_and_the_samples_stay_whole(tmp_path):
    service = Service()
    client = service.client(tmp_path)
    chunks = await collect(client, voice="elevenlabs:v123")
    assert b"".join(chunks) == PCM and len(chunks) > 1 and all(len(c) % 2 == 0 for c in chunks)
    sent = service.requests[0]
    assert sent.url.path == "/v1/text-to-speech/v123/stream" and sent.url.params["output_format"] == "pcm_8000"
    assert sent.headers["xi-api-key"] == KEY
    assert json.loads(sent.content) == {"text": "Thanks.", "model_id": "eleven_flash_v2_5"}
    assert client.usage() == {"requests": 1, "characters": 7, "cost": 7, "disk_hits": 0, "failures": 0}


async def test_a_sentence_is_paid_for_once_across_runs(tmp_path):
    service = Service()
    await collect(service.client(tmp_path))
    again = service.client(tmp_path)  # a second run, with nothing in memory
    assert b"".join(await collect(again)) == PCM
    assert len(service.requests) == 1 and again.usage()["disk_hits"] == 1 and again.usage()["characters"] == 0
    await collect(again, voice="elevenlabs:other")
    assert len(service.requests) == 2, "another voice is other audio"


async def test_a_run_stops_at_its_character_budget(tmp_path):
    service = Service()
    client = service.client(tmp_path, max_chars=10)
    await collect(client, "Thanks.")
    with pytest.raises(elevenlabs.ElevenLabsError, match="budget"):
        await collect(client, "One moment while I book that.")
    assert len(service.requests) == 1


async def test_a_refusal_says_why_without_the_key_and_caches_nothing(tmp_path):
    client = Service(status=401).client(tmp_path)
    with pytest.raises(elevenlabs.ElevenLabsError) as refused:
        await collect(client)
    assert str(refused.value) == "HTTP 401 quota_exceeded" and KEY not in str(refused.value)
    assert not list(tmp_path.iterdir())


def test_without_a_key_it_says_which_variable(monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with pytest.raises(elevenlabs.ElevenLabsError, match="ELEVENLABS_API_KEY"):
        elevenlabs.ElevenLabs.from_env()


class LocalVoice:
    """Stands in for Kokoro: a fixed run of samples, and which voice was asked for."""

    def __init__(self):
        self.asked: list[str] = []

    async def create_stream(self, sentence, voice, speed, lang):
        self.asked.append(voice)
        yield np.zeros(2400, dtype=np.float32), 24000


async def test_a_call_speaks_with_the_hosted_voice_and_remembers_it(tmp_path):
    service, local = Service(), LocalVoice()
    models = Models(None, local, "cpu", eleven=service.client(tmp_path))
    first, cached = await models.synthesize("Thanks. One moment.", "elevenlabs")
    assert first == PCM + PCM and not cached and len(service.requests) == 2
    again, cached = await models.synthesize("Thanks.", "elevenlabs")
    assert again == PCM and cached and len(service.requests) == 2 and local.asked == [] and models.stood_in == 0


async def test_when_the_service_refuses_the_local_voice_says_the_sentence(tmp_path):
    local = LocalVoice()
    models = Models(None, local, "cpu", eleven=Service(status=429).client(tmp_path))
    pcm, _ = await models.synthesize("Thanks.", "elevenlabs")
    assert pcm and local.asked == ["af_heart"] and models.stood_in == 1
    assert ("elevenlabs", "Thanks.") not in models.tts_cache, "the next call tries the hosted voice again"
