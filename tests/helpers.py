"""Test helpers. Imported with `from helpers import ...`."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "shelly"


class FakeClock:
    def __init__(self, mono: float = 1000.0,
                 wall: datetime = datetime(2026, 11, 29, 7, 0, tzinfo=UTC)):
        self._mono = mono
        self._wall = wall

    def monotonic(self) -> float:
        return self._mono

    def now(self) -> datetime:
        return self._wall

    def advance(self, seconds: float) -> None:
        """Advances both monotonic time and wall clock."""
        self._mono += seconds
        self._wall += timedelta(seconds=seconds)

    def jump_wall(self, seconds: float) -> None:
        """Advances only the wall clock."""
        self._wall += timedelta(seconds=seconds)


@dataclass(frozen=True)
class Recorded:
    time: str
    retain: bool
    topic: str
    payload: bytes


def load_fixture(name: str) -> list[Recorded]:
    """Reads tests/fixtures/shelly/<name>.tsv (time, retain, topic, payload)."""
    records = []
    text = (FIXTURES / f"{name}.tsv").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        time_, retain, topic, payload = line.split("\t", 3)
        records.append(Recorded(time_, retain == "1", topic, payload.encode("utf-8")))
    return records
