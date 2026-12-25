import os
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest

from mackup.backup import backup_lock, dedup, mirror


def snapshot(root):
    return {
        p.relative_to(root): (
            p.stat().st_ino,
            p.stat().st_mtime_ns,
            p.stat().st_ctime_ns,
        )
        for p in [root, *root.rglob("*")]
    }


def test_mirror(tmp_path):
    src, dst = tmp_path / "source", tmp_path / "backup"
    src.mkdir()
    (src / "file").write_text("old")
    (src / "sub").mkdir()
    (src / "sub" / "keep").write_text("keep")
    mirror(src, dst, Counter())
    before = snapshot(dst)
    counts = Counter()
    mirror(src, dst, counts)
    assert before == snapshot(dst)
    assert counts == {"unchanged": 2}
    (src / "file").write_text("new")
    (dst / "extra").write_text("obsolete")
    mirror(src, dst, Counter())
    assert (dst / "file").read_text() == "new"
    assert not (dst / "extra").exists()
    assert snapshot(dst)[Path("sub/keep")] == before[Path("sub/keep")]
    (dst / "file").chmod(0o644)
    inode = (dst / "file").stat().st_ino
    mirror(src, dst, Counter())
    assert (dst / "file").stat().st_mode & 0o777 == 0o600
    assert (dst / "file").stat().st_ino == inode


def test_copy_failure_and_type_changes(tmp_path):
    src, dst = tmp_path / "source", tmp_path / "backup"
    src.write_text("new")
    dst.write_text("old")
    with patch("mackup.backup.utils.copy", side_effect=PermissionError):
        with pytest.raises(PermissionError):
            mirror(src, dst, Counter())
    assert dst.read_text() == "old"
    src.unlink()
    src.mkdir()
    mirror(src, dst, Counter())
    assert dst.is_dir()
    src.rmdir()
    src.write_text("new")
    mirror(src, dst, Counter())
    assert dst.read_text() == "new"
    dst.unlink()
    other = tmp_path / "other"
    other.write_text("untouched")
    dst.symlink_to(other)
    mirror(src, dst, Counter())
    assert not dst.is_symlink()
    assert other.read_text() == "untouched"


def test_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    with backup_lock():
        with pytest.raises(SystemExit):
            with backup_lock():
                pass
    with backup_lock():
        pass


def test_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root, recovery = tmp_path / "backup", tmp_path / "recovery"
    root.mkdir()
    for name in ["a.cfg", "a 2.cfg", "a 3.cfg", "x", "x 10", "alone 2"]:
        (root / name).write_text("same")
    (root / "a 4.cfg").write_text("diff")
    (root / "a 5.cfg").symlink_to(root / "a.cfg")
    (tmp_path / "a 3.cfg").touch()
    before = snapshot(root)
    assert dedup(root, recovery, False)["identical"] == 2
    assert before == snapshot(root)
    assert not recovery.exists()
    assert dedup(root, recovery, True)["removed"] == 2
    for name in ["a 2.cfg", "x 10"]:
        assert not (root / name).exists()
        assert (recovery / name).read_text() == "same"
    assert set(os.listdir(root)) == {
        "a.cfg",
        "a 3.cfg",
        "a 4.cfg",
        "a 5.cfg",
        "x",
        "alone 2",
    }


@pytest.mark.parametrize("initial", ["new", "existing", "replace_file"])
def test_broken_links_do_not_abort_backup(tmp_path, initial, capsys):
    src, dst = tmp_path / "agents", tmp_path / "backup"
    links = src / "skills"
    links.mkdir(parents=True)
    (links / "broken").symlink_to("../../gone")
    target = tmp_path / "available"
    target.mkdir()
    (target / "SKILL.md").write_text("current")
    (links / "working").symlink_to("../../available")
    old = dst / "skills/broken/SKILL.md"
    if initial == "existing":
        old.parent.mkdir(parents=True)
        old.write_text("last good")
    elif initial == "replace_file":
        dst.write_text("old file")
    counts = Counter()
    mirror(src, dst, counts)
    assert counts["skipped_broken_links"] == 1
    assert str(links / "broken") in capsys.readouterr().out
    assert (dst / "skills/working/SKILL.md").read_text() == "current"
    if initial == "existing":
        assert old.read_text() == "last good"
    else:
        assert not old.parent.exists()
    before = snapshot(dst)
    mirror(src, dst, counts)
    assert snapshot(dst) == before
    assert counts["skipped_broken_links"] == 2
    (tmp_path / "gone").mkdir()
    (tmp_path / "gone/SKILL.md").write_text("recovered")
    mirror(src, dst, counts)
    assert old.read_text() == "recovered"
