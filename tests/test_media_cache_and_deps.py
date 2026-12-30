"""Disk görsel önbellek temizleyici ve çalışma zamanı bağımlılık tanılaması birim testleri."""

from __future__ import annotations

import os
import time
from pathlib import Path

from assets.media_cache import MediaCache, prune_disk_cache
from core.config import diagnose_runtime_dependencies, set_portable_bin_dir


def test_disk_cache_prune_by_age_and_size_lru(tmp_path: Path):
    cache_dir = tmp_path / "img_cache"
    cache_dir.mkdir()
    now = 1_700_000_000.0

    # 1) 14 günden eski dosya silinmeli
    expired_f = cache_dir / "expired.png"
    expired_f.write_bytes(b"a" * 100)
    os.utime(expired_f, (now - 15 * 86400, now - 15 * 86400))

    # 2) Boyut limitini aşan en eski dosyalar LRU sırasıyla silinmeli
    older_f = cache_dir / "older.png"
    older_f.write_bytes(b"b" * 1200)
    os.utime(older_f, (now - 200, now - 200))

    newer_f = cache_dir / "newer.png"
    newer_f.write_bytes(b"c" * 1200)
    os.utime(newer_f, (now - 10, now - 10))

    summary = prune_disk_cache(str(cache_dir), max_bytes=1500, max_age_days=14.0, now=now)
    assert summary["removed_expired"] == 1
    assert summary["removed_oversize"] == 1
    assert not expired_f.exists()
    assert not older_f.exists()
    assert newer_f.exists()


def test_media_cache_manual_prune_closes_cleanly(tmp_path: Path):
    mc = MediaCache(disk_dir=str(tmp_path / "mc"), auto_prune=False)
    try:
        p = tmp_path / "mc" / "sample.png"
        p.write_bytes(b"x" * 2000)
        res = mc.prune_disk_cache(max_bytes=500)
        assert res["removed_oversize"] == 1
        assert not p.exists()
    finally:
        mc.close()


def test_runtime_dependency_diagnostics_missing_and_portable(tmp_path: Path, monkeypatch):
    empty_dir = tmp_path / "empty_bin"
    empty_dir.mkdir()
    missing_diag = diagnose_runtime_dependencies([str(empty_dir)], check_system_path=False)
    assert not missing_diag["streamlink_ok"]
    assert not missing_diag["mpv_ok"]
    assert set(missing_diag["missing"]) == {"streamlink", "libmpv-2.dll"}
    assert "winget install Streamlink.Streamlink" in missing_diag["winget_cmd"]

    portable_dir = tmp_path / "portable_bin"
    portable_dir.mkdir()
    (portable_dir / "streamlink.exe").write_bytes(b"stub")
    (portable_dir / "libmpv-2.dll").write_bytes(b"stub")

    env_file = tmp_path / ".env"
    monkeypatch.delenv("PORTABLE_BIN_DIR", raising=False)
    set_portable_bin_dir(str(portable_dir), env_path=str(env_file))

    ok_diag = diagnose_runtime_dependencies([str(portable_dir)], check_system_path=False)
    assert ok_diag["streamlink_ok"] is True
    assert ok_diag["mpv_ok"] is True
    assert ok_diag["missing"] == []
    assert os.path.abspath(ok_diag["portable_dir"]) == os.path.abspath(str(portable_dir))
