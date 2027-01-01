"""Small jobs for a hosted language model (Groq), each with a rule-based fallback: read a reply the rules could not, and write the CRM note.

Nothing the model returns is spoken. It can only pick one of a fixed set of intents, or write a note for staff. The key comes from `GROQ_API_KEY`;
without it both jobs use the fallback.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import deque

import httpx

from sipclerk.outbound.intents import Intent

log = logging.getLogger("sipclerk.groq")
BASE_URL = "https://api.groq.com/openai/v1"
MODEL = os.environ.get("SIPCLERK_GROQ_MODEL", "openai/gpt-oss-20b")
KINDS = ["yes", "no", "callback", "not_interested", "do_not_call", "unclear"]


class Groq:
    def __init__(self, api_key: str | None = None, *, model: str = MODEL, client: httpx.AsyncClient | None = None):
        self.key = os.environ.get("GROQ_API_KEY", "") if api_key is None else api_key
        self.model = model
        self.http = client or httpx.AsyncClient(base_url=BASE_URL, timeout=8)
        self.log: deque[dict] = deque(maxlen=100)

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    async def close(self) -> None:
        await self.http.aclose()

    async def _json(self, job: str, system: str, user: str, max_tokens: int = 600) -> dict | None:
        if not self.enabled:
            return None
        t0 = time.perf_counter()
        status, out = 0, None
        try:
            r = await self.http.post("/chat/completions", headers={"authorization": f"Bearer {self.key}"}, json={
                "model": self.model, "temperature": 0, "max_completion_tokens": max_tokens, "reasoning_effort": "low",
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
            status = r.status_code
            r.raise_for_status()
            out = json.loads(r.json()["choices"][0]["message"]["content"])
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
            log.warning("groq %s failed: %s", job, type(e).__name__)
        self.log.append({"at": time.time(), "job": job, "status": status, "ms": round((time.perf_counter() - t0) * 1000),
                         "answer": json.dumps(out)[:200] if out else ""})
        return out if isinstance(out, dict) else None

    async def classify(self, question: str, reply: str) -> Intent | None:
        out = await self._json(
            "classify", "A phone agent asked a question and heard a reply. Answer as JSON {\"intent\": one of "
            f"{KINDS}}}. do_not_call means they ask not to be called again. callback means they want a call at another time. "
            "If the reply answers neither way, use unclear.", f"Question: {question}\nReply: {reply}")
        kind = (out or {}).get("intent")
        return Intent(kind) if kind in KINDS else None

    async def load(self) -> bool:
        """Nothing to bring into memory: a hosted model only needs its key."""
        return self.enabled

    async def classify_reply(self, question: str, reply: str, meanings: dict[str, str]) -> str | None:
        """Which of `meanings` a caller's reply is, for the appointment setter (`sipclerk.voice.llm.Llm.classify_reply` is the local one)."""
        listed = "\n".join(f"- {label}: {meaning}" for label, meaning in meanings.items())
        out = await self._json(
            "classify reply", "An automated sales agent on the phone asked a question and the caller replied. Pick the one label that says what "
            "the reply means. Answer as JSON {\"label\": \"...\"}. Use 'unclear' when no other label clearly fits.\nLabels:\n" + listed,
            f"Agent asked: {question}\nCaller replied: {reply}")
        label = (out or {}).get("label")
        return label if isinstance(label, str) and label in meanings else None

    async def note(self, facts: dict) -> str | None:
        out = await self._json(
            "note", "Write one or two short plain sentences for a sales CRM about this call. State only the facts given, add nothing, "
            "no greeting. Answer as JSON {\"note\": \"...\"}.", json.dumps(facts))
        text = (out or {}).get("note")
        return text.strip()[:400] if isinstance(text, str) and text.strip() else None
