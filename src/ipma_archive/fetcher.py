"""One archiving run: fetch every source of some groups once, save what
changed."""

import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import requests

from . import sources
from .sources import Source
from .store import Store

log = logging.getLogger(__name__)

USER_AGENT = "ipma-archive/0.1"
# Headers worth keeping next to each body.
KEEP_HEADERS = ("Content-Type", "Date", "ETag", "Last-Modified", "Content-Length")


@dataclass
class Settings:
    delay: float = 0.5  # seconds between requests; IPMA drops bursts
    timeout: tuple[float, float] = (15.0, 60.0)  # connect, read
    retry_pause: float = 60.0  # before the second pass over failures
    retries: int = 1  # extra passes over the sources that failed


@dataclass
class RunResult:
    outcomes: Counter[str] = field(default_factory=Counter)
    failed: list[str] = field(default_factory=list)


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


class Fetcher:
    def __init__(
        self,
        store: Store,
        session: requests.Session | None = None,
        settings: Settings | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.store = store
        self.settings = settings or Settings()
        self.clock = clock
        self.sleep = sleep
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = USER_AGENT
        self.session = session
        self.run_at = clock()

    def fetch_one(self, source: Source) -> tuple[str, bytes | None]:
        """Fetch a source; save it if new. Returns (outcome, body)."""
        latest = self.store.latest(source.key)
        headers = {}
        if latest and latest.etag:
            headers["If-None-Match"] = latest.etag
        if latest and latest.last_modified:
            headers["If-Modified-Since"] = latest.last_modified

        fetched_at = self.clock()
        started = time.monotonic()
        try:
            resp = self.session.get(
                source.url, headers=headers, timeout=self.settings.timeout
            )
            elapsed = int((time.monotonic() - started) * 1000)
        except requests.RequestException as exc:
            self.store.log(
                self.run_at, source.key, fetched_at, "error", error=repr(exc)
            )
            log.warning("%s: %s", source.key, exc)
            return "error", None

        if resp.status_code == 304 and latest:
            self.store.touch(source.key, fetched_at)
            self.store.log(
                self.run_at,
                source.key,
                fetched_at,
                "not-modified",
                status=304,
                sha256=latest.sha256,
                elapsed_ms=elapsed,
            )
            return "not-modified", None

        body = resp.content
        error = None
        if resp.status_code != 200:
            error = f"HTTP {resp.status_code}"
        elif not body.strip():
            error = "empty body"
        else:
            try:
                json.loads(body)
            except ValueError:
                error = "body is not JSON"
        if error:
            self.store.log(
                self.run_at,
                source.key,
                fetched_at,
                "error",
                status=resp.status_code,
                error=error,
                elapsed_ms=elapsed,
            )
            log.warning("%s: %s", source.key, error)
            return "error", None

        sha = hashlib.sha256(body).hexdigest()
        fingerprint = source.fingerprint(body)
        kept = {h: resp.headers[h] for h in KEEP_HEADERS if h in resp.headers}
        if latest and latest.fingerprint == fingerprint:
            # The server rewrites files (new ETag, Last-Modified) without
            # changing them, so only the content says what's new.
            self.store.touch(source.key, fetched_at, kept)
            outcome = "unchanged"
        else:
            issued = source.issued_at(body)
            self.store.save(
                source.key,
                source.url,
                body,
                sha,
                fingerprint,
                kept,
                resp.status_code,
                fetched_at,
                issued,
            )
            log.info("%s: saved (issued %s)", source.key, issued)
            outcome = "saved"
        self.store.log(
            self.run_at,
            source.key,
            fetched_at,
            outcome,
            status=resp.status_code,
            sha256=sha,
            elapsed_ms=elapsed,
        )
        return outcome, body

    def location_ids(self) -> list[int]:
        """Location IDs from a fresh locations.json, or else the ones
        already archived."""
        loc = sources.locations_source()
        _, body = self.fetch_one(loc)
        self.sleep(self.settings.delay)
        if body is not None:
            return sources.parse_location_ids(body)
        known = self.store.all_latest(sources.AGGREGATE_PREFIX)
        ids = sorted(int(entry.key.rsplit("/", 1)[1]) for entry in known)
        if not ids:
            raise RuntimeError("locations.json unavailable and no known locations")
        log.warning("using %d previously archived location IDs", len(ids))
        return ids

    def plan(self, groups: Iterable[str]) -> list[Source]:
        todo: list[Source] = []
        for group in groups:
            if group == "forecasts":
                todo += [sources.aggregate_source(i) for i in self.location_ids()]
                todo += sources.open_data_forecast_sources()
            elif group == "observations":
                todo += sources.observation_sources()
            elif group == "warnings":
                todo += sources.warning_sources()
            else:
                raise ValueError(f"unknown group {group!r}")
        return todo

    def run(self, groups: Iterable[str] = sources.GROUPS) -> RunResult:
        result = RunResult()
        todo = self.plan(groups)
        log.info("fetching %d sources", len(todo))

        for attempt in range(self.settings.retries + 1):
            if attempt:
                log.info(
                    "retrying %d failed sources in %.0fs",
                    len(todo),
                    self.settings.retry_pause,
                )
                self.sleep(self.settings.retry_pause)
            failed = []
            for source in todo:
                outcome, _ = self.fetch_one(source)
                if outcome == "error":
                    failed.append(source)
                else:
                    result.outcomes[outcome] += 1
                self.sleep(self.settings.delay)
            todo = failed
            if not todo:
                break

        result.failed = [s.key for s in todo]
        result.outcomes["error"] = len(todo)
        return result
