# -*- mode: python ; coding: utf-8 -*-
"""ZenLive PyInstaller derleme dosyası (pyinstaller ZenLive.spec)."""

import os
import sys
from PyInstaller.utils.hooks import collect_all

ROOT_DIR = os.path.abspath(SPECPATH)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# assets/zenlive.ico ve assets/zenlive_logo.png yoksa derleme öncesi üret
ASSETS_DIR = os.path.join(ROOT_DIR, "assets")
ICON_PATH = os.path.join(ASSETS_DIR, "zenlive.ico")
try:
    from assets.logo_assets import ensure_app_icons

    _, ICON_PATH = ensure_app_icons(ASSETS_DIR)
except Exception as exc:
    print(f"[ZenLive.spec] Uygulama simgesi otomatik üretilemedi: {exc}")

if not os.path.isfile(ICON_PATH):
    ICON_PATH = None

datas = []
binaries = []
hiddenimports = [
    "PIL._tkinter_finder",
    "sqlite3",
    "ctypes.wintypes",
    "http.server",
    "urllib.request",
    "ssl",
    "httpx",
    "httpcore",
    "h2",
    "hpack",
    "hyperframe",
    "orjson",
    "core.config",
    "core.display",
    "core.models",
    "core.database",
    "core.proxy",
    "core.player",
    "core.poller",
    "core.updater",
    "auth.security",
    "auth.oauth_server",
    "auth.platform_oauth",
    "auth.auth_service",
    "providers.base",
    "providers.ws_client",
    "providers.kick_provider",
    "providers.twitch_provider",
    "providers.third_party_emotes",
    "providers.registry",
    "themes.theme_manager",
    "assets.logo_assets",
    "assets.media_cache",
    "ui.widgets",
    "ui.topbar",
    "ui.tray",
    "ui.updates",
    "ui.vod_panel",
    "ui.home_view",
    "ui.settings_view",
    "ui.player",
    "ui.player.fullscreen",
    "ui.player.controls_bar",
    "ui.player.settings_popover",
    "ui.player.sidebar_list",
    "ui.player.chat_pane",
    "ui.player.live_dvr",
    "ui.player.tabs",
    "ui.player.view",
    "ui.player_view",
    "ui.app",
]

# CustomTkinter tema/varlık dosyalarını eksiksiz topla
ctk_datas, ctk_binaries, ctk_hidden = collect_all("customtkinter")
datas += ctk_datas
binaries += ctk_binaries
hiddenimports += ctk_hidden

# HTTP/2 istemci yığını ve orjson ikili/alt modüllerini topla
for _pkg in ("httpx", "httpcore", "h2", "hpack", "hyperframe", "orjson"):
    try:
        _pkg_datas, _pkg_binaries, _pkg_hidden = collect_all(_pkg)
        datas += _pkg_datas
        binaries += _pkg_binaries
        hiddenimports += _pkg_hidden
    except Exception:
        pass

# İsteğe bağlı curl_cffi ve pystray kuruluysa pakete dahil et
for _opt_pkg in ("curl_cffi", "pystray"):
    try:
        _opt_datas, _opt_binaries, _opt_hidden = collect_all(_opt_pkg)
        datas += _opt_datas
        binaries += _opt_binaries
        hiddenimports += _opt_hidden
    except Exception:
        pass

# GLSL shader dosyaları -> shaders/
_shaders_dir = os.path.join(ROOT_DIR, "shaders")
if os.path.isdir(_shaders_dir):
    for shader_name in sorted(os.listdir(_shaders_dir)):
        if shader_name.lower().endswith(".glsl"):
            shader_src = os.path.join(_shaders_dir, shader_name)
            if os.path.isfile(shader_src):
                datas.append((shader_src, "shaders"))
else:
    print(f"[ZenLive.spec] UYARI: Shader klasörü bulunamadı: {_shaders_dir}")

# assets/ dizini (ikonlar ve kaynaklar) -> assets/
if os.path.isdir(ASSETS_DIR):
    for entry in os.listdir(ASSETS_DIR):
        full = os.path.join(ASSETS_DIR, entry)
        if os.path.isfile(full) and not entry.endswith((".py", ".pyc")):
            datas.append((full, "assets"))

# libmpv-2.dll (veya alternatif libmpv DLL'si) -> paket kökü (.)
dll_found = False
for dll_name in ("libmpv-2.dll", "mpv-2.dll", "libmpv.dll", "mpv-1.dll"):
    dll_src = os.path.join(ROOT_DIR, dll_name)
    if os.path.isfile(dll_src):
        binaries.append((dll_src, "."))
        dll_found = True
        break
if not dll_found:
    print("[ZenLive.spec] UYARI: libmpv-2.dll proje kökünde bulunamadı.")

block_cipher = None

runtime_hooks = []
if os.environ.get("ZENLIVE_PUBLIC_RELEASE") == "1":
    _pub_hook = os.path.join(ROOT_DIR, "installer", "rthook_public_release.py")
    if os.path.isfile(_pub_hook):
        runtime_hooks.append(_pub_hook)

a = Analysis(
    [os.path.join(ROOT_DIR, "main.py")],
    pathex=[ROOT_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=runtime_hooks,
    excludes=["pytest", "unittest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

VERSION_INFO_PATH = os.path.join(ROOT_DIR, "installer", "version_info.txt")
if not os.path.isfile(VERSION_INFO_PATH):
    VERSION_INFO_PATH = None

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ZenLive",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=VERSION_INFO_PATH,
    icon=ICON_PATH,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ZenLive",
)
