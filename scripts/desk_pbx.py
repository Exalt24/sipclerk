"""The desk phone as a real PBX: an Asterisk container (pbx/desk) that answers the setter's warm transfer and records what it hears.

    docker build -t sipclerk-pbx-asterisk pbx/docker/asterisk     # once, about ten minutes
    python scripts/setter_run.py --only handoff --desk-pbx        # starts the container, runs the call, reads the recording, removes it
"""
from __future__ import annotations

import asyncio
import subprocess
import wave
from pathlib import Path

from sipclerk import audio

ROOT = Path(__file__).resolve().parent.parent
IMAGE, NAME, PORT, RTP = "sipclerk-pbx-asterisk", "sipclerk-setter-desk", 5090, "10100-10119"
URI = f"sip:desk@127.0.0.1:{PORT}"


def command(work: Path) -> list[str]:
    return ["docker", "run", "-d", "--name", NAME, "-p", f"127.0.0.1:{PORT}:{PORT}/udp", "-p", f"127.0.0.1:{RTP}:{RTP}/udp",
            "-v", f"{(ROOT / 'pbx' / 'desk').resolve()}:/lab-conf:ro", "-v", f"{(work / 'sounds').resolve()}:/sounds:ro",
            "-v", f"{(work / 'rec').resolve()}:/rec", IMAGE]


def docker(*args: str) -> str:
    done = subprocess.run(list(args), capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise SystemExit(f"{' '.join(args[:3])} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(pcm)


async def up(work: Path, models, hello: str, voice: str) -> None:
    for sub in ("sounds", "rec"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    for old in (work / "rec").glob("*.wav"):
        old.unlink()
    pcm, _ = await models.synthesize(hello, voice)
    write_wav(work / "sounds" / "hello.wav", pcm)
    docker(*command(work))
    for _ in range(60):
        booted = subprocess.run(["docker", "exec", NAME, "asterisk", "-rx", "core waitfullybooted"], capture_output=True, text=True, timeout=60)
        if "fully booted" in booted.stdout:
            return
        await asyncio.sleep(0.5)  # the console socket is not there yet
    raise SystemExit("Asterisk did not come up in the desk container: docker logs " + NAME)


async def heard(work: Path, models, wait_s: float = 45.0) -> tuple[str, float]:
    """(what Whisper makes of the audio the desk received, its length in seconds), once Asterisk has closed the recording."""
    for _ in range(int(wait_s / 0.5)):
        if "0 active channel" in docker("docker", "exec", NAME, "asterisk", "-rx", "core show channels"):
            break
        await asyncio.sleep(0.5)
    with wave.open(str(work / "rec" / "heard.wav")) as w:
        rate, pcm = w.getframerate(), w.readframes(w.getnframes())
    return (await models.transcribe(audio.resample(pcm, rate, 16000))).text, len(pcm) / 2 / rate


def down() -> None:
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, timeout=60)
