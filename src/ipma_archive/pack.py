"""Pack finished days of raw/ into archive/YYYY/YYYY-MM-DD.tar.zst."""

import hashlib
import logging
import os
import shutil
import tarfile
from compression.zstd import CompressionParameter
from datetime import date
from pathlib import Path

from .store import Store

log = logging.getLogger(__name__)

LEVEL = 19


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack_day(store: Store, day_dir: Path) -> Path:
    """Pack one day directory, check the archive reads back identically,
    then delete the directory."""
    day = day_dir.name
    out = store.archive / day[:4] / f"{day}.tar.zst"
    if out.exists():
        raise FileExistsError(f"{out} already exists; not overwriting")
    out.parent.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in day_dir.rglob("*") if p.is_file())
    if any(p.name.endswith(".tmp") for p in files):
        raise RuntimeError(f"{day_dir} has unfinished .tmp files")
    expected = {str(p.relative_to(store.raw)): _digest(p.read_bytes()) for p in files}

    tmp = out.with_name(out.name + ".tmp")
    with tarfile.open(
        tmp, "w:zst", options={CompressionParameter.compression_level: LEVEL}
    ) as tar:
        for p in files:
            tar.add(p, arcname=str(p.relative_to(store.raw)), recursive=False)

    found = {}
    with tarfile.open(tmp, "r:zst") as tar:
        for member in tar:
            if member.isfile():
                f = tar.extractfile(member)
                assert f is not None
                found[member.name] = _digest(f.read())
    if found != expected:
        tmp.unlink()
        raise RuntimeError(f"{out}: archive does not match {day_dir}")

    os.replace(tmp, out)
    shutil.rmtree(day_dir)
    log.info("packed %s: %d files, %d bytes", day, len(files), out.stat().st_size)
    return out


def pack(store: Store, today: date) -> list[Path]:
    """Pack every day before ``today`` (UTC) that is still in raw/."""
    if not store.raw.exists():
        return []
    packed = []
    for day_dir in sorted(store.raw.iterdir()):
        if not day_dir.is_dir():
            continue
        try:
            day = date.fromisoformat(day_dir.name)
        except ValueError:
            continue
        if day < today:
            packed.append(pack_day(store, day_dir))
    return packed
