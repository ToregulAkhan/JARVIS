"""Bug 7: logs/main-startup.log and web-startup.log (stdout of start_bot.bat)
grew without limit; they are rotated by app.prepare_startup before launch."""
from pathlib import Path

from app.logging_utils import rotate_startup_logs


def test_big_log_is_rotated_small_one_kept(tmp_path):
    big, small = tmp_path / "main-startup.log", tmp_path / "web-startup.log"
    big.write_bytes(b"x" * 2000)
    small.write_bytes(b"y" * 10)

    rotate_startup_logs(tmp_path, ("main-startup.log", "web-startup.log"), max_bytes=1000, backups=2)

    assert not big.exists()
    assert (tmp_path / "main-startup.log.1").read_bytes() == b"x" * 2000
    assert small.read_bytes() == b"y" * 10


def test_backups_are_capped(tmp_path):
    log = tmp_path / "main-startup.log"
    for i in range(4):
        log.write_bytes(str(i).encode() * 2000)
        rotate_startup_logs(tmp_path, ("main-startup.log",), max_bytes=1000, backups=2)
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["main-startup.log.1", "main-startup.log.2"]
    assert (tmp_path / "main-startup.log.1").read_bytes()[:1] == b"3"


def test_missing_dir_or_locked_file_never_raises(tmp_path, monkeypatch):
    rotate_startup_logs(tmp_path / "nope", ("main-startup.log",), max_bytes=1, backups=1)
    log = tmp_path / "main-startup.log"
    log.write_bytes(b"x" * 10)

    def locked(self, target):
        raise PermissionError("file is in use by another process")

    monkeypatch.setattr(Path, "replace", locked)
    rotate_startup_logs(tmp_path, ("main-startup.log",), max_bytes=1, backups=1)  # must not raise
    assert log.exists()


def test_prepare_startup_rotates_launcher_logs():
    source = (Path(__file__).resolve().parents[1] / "app" / "prepare_startup.py").read_text(encoding="utf-8")
    main_block = source.split('if __name__ == "__main__":', 1)[1]
    assert "rotate_startup_logs" in main_block
