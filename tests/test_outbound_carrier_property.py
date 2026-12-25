"""The RingCentral adapter against a carrier that misbehaves at random: penalties with and without Retry-After, a busy service, tokens that
expire or are revoked, refused requests and long gaps. Rules that must hold in every run are checked from the carrier's side.
"""
from __future__ import annotations

import random

import httpx
import pytest

from sipclerk.outbound.ringcentral import RINGOUT_PATH, TOKEN_PATH, CarrierError, RingCentral


class World:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.t = 100.0
        self.blocked: dict[str, float] = {}
        self.tokens: set[str] = set()
        self.issued = 0
        self.requests = 0
        self.violations: list[str] = []
        self.trouble = rng.choice([0.0, 0.1, 0.35, 0.8])

    def clock(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        path = request.url.path
        group = "auth" if path == TOKEN_PATH else "light" if request.method == "GET" else "heavy"
        if self.t < self.blocked.get(group, 0.0) - 1e-9:
            self.violations.append(f"{group} request {self.blocked[group] - self.t:.0f} s before the penalty ended")
        rng = self.rng
        if rng.random() < self.trouble:
            status = rng.choice([429, 429, 503])
            after = rng.choice([None, "1", "20", "60", "200", "soon"])
            self.blocked[group] = self.t + (float(after) if after and after.isdigit() else 30.0)
            return httpx.Response(status, headers={"retry-after": after} if after else {}, json={"errors": [{"errorCode": "CMN-301"}]})
        if path == TOKEN_PATH:
            self.issued += 1
            token = f"token-{self.issued}"
            self.tokens.add(token)
            return httpx.Response(200, json={"access_token": token, "expires_in": rng.choice([0, 100, 130, 3600])})
        bearer = request.headers.get("authorization", "")[7:]
        if bearer not in self.tokens:
            return httpx.Response(401, json={"errors": [{"errorCode": "OAU-129", "message": "token revoked"}]})
        if rng.random() < 0.08:
            code, errors = rng.choice([(400, [{"errorCode": "TEL-109"}]), (403, [{"errorCode": "CMN-401"}]), (500, [])])
            return httpx.Response(code, json={"errors": errors}) if errors else httpx.Response(code, text="broken")
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"id": "r1", "status": {"callStatus": "InProgress"}})


@pytest.mark.parametrize("seed", range(150))
async def test_no_run_sends_during_a_penalty_or_loops_or_logs_a_secret(seed):
    rng = random.Random(seed)
    world = World(rng)
    http = httpx.AsyncClient(base_url="http://carrier.invalid", transport=httpx.MockTransport(world.handle))
    carrier = RingCentral("http://carrier.invalid", "client-id", "very-secret", "the-jwt", client=http, clock=world.clock, sleep=world.sleep)
    for _ in range(30):
        if rng.random() < 0.15:
            world.tokens.clear()  # revoked at the carrier
        world.t += rng.choice([0, 0, 1, 15, 70, 4000])
        before, asked_at = world.requests, world.t
        operation = rng.choice(["ring_out", "status", "status", "cancel"])
        try:
            if operation == "ring_out":
                assert (await carrier.ring_out("+13125550101", "+13125550111")).id == "r1"
            elif operation == "status":
                assert (await carrier.status("r1")).call == "InProgress"
            else:
                assert await carrier.cancel("r1") in (True, False)
        except CarrierError as e:
            assert e.status >= 400
        assert world.requests - before <= 400, "one operation must end"
        assert world.t - asked_at <= 500, "and must not wait without bound"
    assert not world.violations
    seen = str(list(carrier.log))
    assert "very-secret" not in seen and "the-jwt" not in seen and "token-" not in seen
    assert RINGOUT_PATH in seen or TOKEN_PATH in seen
    await carrier.close()
