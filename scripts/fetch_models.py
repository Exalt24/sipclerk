"""Download the local models: Kokoro (Apache-2.0) and faster-whisper small.en (MIT) into ./models.

    python scripts/fetch_models.py            # the English path
    python scripts/fetch_models.py --dutch    # the English files and the Dutch path: the multilingual faster-whisper small (MIT) and two Piper Dutch voices (about 125 MB)
    python scripts/fetch_models.py --dutch-only   # the Dutch path alone (what the Dutch CI job fetches)

Silero VAD ships inside the pipecat-ai package. The language model is whatever Ollama already has
(`SIPCLERK_LLM`, default qwen3.5:4b); pull it with `ollama pull qwen3.5:4b`. The Dutch path uses no language model.
The Piper voices come from the rhasspy/piper-voices collection on Hugging Face: `nl_NL-pim-medium` is the agent's voice in tenants/nl/, `nl_BE-nathalie-medium`
is the synthetic caller the Dutch tests and docs/measured_nl.md use.
"""
import argparse
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sipclerk.voice.models import KOKORO_ONNX, KOKORO_VOICES, MODEL_DIR, PIPER_DIR, WHISPER_MODEL, WHISPER_MULTI  # noqa: E402

BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
PIPER_VOICES = {"nl_NL-pim-medium": "nl/nl_NL/pim/medium/", "nl_BE-nathalie-medium": "nl/nl_BE/nathalie/medium/"}


def fetch(url: str, path: Path) -> None:
    if path.exists():
        print("have", path.name)
        return
    print("fetching", path.name, "(no progress is shown; a stopped download is deleted and fetched again)")
    part = path.with_name(path.name + ".part")
    urllib.request.urlretrieve(url, part)
    part.replace(path)


def main(dutch: bool, english: bool = True) -> int:
    from faster_whisper import WhisperModel

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    if english:
        for path in (KOKORO_ONNX, KOKORO_VOICES):
            fetch(BASE + path.name, path)
        WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", download_root=str(MODEL_DIR / "whisper"))
        print("whisper", WHISPER_MODEL, "ready")
    if dutch:
        PIPER_DIR.mkdir(parents=True, exist_ok=True)
        for name, folder in PIPER_VOICES.items():
            for suffix in (".onnx", ".onnx.json"):
                fetch(PIPER_BASE + folder + name + suffix, PIPER_DIR / (name + suffix))
        WhisperModel(WHISPER_MULTI, device="cpu", compute_type="int8", download_root=str(MODEL_DIR / "whisper"))
        print("whisper", WHISPER_MULTI, "(multilingual) ready")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dutch", action="store_true", help="also fetch the multilingual Whisper and the Piper Dutch voices")
    ap.add_argument("--dutch-only", action="store_true", help="fetch only the Dutch files")
    a = ap.parse_args()
    sys.exit(main(a.dutch or a.dutch_only, english=not a.dutch_only))
