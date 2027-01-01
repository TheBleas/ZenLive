"""Bölüm 5 dağıtım güvenliği, sürüm bilgisi, SHA-256 ve .env.example testleri."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from core.config import ALLOWED_ENV_KEYS, APP_VERSION
from installer.release_checksums import compute_sha256, write_sha256_manifest


def test_version_info_spec_installer_and_sha256_generator(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    assert APP_VERSION == "1.0.4"

    ver_path = root / "installer" / "version_info.txt"
    ver_src = ver_path.read_text(encoding="utf-8")
    ast.parse(ver_src)
    for token in ("OriginalFilename", "ZenLive.exe", "ProductName", "FileVersion", "ProductVersion", "1.0.4"):
        assert token in ver_src

    spec_src = (root / "ZenLive.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_src)
    exe_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "EXE"
    ]
    assert len(exe_calls) == 1
    assert any(kw.arg == "version" for kw in exe_calls[0].keywords)

    iss_src = (root / "installer" / "ZenLive.iss").read_text(encoding="utf-8")
    for directive in (
        "1.0.4",
        "VersionInfoVersion",
        "VersionInfoCompany",
        "VersionInfoProductName",
        "SignedUninstaller=yes",
    ):
        assert directive in iss_src

    # SHA-256 oluşturucu doğruluğu ve derleme betiklerinden çağrılması
    sample = tmp_path / "ZenLive_Setup.exe"
    payload = b"zenlive-installer-test-payload"
    sample.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()
    assert compute_sha256(sample) == expected_sha

    manifest = write_sha256_manifest([sample], tmp_path / "SHA256SUMS.txt")
    assert manifest.read_text(encoding="utf-8") == f"{expected_sha}  ZenLive_Setup.exe\n"

    setup_bat = (root / "build_installer.bat").read_text(encoding="utf-8")
    exe_bat = (root / "build_exe.bat").read_text(encoding="utf-8")
    assert "release_checksums.py" in setup_bat
    assert "SHA256SUMS.txt" in setup_bat
    assert "release_checksums.py" in exe_bat
    assert "SHA256SUMS.txt" in exe_bat


def test_env_example_documents_localappdata_path_for_packaged_builds() -> None:
    root = Path(__file__).resolve().parent.parent
    env_example = (root / ".env.example").read_text(encoding="utf-8")

    assert r"%LOCALAPPDATA%\ZenLive\.env" in env_example
    assert "NOT read" in env_example

    for raw_line in env_example.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, _val = line.partition("=")
        assert key.strip() in ALLOWED_ENV_KEYS
