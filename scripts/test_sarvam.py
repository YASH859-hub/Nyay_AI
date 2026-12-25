import argparse
import os
from pathlib import Path

import httpx

from backend.app.intelligence.speech.transcribe import draft_from_audio

ROOT = Path(__file__).resolve().parents[1]


def get_api_key():
    key = os.environ.get("SARVAM_API_KEY")
    if key:
        return key

    env_file = ROOT / "backend" / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            name, separator, value = line.partition("=")
            if separator and name.strip() == "SARVAM_API_KEY":
                return value.strip().strip("\"'")

    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    parser.add_argument(
        "--locale",
        choices=["mr-IN", "hi-IN", "en-IN"],
        default="mr-IN",
    )
    parser.add_argument("--consent-live", action="store_true")
    args = parser.parse_args()

    if not args.consent_live:
        print("Live request disabled. Use --consent-live to send audio.")
        return

    key = get_api_key()
    if not key:
        print("Sarvam API key is missing.")
        return

    if not args.audio.is_file():
        print("Audio file not found.")
        return

    try:
        with httpx.Client() as client:
            result = draft_from_audio(
                audio=args.audio.read_bytes(),
                mime="audio/wav",
                locale=args.locale,
                consent=True,
                api_key=key,
                client=client,
            )
        print("Transcript:", result["transcript"])
        print("Language:", result["language"])
        print("Uncertainty:", result["uncertainty"])
        print("Fallback:", result["fallback"])
    except ValueError as exc:
        print("Invalid audio:", exc)


if __name__ == "__main__":
    main()
