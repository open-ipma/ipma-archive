"""What gets archived.

Sources are split into groups, each fetched on its own schedule:

- ``forecasts``: the aggregate forecast of every location (its list comes from
  ``locations.json``) and IPMA's documented open-data daily forecasts. Issued
  about twice a day, at different times per location; fetch hourly.
- ``observations``: hourly station readings (a rolling 24-hour window) and the
  station list. Refreshed hourly; fetch hourly.
- ``warnings``: weather warnings, which can change at any time; fetch every
  15 minutes.

Each source has a key, which names it in the state database and in the raw
tree (``raw/<day>/<key>/...``), the URL it is fetched from, and two optional
functions of the body:

- ``issued``: the issue or data time the body carries, for the manifest and
  for staleness checks.
- ``volatile``: top-level fields left out when deciding whether a body is new,
  for files that restamp themselves on every rewrite. The body is always
  stored as served.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

BASE = "https://api.ipma.pt"
LOCATIONS_KEY = "public-data/locations"
AGGREGATE_PREFIX = "public-data/aggregate/"
OBSERVATIONS_KEY = "open-data/observations"

GROUPS = ("forecasts", "observations", "warnings")


def _latest_record_field(name: str) -> Callable[[Any], str | None]:
    """The latest ``name`` among the records of a list, or of ``data``."""

    def issued(data: Any) -> str | None:
        if isinstance(data, dict):
            value = data.get(name)
            if isinstance(value, str):
                return value
            data = data.get("data")
        if isinstance(data, list):
            values = [
                r[name]
                for r in data
                if isinstance(r, dict) and isinstance(r.get(name), str)
            ]
            return max(values) if values else None
        return None

    return issued


def _latest_key(data: Any) -> str | None:
    """Observations are keyed by hour; the newest hour is the data time."""
    return max(data) if isinstance(data, dict) and data else None


@dataclass(frozen=True)
class Source:
    group: str
    key: str
    url: str
    issued: Callable[[Any], str | None] | None = None
    volatile: tuple[str, ...] = field(default=())

    def fingerprint(self, body: bytes) -> str:
        """SHA-256 of the body, or of its JSON without the volatile fields."""
        if not self.volatile:
            return hashlib.sha256(body).hexdigest()
        data = json.loads(body)
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k not in self.volatile}
        canonical = json.dumps(data, sort_keys=True, ensure_ascii=False)
        return "json:" + hashlib.sha256(canonical.encode()).hexdigest()

    def issued_at(self, body: bytes) -> str | None:
        if self.issued is None:
            return None
        try:
            return self.issued(json.loads(body))
        except ValueError:
            return None


# --- forecasts ---------------------------------------------------------------


def locations_source() -> Source:
    return Source(
        "forecasts", LOCATIONS_KEY, f"{BASE}/public-data/forecast/locations.json"
    )


def aggregate_source(global_id: int) -> Source:
    return Source(
        "forecasts",
        f"{AGGREGATE_PREFIX}{global_id}",
        f"{BASE}/public-data/forecast/aggregate/{global_id}.json",
        issued=_latest_record_field("dataUpdate"),
    )


def open_data_forecast_sources() -> list[Source]:
    """IPMA's documented forecast files: a cheap hedge in case the
    undocumented aggregate endpoint changes or goes away."""
    sources = [
        Source(
            "forecasts",
            f"open-data/hp-daily-forecast-day{day}",
            f"{BASE}/open-data/forecast/meteorology/cities/daily/"
            f"hp-daily-forecast-day{day}.json",
            issued=_latest_record_field("dataUpdate"),
        )
        for day in (0, 1, 2)
    ]
    sources.append(
        Source(
            "forecasts",
            "open-data/distrits-islands",
            f"{BASE}/open-data/distrits-islands.json",
        )
    )
    return sources


def parse_location_ids(body: bytes) -> list[int]:
    data = json.loads(body)
    ids = sorted({int(loc["globalIdLocal"]) for loc in data})
    if not ids:
        raise ValueError("locations.json lists no locations")
    return ids


# --- observations and warnings -------------------------------------------------


def observation_sources() -> list[Source]:
    return [
        Source(
            "observations",
            OBSERVATIONS_KEY,
            f"{BASE}/open-data/observation/meteorology/stations/observations.json",
            issued=_latest_key,
        ),
        Source(
            "observations",
            "open-data/stations",
            f"{BASE}/open-data/observation/meteorology/stations/stations.json",
        ),
    ]


def warning_sources() -> list[Source]:
    return [
        Source(
            "warnings",
            "open-data/warnings",
            f"{BASE}/open-data/forecast/warnings/warnings_www.json",
        ),
        Source(
            "warnings",
            "public-data/warnings",
            f"{BASE}/public-data/warnings/warnings_www.json",
            # Restamped on every rewrite, even when no warning changed.
            issued=_latest_record_field("reportDate"),
            volatile=("dataAtualiza",),
        ),
    ]
