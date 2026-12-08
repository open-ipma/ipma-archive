import json
import tarfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import requests

from ipma_archive import sources
from ipma_archive.fetcher import Fetcher, Settings
from ipma_archive.pack import pack
from ipma_archive.store import Store

LOCATIONS = json.dumps(
    [
        {"globalIdLocal": 1110600, "local": "Lisboa"},
        {"globalIdLocal": 1050800, "local": "Proença-a-Nova"},
    ]
).encode()


def aggregate(gid: int, issued: str) -> bytes:
    return json.dumps(
        [
            {
                "globalIdLocal": gid,
                "idPeriodo": 24,
                "dataPrev": "2026-12-08T00:00:00",
                "dataUpdate": issued,
                "tMax": "15.8",
            }
        ]
    ).encode()


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", headers=None):
        self.status_code = status
        self.content = body
        self.headers = headers or {}


class FakeSession:
    """Serves ``routes[url]``: a response, an exception, or a list of them
    consumed in order."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def get(self, url, headers=None, timeout=None):
        self.requests.append((url, dict(headers or {})))
        route = self.routes[url]
        if isinstance(route, list):
            route = route.pop(0)
        if isinstance(route, Exception):
            raise route
        return route


class Clock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def ok(body: bytes, etag: str = '"a"') -> FakeResponse:
    return FakeResponse(200, body, {"ETag": etag, "Content-Type": "application/json"})


def routes(lisboa, proenca, locations=None):
    r = {
        sources.locations_source().url: locations or ok(LOCATIONS),
        sources.aggregate_source(1110600).url: lisboa,
        sources.aggregate_source(1050800).url: proenca,
    }
    for s in sources.open_data_forecast_sources():
        r[s.url] = ok(b'{"dataUpdate": "2026-12-08T06:00:00", "data": []}')
    return r


def make(tmp_path: Path, session: FakeSession, start: datetime | None = None):
    store = Store(tmp_path)
    clock = Clock(start or datetime(2026, 12, 8, 6, 0, tzinfo=UTC))
    settings = Settings(delay=0, retry_pause=0)
    return store, Fetcher(
        store,
        session,  # type: ignore[arg-type]
        settings,
        clock=clock,
        sleep=lambda s: None,
    )


def saved_files(store: Store) -> list[Path]:
    return sorted(p for p in store.raw.rglob("*.json"))


def test_first_run_saves_everything(tmp_path):
    session = FakeSession(
        routes(
            ok(aggregate(1110600, "2026-12-07T19:55:23")),
            ok(aggregate(1050800, "2026-12-07T19:55:23")),
        )
    )
    store, fetcher = make(tmp_path, session)
    result = fetcher.run(["forecasts"])

    assert result.outcomes["saved"] == 2 + 4  # aggregates + open-data
    assert result.failed == []
    # locations.json is saved too, but counted outside the outcomes
    assert len(saved_files(store)) == 1 + 2 + 4
    entry = store.latest("public-data/aggregate/1110600")
    assert entry and entry.issued == "2026-12-07T19:55:23"
    day = store.raw / "2026-12-08"
    manifest = [json.loads(line) for line in (day / "manifest.jsonl").open()]
    assert len(manifest) == 7
    lisboa = next(m for m in manifest if m["key"] == "public-data/aggregate/1110600")
    assert (day / lisboa["path"]).read_bytes() == aggregate(
        1110600, "2026-12-07T19:55:23"
    )
    assert lisboa["headers"]["ETag"] == '"a"'


def test_rewritten_but_identical_file_is_not_saved_again(tmp_path):
    body = aggregate(1110600, "2026-12-07T19:55:23")
    session = FakeSession(
        routes(
            [ok(body, '"a"'), ok(body, '"b"')],
            [ok(aggregate(1050800, "x"), '"c"'), FakeResponse(304)],
        )
    )
    store, fetcher = make(tmp_path, session)
    fetcher.run(["forecasts"])
    n = len(saved_files(store))
    result = fetcher.run(["forecasts"])

    assert len(saved_files(store)) == n
    assert result.outcomes["unchanged"] >= 1
    assert result.outcomes["not-modified"] == 1
    # conditional request carried the stored validator
    proenca_url = sources.aggregate_source(1050800).url
    sent = [h for url, h in session.requests if url == proenca_url]
    assert sent[1]["If-None-Match"] == '"c"'
    # the new ETag of the unchanged file is remembered
    assert store.latest("public-data/aggregate/1110600").etag == '"b"'


def test_new_issue_is_saved(tmp_path):
    session = FakeSession(
        routes(
            [
                ok(aggregate(1110600, "2026-12-07T19:55:23")),
                ok(aggregate(1110600, "2026-12-08T07:54:43"), '"z"'),
            ],
            ok(aggregate(1050800, "x")),
        )
    )
    store, fetcher = make(tmp_path, session)
    fetcher.run(["forecasts"])
    fetcher.run(["forecasts"])
    files = list((store.raw / "2026-12-08/public-data/aggregate/1110600").iterdir())
    assert len(files) == 2
    assert store.latest("public-data/aggregate/1110600").issued == "2026-12-08T07:54:43"


def test_failures_are_retried_then_reported(tmp_path):
    boom = requests.ConnectionError("connect timeout")
    session = FakeSession(
        routes(
            [boom, ok(aggregate(1110600, "x"))],  # recovers on retry
            [boom, boom],  # never recovers
        )
    )
    store, fetcher = make(tmp_path, session)
    result = fetcher.run(["forecasts"])
    assert result.failed == ["public-data/aggregate/1050800"]
    assert store.latest("public-data/aggregate/1110600") is not None


@pytest.mark.parametrize(
    "bad",
    [
        FakeResponse(500, b"oops"),
        FakeResponse(200, b"<html>maintenance</html>"),
        FakeResponse(200, b""),
    ],
)
def test_bad_responses_are_not_archived(tmp_path, bad):
    session = FakeSession(routes(ok(aggregate(1110600, "x")), [bad, bad]))
    store, fetcher = make(tmp_path, session)
    result = fetcher.run(["forecasts"])
    assert result.failed == ["public-data/aggregate/1050800"]
    assert store.latest("public-data/aggregate/1050800") is None


def test_falls_back_to_known_locations(tmp_path):
    session = FakeSession(
        routes(ok(aggregate(1110600, "x")), ok(aggregate(1050800, "y")))
    )
    _store, fetcher = make(tmp_path, session)
    fetcher.run(["forecasts"])
    session.routes[sources.locations_source().url] = FakeResponse(503)
    result = fetcher.run(["forecasts"])
    assert result.outcomes["unchanged"] == 2 + 4


def test_pack_moves_past_days_into_archive(tmp_path):
    session = FakeSession(
        routes(ok(aggregate(1110600, "x")), ok(aggregate(1050800, "y")))
    )
    store, fetcher = make(tmp_path, session)
    fetcher.run(["forecasts"])
    originals = {
        str(p.relative_to(store.raw)): p.read_bytes()
        for p in store.raw.rglob("*")
        if p.is_file()
    }

    assert pack(store, date(2026, 12, 8)) == []  # today stays
    out = pack(store, date(2026, 12, 9))
    assert out == [store.archive / "2026" / "2026-12-08.tar.zst"]
    assert not (store.raw / "2026-12-08").exists()
    with tarfile.open(out[0], "r:zst") as tar:
        packed = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
    assert packed == originals


def test_issued():
    agg = sources.aggregate_source(1)
    assert agg.issued_at(aggregate(1, "2026-12-08T07:54:43")) == "2026-12-08T07:54:43"
    assert agg.issued_at(b"[]") is None
    assert agg.issued_at(b"nope") is None
    day0 = sources.open_data_forecast_sources()[0]
    assert day0.issued_at(b'{"dataUpdate": "t", "data": []}') == "t"
    obs = sources.observation_sources()[0]
    assert obs.issued_at(OBSERVATIONS) == "2026-12-08T06:00"
    pub = sources.warning_sources()[1]
    assert pub.issued_at(warnings("06:46")) == "2026-12-08T00:46:50"


OBSERVATIONS = json.dumps(
    {
        "2026-12-08T05:00": {"1210881": {"temperatura": 9.1}},
        "2026-12-08T06:00": {"1210881": None},
    }
).encode()


def warnings(stamp: str, level: str = "green") -> bytes:
    return json.dumps(
        {
            "owner": "IPMA",
            "dataAtualiza": f"2026-12-08T{stamp}:01.774638",
            "data": [
                {
                    "idAreaAviso": "AOC",
                    "awarenessLevelID": level,
                    "reportDate": "2026-12-08T00:46:50",
                }
            ],
        }
    ).encode()


def other_routes(pub_warnings, observations=None):
    obs, stations = sources.observation_sources()
    open_w, pub_w = sources.warning_sources()
    return {
        obs.url: observations or ok(OBSERVATIONS),
        stations.url: ok(b"[]"),
        open_w.url: ok(b"[]"),
        pub_w.url: pub_warnings,
    }


def test_restamped_warnings_are_not_saved_again(tmp_path):
    session = FakeSession(
        other_routes(
            [
                ok(warnings("06:31")),
                ok(warnings("06:46")),  # only dataAtualiza differs
                ok(warnings("07:01", level="yellow")),  # a real change
            ]
        )
    )
    store, fetcher = make(tmp_path, session)
    for _ in range(3):
        fetcher.run(["warnings"])
    saved = sorted((store.raw / "2026-12-08/public-data/warnings").iterdir())
    assert len(saved) == 2
    # bodies are kept as served, stamps included
    assert saved[0].read_bytes() == warnings("06:31")
    assert saved[1].read_bytes() == warnings("07:01", level="yellow")


def test_groups_fetch_only_their_sources(tmp_path):
    session = FakeSession(other_routes(ok(warnings("06:31"))))
    store, fetcher = make(tmp_path, session)
    result = fetcher.run(["observations"])
    assert result.outcomes["saved"] == 2
    urls = {url for url, _ in session.requests}
    assert urls == {s.url for s in sources.observation_sources()}
    assert store.latest(sources.OBSERVATIONS_KEY).issued == "2026-12-08T06:00"


def test_status(tmp_path, capsys):
    from ipma_archive import main as cli

    now = datetime.now(UTC).replace(microsecond=0)
    hour = now.strftime("%Y-%m-%dT%H:00")
    obs = json.dumps({hour: {}}).encode()
    issued = now.strftime("%Y-%m-%dT%H:%M:%S")
    r = routes(
        ok(aggregate(1110600, issued)), ok(aggregate(1050800, "2026-01-01T00:00:00"))
    )
    r.update(other_routes(ok(warnings("06:31")), ok(obs)))
    store, fetcher = make(tmp_path, FakeSession(r), start=now)
    fetcher.run()
    store.close()

    assert cli.main(["--root", str(tmp_path), "status"]) == 1
    out = capsys.readouterr().out
    problems = [line for line in out.splitlines() if line.startswith("PROBLEM")]
    assert problems == [
        "PROBLEM public-data/aggregate/1050800: data is from 2026-01-01T00:00:00"
    ]
