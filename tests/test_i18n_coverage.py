"""Arayüz metinlerinin seçili dili izlediğini ve hata kararlarının metne bağlı olmadığını doğrular."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from unittest import mock

import pytest

from core.error_text import StreamUnavailableText, TokenRejectedText
from core.i18n import _TRANSLATIONS, get_language, set_language, t
from providers.kick_provider import KickProvider
from providers.twitch_provider import TwitchProvider

ROOT = Path(__file__).resolve().parents[1]
TURKISH = re.compile(r"[çğışöüÇĞİŞÖÜ]")
PLACEHOLDER = re.compile(r"\{(\w+)\}")
# Hiçbir yerden açılmayan geliştirici pencereleri
UNUSED_DIALOGS = {"OAuthSetupDialog", "KickUsernameDialog"}
UNUSED_CONSTANTS = {"_OAUTH_SPECS"}
LOG_CALLS = ("_log.", "self._log.", "logging.getLogger(")


@pytest.fixture(autouse=True)
def _restore_language():
    before = get_language()
    yield
    set_language(before)


def test_every_language_has_the_same_keys_and_placeholders() -> None:
    english = _TRANSLATIONS["en"]
    for code, table in _TRANSLATIONS.items():
        assert set(table) == set(english), code
        for key, text in table.items():
            assert text.strip(), (code, key)
            assert set(PLACEHOLDER.findall(text)) == set(PLACEHOLDER.findall(english[key])), (code, key)


def test_every_used_key_exists() -> None:
    known = set(_TRANSLATIONS["en"])
    for folder in ("ui", "core", "providers"):
        for path in (ROOT / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", getattr(node.func, "attr", "")) in ("t", "_t")
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    assert node.args[0].value in known, f"{path.name}:{node.lineno} {node.args[0].value}"


def _hardcoded_turkish(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and TURKISH.search(node.value)):
            continue
        current, allowed = node, False
        while current in parents and not allowed:
            child, current = current, parents[current]
            if isinstance(current, ast.Expr) and child is node:
                allowed = True  # belge dizgesi
            elif isinstance(current, ast.Call) and ast.unparse(current.func).startswith(LOG_CALLS):
                allowed = True
            elif isinstance(current, (ast.Raise, ast.Compare)):
                allowed = True  # iç hata ve değer karşılaştırması ekrana yazılmaz
            elif isinstance(current, ast.ClassDef) and current.name in UNUSED_DIALOGS:
                allowed = True
            elif isinstance(current, (ast.Assign, ast.AnnAssign)):
                targets = current.targets if isinstance(current, ast.Assign) else [current.target]
                allowed = any(getattr(target, "id", "") in UNUSED_CONSTANTS for target in targets)
        if not allowed:
            found.append(f"{path.name}:{node.lineno} {node.value[:60]!r}")
    return found


def test_ui_has_no_hardcoded_turkish_text() -> None:
    found = [item for path in sorted((ROOT / "ui").rglob("*.py")) for item in _hardcoded_turkish(path)]
    assert found == []


def test_provider_and_core_errors_are_translated() -> None:
    """Arayüze dönen hata alanları (error=, reason=, return, Provider*Error) sabit Türkçe metin taşımaz."""
    found = []
    for folder in ("core", "providers"):
        for path in sorted((ROOT / folder).glob("*.py")):
            if path.name in ("i18n.py", "config.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg in ("error", "reason"):
                    shown = node.value
                elif isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple):
                    shown = node.value
                elif isinstance(node, ast.Call) and getattr(node.func, "id", "").startswith("Provider"):
                    shown = node
                else:
                    continue
                found += [
                    f"{path.name}:{part.lineno} {part.value[:60]!r}"
                    for part in ast.walk(shown)
                    if isinstance(part, ast.Constant) and isinstance(part.value, str) and TURKISH.search(part.value)
                ]
    assert found == []


@pytest.mark.parametrize("provider_cls", [KickProvider, TwitchProvider])
@pytest.mark.parametrize("language", ["en", "tr", "ja"])
def test_offline_stream_is_not_retried_in_any_language(provider_cls, language: str) -> None:
    """Yayın kapalıysa ikinci çözümleme denenmez; karar çevrilen metne bağlı değildir."""
    set_language(language)
    provider = provider_cls()
    module = provider_cls.__module__
    offline = StreamUnavailableText(t("error.stream_offline"))
    try:
        with (
            mock.patch(f"{module}.StreamlinkProxy.start", return_value=(None, offline)),
            mock.patch(f"{module}.StreamlinkProxy.get_direct_url", return_value=(None, "x")) as direct,
        ):
            result = provider.get_stream_url("testkanal", "best")
        assert result.ok is False
        assert result.error == t("error.stream_offline")
        direct.assert_not_called()
    finally:
        provider.close()


def test_rejected_twitch_token_keeps_its_type() -> None:
    from providers.base import ProviderAuthError

    provider = TwitchProvider()
    try:
        with mock.patch.object(provider, "get_followed_channels_with_session", side_effect=ProviderAuthError("x")):
            ok, _count, err = provider.validate_session_token("abc")
        assert ok is False and isinstance(err, TokenRejectedText)
        with mock.patch.object(provider, "get_followed_channels_with_session", side_effect=RuntimeError("ağ")):
            _ok, _count, err = provider.validate_session_token("abc")
        assert not isinstance(err, TokenRejectedText)
    finally:
        provider.close()


@pytest.mark.parametrize("language", list(_TRANSLATIONS))
def test_console_snippets_are_localized(language: str) -> None:
    from ui.widgets import (
        KickFollowImportDialog,
        KickSessionDialog,
        TwitchFollowImportDialog,
        TwitchSessionDialog,
        localize_snippet,
    )

    set_language(language)
    for snippet in (
        KickFollowImportDialog.CONSOLE_EXPORT_SNIPPET,
        KickSessionDialog.TOKEN_SNIPPET,
        TwitchFollowImportDialog.CONSOLE_EXPORT_SNIPPET,
        TwitchSessionDialog.TOKEN_SNIPPET,
    ):
        assert "@@js." in snippet
        code = localize_snippet(snippet)
        assert "@@" not in code
        for key in re.findall(r"@@([a-z_.]+)@@", snippet):
            assert json.dumps(t(key), ensure_ascii=False) in code
