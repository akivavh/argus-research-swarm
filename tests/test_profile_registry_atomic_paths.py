from __future__ import annotations

import os
from pathlib import Path

from research_swarm.archive import _ExclusiveFileLock
from research_swarm.profiles import ProfileRegistry


def test_profile_write_once_uses_short_sibling_temporary_name(
    tmp_path: Path, monkeypatch
) -> None:
    destination = tmp_path / ("profile-" + "a" * 64 + ".json")
    opened_temporaries: list[Path] = []
    real_open = Path.open

    def recording_open(path, *args, **kwargs):
        if path.parent == destination.parent and path.suffix == ".tmp":
            opened_temporaries.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", recording_open)
    ProfileRegistry._write_once(destination, b"{}\n")

    assert destination.read_bytes() == b"{}\n"
    assert len(opened_temporaries) == 1
    assert destination.name not in opened_temporaries[0].name
    assert len(opened_temporaries[0].name) == len("." + "0" * 32 + ".tmp")


def test_lock_file_byte_is_initialized_only_after_exclusive_acquisition(
    tmp_path: Path, monkeypatch
) -> None:
    events: list[str] = []
    real_write = os.write

    def recording_write(fd: int, value: bytes) -> int:
        events.append("write")
        return real_write(fd, value)

    monkeypatch.setattr(os, "write", recording_write)
    if os.name == "nt":
        import msvcrt

        real_locking = msvcrt.locking

        def recording_locking(fd: int, mode: int, count: int) -> None:
            events.append("unlock" if mode == msvcrt.LK_UNLCK else "lock")
            real_locking(fd, mode, count)

        monkeypatch.setattr(msvcrt, "locking", recording_locking)
    else:
        import fcntl

        real_flock = fcntl.flock

        def recording_flock(fd: int, operation: int) -> None:
            events.append("unlock" if operation & fcntl.LOCK_UN else "lock")
            real_flock(fd, operation)

        monkeypatch.setattr(fcntl, "flock", recording_flock)

    with _ExclusiveFileLock(tmp_path / "fresh.lock"):
        assert events[:2] == ["lock", "write"]

    assert events[-1] == "unlock"
