"""Incremental backup and conservative cleanup of numbered copies."""

import fcntl
import os
import re
import shutil
import stat
import tempfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import utils


@contextmanager
def backup_lock() -> Iterator[None]:
    # Keep a stable inode across runs. Removing a lock file can split waiters.
    with (Path.home() / ".mackup-backup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another Mackup backup or cleanup is already running.")
        yield


def identical(a: Path, b: Path) -> bool:
    if a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as left, b.open("rb") as right:
        while True:
            chunk = left.read(128 * 1024)
            if chunk != right.read(128 * 1024):
                return False
            if not chunk:
                return True


def missing(path: Path) -> bool:
    """Do not mistake inaccessible paths for deleted files."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def remove(path: Path) -> None:
    if not path.is_symlink() and path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def skip_dangling_link(path: Path, counts: Counter[str]) -> bool:
    if not path.is_symlink():
        return False
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        counts["skipped_broken_links"] += 1
        print(f"Skipping broken symlink: {path}")
        return True
    return False


def copy_new(src: Path, dst: Path, counts: Counter[str]) -> None:
    # copytree passes the source directory, so relative links resolve against
    # their own parent even when the current working directory is elsewhere.
    def ignore(directory: str, names: list[str]) -> list[str]:
        return [
            name for name in names if skip_dangling_link(Path(directory) / name, counts)
        ]

    if src.is_dir():
        utils.copy(str(src), str(dst), ignore=ignore)
    else:
        utils.copy(str(src), str(dst))


def mirror(src: Path, dst: Path, counts: Counter[str]) -> None:
    """Update one managed path. Never traverse a destination symlink."""
    if skip_dangling_link(src, counts):
        return
    if missing(dst):
        copy_new(src, dst, counts)
        counts["added"] += 1
        return

    if not dst.is_symlink():
        if src.is_dir() and dst.is_dir():
            names = set(os.listdir(src))
            for name in sorted(names):
                mirror(src / name, dst / name, counts)
            # Only prune after all children have been copied successfully.
            for name in set(os.listdir(dst)) - names:
                if missing(src / name):
                    remove(dst / name)
                    counts["removed"] += 1
            if stat.S_IMODE(dst.stat().st_mode) != 0o700:
                dst.chmod(0o700)
                counts["permissions"] += 1
            return
        if src.is_file() and dst.is_file() and identical(src, dst):
            if stat.S_IMODE(dst.stat().st_mode) != 0o600:
                dst.chmod(0o600)
                counts["permissions"] += 1
            else:
                counts["unchanged"] += 1
            return

    # Stage on the same volume so a failed copy leaves the old backup intact.
    tmp = Path(tempfile.mkdtemp(dir=dst.parent, prefix=".mackup-"))
    old = tmp / "old"
    try:
        staged = tmp / "new"
        copy_new(src, staged, counts)
        if (not dst.is_symlink() and dst.is_dir()) != staged.is_dir():
            dst.rename(old)
            try:
                staged.rename(dst)
            except BaseException:
                if missing(dst):
                    old.rename(dst)
                raise
            remove(old)
        else:
            staged.replace(dst)
    finally:
        # A failed rollback must leave the previous backup recoverable.
        if missing(old):
            shutil.rmtree(tmp)
    counts["updated"] += 1


NUMBER = re.compile(r" (?:[2-9]|[1-9][0-9]+)(?=\.[^.]+$|$)")


# macOS SF_DATALESS marks cloud placeholders that should not be downloaded.
SF_DATALESS = 0x40000000


def signature(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_flags", 0) & SF_DATALESS:
        raise ValueError("Not a locally available regular file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def dedup(root: Path, recovery: Path, apply: bool) -> Counter[str]:
    """Keep originals and save verified copies outside the backup before unlinking."""
    counts: Counter[str] = Counter()
    if (
        not root.is_dir()
        or root.resolve() == Path.home().resolve()
        or root.resolve() in recovery.resolve().parents
    ):
        raise ValueError(f"Invalid backup root: {root}")

    def fail(error: OSError) -> None:
        raise error

    for directory, _, files in os.walk(root, onerror=fail):
        for name in sorted(files):
            base = NUMBER.sub("", name)
            if base in ("", ".", "..", name) or NUMBER.search(base):
                continue
            candidate = Path(directory) / name
            original = candidate.with_name(base)
            relative = candidate.relative_to(root)
            source = Path.home() / relative
            try:
                before = signature(candidate), signature(original)
                if not missing(source):
                    status = "source exists"
                elif not identical(candidate, original):
                    status = "different"
                elif not apply:
                    status = "identical"
                else:
                    recovery.mkdir(mode=0o700, parents=True, exist_ok=True)
                    saved = recovery / relative
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    with candidate.open("rb") as src, saved.open("xb") as out:
                        shutil.copyfileobj(src, out)
                        out.flush()
                        os.fsync(out.fileno())
                    shutil.copymode(candidate, saved)
                    if (
                        not identical(saved, original)
                        or not missing(source)
                        or before != (signature(candidate), signature(original))
                    ):
                        status = "changed"
                    else:
                        candidate.unlink()
                        status = "removed"
            except (FileNotFoundError, ValueError):
                status = "unavailable"
            counts[status] += 1
            print(f"{status}: {relative}")
    print(f"{root}: {dict(counts)}")
    if counts["removed"]:
        print(f"Recovery: {recovery}")
    return counts
