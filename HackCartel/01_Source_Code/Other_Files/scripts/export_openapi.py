import json
from pathlib import Path

from backend.app.main import app


def main() -> int:
    destination = Path(__file__).resolve().parents[1] / "artifacts" / "openapi.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"OpenAPI exported to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
