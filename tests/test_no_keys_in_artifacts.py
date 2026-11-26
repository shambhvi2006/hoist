"""artifacts/ must never contain keys (spec section 5)."""
import re
from pathlib import Path

ARTIFACTS = Path(__file__).resolve().parents[1] / "artifacts"
PATTERN = re.compile(r"ser\.[A-Za-z0-9]{6,}|Api-Key\s+\S{6,}|sk-[A-Za-z0-9_\-]{6,}")


def test_no_keys_in_artifacts():
    hits = []
    for p in ARTIFACTS.rglob("*"):
        if p.is_file():
            text = p.read_text(errors="ignore")
            if PATTERN.search(text):
                hits.append(str(p))
    assert not hits, f"possible keys in: {hits}"
