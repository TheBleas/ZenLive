"""Database CRUD ve legacy kanallar.json göç birim testleri."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

from auth.auth_service import AuthService
from core.models import ChannelInfo, VodInfo


def test_user_preferences_linked_account_and_vod_crud(db):
    user = db.create_user(
        username="alice",
        display_name="Alice",
        email="alice@example.com",
        password_hash="hash",
        password_salt="salt",
    )
    assert user.id > 0
    assert db.get_user_by_id(user.id).username == "alice"

    # Tercih okuma / güncelleme
    prefs = db.get_or_create_preferences(user.id)
    assert prefs.quality == "En iyi"
    prefs.quality = "1080p60"
    prefs.extra["minimize_to_tray"] = True
    saved_prefs = db.save_preferences(prefs)
    assert saved_prefs.quality == "1080p60"
    assert db.get_or_create_preferences(user.id).extra["minimize_to_tray"] is True

    # Bağlı hesap DPAPI şifreli belirteç saklama
    linked = db.upsert_linked_account(
        user_id=user.id,
        platform="twitch",
        platform_user_id="12345",
        platform_username="alice_tw",
        display_name="Alice TW",
        access_token="secret_tok",
        refresh_token="refresh_tok",
        scopes=["chat:read", "chat:edit"],
    )
    assert linked.access_token == "secret_tok"
    assert db.get_linked_account(user.id, "twitch").refresh_token == "refresh_tok"

    # VOD konumu ve app_state
    db.upsert_vod_position(
        user_id=user.id,
        platform="kick",
        vod_id="vod-1",
        position_seconds=125.5,
        duration_seconds=3600.0,
        channel_slug="elraenn",
        title="Test Yayını",
        url="https://kick.com/elraenn/videos/vod-1",
    )
    assert db.get_vod_position(user.id, "kick", "vod-1") == pytest.approx(125.5)

    db.set_app_state(f"custom_user_{user.id}", "val")
    assert db.get_app_state(f"custom_user_{user.id}") == "val"
    db.delete_app_state(f"custom_user_{user.id}")
    assert db.get_app_state(f"custom_user_{user.id}") is None

    # Silme işlemi kaskad olarak ilişkili kayıtları da temizler
    assert db.delete_user(user.id) is True
    assert db.get_user_by_id(user.id) is None
    assert db.get_linked_account(user.id, "twitch") is None
    assert db.get_vod_position(user.id, "kick", "vod-1") == 0.0


def test_oauth_sync_preserves_manual_and_legacy_channels(db):
    user = db.create_user(username="syncer", display_name="Syncer")
    db.add_manual_channel(user.id, "twitch", "manual_ch", "ManualCh", source="manual")
    db.add_manual_channel(user.id, "twitch", "legacy_ch", "LegacyCh", source="legacy")
    db.upsert_oauth_channels(
        user.id,
        "twitch",
        [ChannelInfo(platform="twitch", channel_slug="oauth_old", display_name="OldOAuth", source="oauth")],
        prune_stale_oauth=True,
    )
    # Yeni OAuth eşitlemesi eski OAuth kanalını siler ama manual/legacy kalır
    db.upsert_oauth_channels(
        user.id,
        "twitch",
        [ChannelInfo(platform="twitch", channel_slug="oauth_new", display_name="NewOAuth", source="oauth")],
        prune_stale_oauth=True,
    )
    slugs = {c.channel_slug for c in db.list_channels(user.id, platform="twitch")}
    assert slugs == {"manual_ch", "legacy_ch", "oauth_new"}


def test_session_expiration_and_revocation(db):
    user = db.create_user(username="sess", display_name="Sess")
    expired = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    valid = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(timespec="seconds")

    db.create_session(user.id, "tok_expired", expired)
    assert db.get_active_session("tok_expired") is None

    db.create_session(user.id, "tok_valid", valid)
    res = db.get_active_session("tok_valid")
    assert res is not None and res[0].id == user.id

    assert db.revoke_session("tok_valid") is True
    assert db.get_active_session("tok_valid") is None


def test_legacy_kanallar_json_migration(db, tmp_path: Path):
    user = db.create_user(username="migr", display_name="Migr")
    legacy_path = tmp_path / "kanallar.json"
    legacy_path.write_text(
        json.dumps(
            {
                "kanallar": ["Elraenn", "Rraenee"],
                "son_kanal": "Elraenn",
                "kalite": "1080p60",
                "olcekleyici": "spline36",
                "ses": 85,
                "vodlar": [
                    {
                        "id": "11111111-1111-1111-1111-111111111111",
                        "ad": "Eski Yayin",
                        "link": "https://kick.com/elraenn/videos/11111111-1111-1111-1111-111111111111",
                    }
                ],
                "vod_konum": {
                    "11111111-1111-1111-1111-111111111111": {
                        "k": 420.0,
                        "s": 3600.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    auth = AuthService(db)
    summary = auth.import_legacy_kanallar(user.id, path=str(legacy_path))
    assert summary["channels"] == 2
    assert summary["vods"] == 1
    assert db.get_channel(user.id, "kick", "elraenn") is not None
    prefs = db.get_or_create_preferences(user.id)
    assert prefs.quality == "1080p60"
    assert prefs.scaler == "spline36"
    assert prefs.volume == 85
    assert db.get_vod_position(
        user.id, "kick", "11111111-1111-1111-1111-111111111111"
    ) == pytest.approx(420.0)
