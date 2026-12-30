"""Tekil yerel çalışma alanı (AuthService.ensure_default_workspace) ve legacy göç testleri."""

from __future__ import annotations

import json
from pathlib import Path

from auth.auth_service import AuthService


def test_ensure_default_workspace_clean_and_idempotent(db):
    auth = AuthService(db)
    assert db.list_users() == []

    # İlk açılışta sıfır veriyle temiz çalışma alanı oluşturulmalı
    ws1 = auth.ensure_default_workspace()
    assert ws1.id > 0
    assert ws1.username == "local"
    assert ws1.display_name == "ZenLive"
    assert db.list_channels(ws1.id) == []
    assert db.list_linked_accounts(ws1.id) == []

    # İkinci açılışta aynı çalışma alanı korunmalı
    auth2 = AuthService(db)
    ws2 = auth2.ensure_default_workspace()
    assert ws2.id == ws1.id
    assert len(db.list_users()) == 1


def test_ensure_default_workspace_preserves_existing_user_and_channels(db):
    existing = db.create_user(
        username="streamer",
        display_name="Streamer",
        email=None,
        password_hash=None,
        password_salt=None,
        auth_provider="local",
    )
    db.add_manual_channel(existing.id, "twitch", "shroud", "shroud")

    auth = AuthService(db)
    ws = auth.ensure_default_workspace()
    assert ws.id == existing.id
    chs = db.list_channels(ws.id)
    assert len(chs) == 1 and chs[0].channel_slug == "shroud"


def test_update_user_theme_and_legacy_import(db, tmp_path: Path):
    auth = AuthService(db)
    ws = auth.ensure_default_workspace()

    updated = auth.update_user_theme(ws.id, "soft_light")
    assert updated is not None and updated.theme_preference == "soft_light"

    legacy_file = tmp_path / "kanallar.json"
    legacy_file.write_text(
        json.dumps({"kanallar": ["elraenn", "jahrein"], "olcekleyici": "spline36"}),
        encoding="utf-8",
    )
    summary = auth.import_legacy_kanallar(ws.id, path=str(legacy_file))
    assert summary["channels"] == 2
    slugs = {c.channel_slug for c in db.list_channels(ws.id, platform="kick")}
    assert slugs == {"elraenn", "jahrein"}
