"""Command line: ipma-archive --root DIR {fetch [GROUP...],pack,status}"""

import argparse
import fcntl
import logging
import sys
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import sources
from .fetcher import Fetcher, Settings
from .pack import pack
from .store import Store

log = logging.getLogger("ipma_archive")

# A source not checked for this long means its timer stopped or keeps failing.
MAX_CHECK_AGE = {
    "forecasts": timedelta(hours=3),
    "observations": timedelta(hours=3),
    "warnings": timedelta(hours=1),
}
# Data older than this means IPMA stopped updating it (or the format changed).
MAX_FORECAST_ISSUE_AGE = timedelta(hours=36)
MAX_OBSERVATION_AGE = timedelta(hours=4)


def group_of(key: str) -> str:
    if key == sources.LOCATIONS_KEY or key.startswith(sources.AGGREGATE_PREFIX):
        return "forecasts"
    fixed = (
        sources.open_data_forecast_sources()
        + sources.observation_sources()
        + sources.warning_sources()
    )
    for source in fixed:
        if source.key == key:
            return source.group
    return "unknown"


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def cmd_fetch(store: Store, args: argparse.Namespace) -> int:
    settings = Settings(delay=args.delay, retry_pause=args.retry_pause)
    result = Fetcher(store, settings=settings).run(args.groups)
    o = result.outcomes
    log.info(
        "done (%s): %d saved, %d unchanged, %d not modified, %d failed",
        " ".join(args.groups),
        o["saved"],
        o["unchanged"],
        o["not-modified"],
        o["error"],
    )
    for key in result.failed:
        log.error("failed: %s", key)
    return 1 if len(result.failed) > args.max_failures else 0


def cmd_pack(store: Store, args: argparse.Namespace) -> int:
    pack(store, datetime.now(UTC).date())
    return 0


def cmd_status(store: Store, args: argparse.Namespace) -> int:
    """Summarize each group and list problems. Exits 1 if there are any,
    so it can drive an alert."""
    now = datetime.now(UTC)
    problems: list[str] = []
    entries = store.all_latest()
    if not entries:
        print("nothing archived yet")
        return 1

    for group in sources.GROUPS:
        members = [e for e in entries if group_of(e.key) == group]
        if not members:
            problems.append(f"{group}: nothing archived yet")
            continue
        last_check = max(parse_time(e.checked_at) for e in members)
        issued = [e.issued for e in members if e.issued]
        newest = f", newest data {max(issued)}" if issued else ""
        print(
            f"{group}: {len(members)} sources,"
            f" last checked {last_check:%Y-%m-%d %H:%M}Z{newest}"
        )
        for e in members:
            if now - parse_time(e.checked_at) > MAX_CHECK_AGE[group]:
                problems.append(f"{e.key}: not checked since {e.checked_at}")

    for e in entries:
        if e.issued is None:
            continue
        if e.key.startswith(sources.AGGREGATE_PREFIX):
            limit = MAX_FORECAST_ISSUE_AGE
        elif e.key == sources.OBSERVATIONS_KEY:
            limit = MAX_OBSERVATION_AGE
        else:
            continue
        if now - parse_time(e.issued) > limit:
            problems.append(f"{e.key}: data is from {e.issued}")

    for problem in sorted(problems):
        print(f"PROBLEM {problem}")
    return 1 if problems else 0


def lock(stack: ExitStack, path: Path, mode: int) -> bool:
    f = stack.enter_context(open(path, "w"))  # noqa: SIM115 (closed by the stack)
    try:
        fcntl.flock(f, mode)
    except BlockingIOError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ipma-archive", description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="archive directory")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="fetch every source once, save what changed")
    p.add_argument(
        "groups",
        nargs="*",
        choices=sources.GROUPS,
        default=list(sources.GROUPS),
        metavar="GROUP",
        help=f"which sources: {', '.join(sources.GROUPS)} (default: all)",
    )
    p.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    p.add_argument("--retry-pause", type=float, default=60.0)
    p.add_argument(
        "--max-failures",
        type=int,
        default=10,
        help="exit 1 if more sources than this still fail after retrying",
    )
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("pack", help="pack finished days into .tar.zst")
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("status", help="summarize the archive and report problems")
    p.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    args.root.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        # Fetches of different groups run side by side (shared root lock,
        # exclusive group lock); pack waits for all of them.
        if args.command == "fetch":
            lock(stack, args.root / ".lock", fcntl.LOCK_SH)
            for group in sorted(set(args.groups)):
                path = args.root / f".lock-{group}"
                if not lock(stack, path, fcntl.LOCK_EX | fcntl.LOCK_NB):
                    log.error("a %s fetch is already running", group)
                    return 2
        elif args.command == "pack":
            lock(stack, args.root / ".lock", fcntl.LOCK_EX)
        store = stack.enter_context(closing(Store(args.root)))
        return args.func(store, args)
    return 0  # unreachable; keeps mypy happy


if __name__ == "__main__":
    sys.exit(main())
