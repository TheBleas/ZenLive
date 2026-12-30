<div align="center">

<img src="assets/zenlive_logo.png" width="84" alt="ZenLive logo" />

# ZenLive

**Desktop live-stream and VOD player for Windows with `libmpv`, GPU shaders, and integrated chat.**

[![CI](https://github.com/TheBleas/ZenLive/actions/workflows/ci.yml/badge.svg)](https://github.com/TheBleas/ZenLive/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/TheBleas/ZenLive)](https://github.com/TheBleas/ZenLive/releases/latest)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D4.svg)](#installation)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](requirements.txt)

**[Download `ZenLive_Setup.exe` (Windows Installer)](https://github.com/TheBleas/ZenLive/releases/latest)**

</div>

ZenLive plays Twitch and Kick streams through an embedded `libmpv` video surface (`vo=gpu-next`), supports real-time GLSL upscaling shaders, and includes a built-in chat panel without browser memory overhead.

## Screenshots

| Player, Polls & Chat Composer | Platform Home (OLED Black) |
| :---: | :---: |
| ![ZenLive Player and Chat](docs/screenshots/player_chat.png) | ![ZenLive Home](docs/screenshots/home_oled.png) |

<details>
<summary>Settings & Live Theme Selector (Zen Dark)</summary>

![ZenLive Themes Settings](docs/screenshots/settings_themes.png)

</details>

## Features

- **Video Engine and GPU Shaders:** Powered by `python-mpv` (`vo=gpu-next`, `hwdec=auto-safe`) with selectable scalers (`ewa_lanczossharp`, `ewa_lanczos`, `spline36`, `bilinear`), optional upscaling profiles (`FSRCNNX`, `ArtCNN`, `CAS`), playback speed control, and volume boost up to 200%.
- **Full OLED and QD-OLED Support:** Ships with a true `#000000` **OLED Black** theme across all panels and the Windows 11 title bar, plus a dedicated **OLED / QD-OLED** panel mode in **Settings > General** that tunes `libmpv` with 3-iteration near-black debanding, lower film grain (`16`), `error-diffusion` dithering for dark gradients, and gentler CAS sharpening to prevent halos alongside OLED-tuned AI upscaling recommendations.
- **Stream and Instant VOD Seeking:** Live playback, VOD browsing with automatic resume positions, fast forward/backward VOD seeking without buffering waits (backed by a 6-segment parallel prefetch proxy), live DVR seek support, 30-second clip saving (`.mp4`), and window screenshots (`.png`).
- **Chat Panel:** Live chat via Kick Pusher WebSocket and Twitch IRCv3 WebSocket with VOD chat replay, subscriber badges, native channel and global emotes, 7TV/BTTV/FFZ third-party emotes, polls, pinned messages, announcements, recent-emotes strip, and smart auto-scroll.
- **Offline Channel Mode:** Opening VODs for an offline channel shows the VOD grid alongside that channel's live chat.
- **Themes and Languages:** Five themes (`OLED Black`, `Zen Dark`, `Midnight Blue`, `Soft Light`, `Cyber Slate`) and ten interface languages with live switching.
- **Local Workspace and Encrypted Token Storage:** Account state and preferences stay local in SQLite, with OAuth and session tokens encrypted via Windows DPAPI (`CryptProtectData`).

### GPU Scalers (Best Quality to Lightest)

1. **`ewa_lanczossharp`** (Highest quality): Sharpest edges and clearest detail for text and game HUDs, with the highest GPU load.
2. **`ewa_lanczos`**: Near-identical clarity with slightly softer edges and less ringing.
3. **`spline36`**: Balanced sharpness with lower GPU usage.
4. **`bilinear`** (Lightest): Lowest GPU load, suited for low-power or integrated GPUs.

### Configurable Settings and Toggles

- **Playback and Display (`Settings > General`):** Default stream quality, GPU scaler algorithm, max volume boost (`100%`–`200%`), monitor resolution (`1080p` / `1440p` / `4K`), panel type (`IPS/VA/TN` / `OLED`), and AI upscaling shader profiles (`Off`, `CfL + CAS`, `FSRCNNX`, `ArtCNN`).
- **App Behavior Toggles (`Settings > General` & `Notifications`):**
  - **Auto-reconnect** on dropped streams
  - **Desktop live notifications** (global toggle plus per-channel switches in the **Notifications** tab)
  - **Reopen last channel** on startup
  - **Minimize to system tray** when closing the window
  - **Keep background tabs playing** when switching between open stream tabs
  - **Show/hide chat message input** box
- **In-Player Quick Menu (Gear Icon):** Switch quality, playback speed (`1.0x`–`2.0x`), GPU scaler, upscaling profile, live chat panel visibility, chat input toggle, chat font size, auto or manual chat delay (`0`–`60s`), and `mpv` video stats overlay.

## Installation

### Option 1: Windows Installer (Recommended)

Download **`ZenLive_Setup.exe`** from the [Latest Release](https://github.com/TheBleas/ZenLive/releases/latest). The installer bundles `ZenLive.exe`, `libmpv-2.dll`, GLSL shaders, and portable `Streamlink` so no manual setup is needed.

### Option 2: Running from Source

1. Install **Python 3.10+** (Windows 10/11 64-bit).
2. Download a Windows **`libmpv-2.dll`** build (such as the shinchiro mpv-winbuild releases on SourceForge) and place it in the repository root.
3. Install **Streamlink CLI**:
   ```powershell
   winget install Streamlink.Streamlink
   ```
4. Install Python dependencies and start ZenLive:
   ```powershell
   pip install -r requirements.txt
   python main.py
   ```

Optional TLS client dependency (falls back to `urllib` and `curl.exe` when absent):

```powershell
pip install curl_cffi
```

## Optional OAuth Configuration (`.env`)

ZenLive works out of the box with a local profile and manually added channels. To enable official OAuth sync, copy `.env.example` to `.env` in the repository root (or `%LOCALAPPDATA%\ZenLive\.env` for installed builds):

| Platform | Environment Variables | Redirect URI | Notes |
| :--- | :--- | :--- | :--- |
| **Twitch** | `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET`, `TWITCH_REDIRECT_PORT` | `http://localhost:17563/callback` | Leave `TWITCH_CLIENT_SECRET` blank for Implicit flow, or set it for automatic token refresh. |
| **Kick** | `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET`, `KICK_REDIRECT_PORT` | `http://127.0.0.1:17564/callback` | Uses `user:read channel:read` scopes. |

You can also connect a read-only follow list or optional session token in **Settings** without OAuth developer keys.

## Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Space` | Play / Pause |
| `Left` / `Right` | Seek backward / forward 5 seconds |
| `Up` / `Down` | Volume +5% / -5% |
| `m` | Mute / Unmute |
| `f` or `F11` | Toggle fullscreen (double-clicking video also works) |
| `Esc` | Exit fullscreen or theater mode |
| `t` | Toggle theater mode |
| `u` | Toggle AI upscaling shader |
| `i` | Toggle `mpv` stats overlay |
| `s` | Save screenshot (`Pictures\ZenLive`) |
| `c` | Save 30-second clip (`Pictures\ZenLive`) |

## Building from Source

Ensure `libmpv-2.dll` is present in the repository root, then run `build_exe.bat` (or PyInstaller directly):

```powershell
pip install pyinstaller
pyinstaller ZenLive.spec
```

To build a full Windows installer (`release\ZenLive_Setup.exe` + `release\SHA256SUMS.txt`) with bundled portable Streamlink and `libmpv-2.dll` (requires **Inno Setup 6** and **Streamlink** installed locally):

```powershell
build_installer.bat
```

### SmartScreen and Checksum Verification

Release installers are unsigned unless built with a code-signing certificate, so Windows Defender SmartScreen may show an "Unknown publisher" prompt on first launch. Before running `ZenLive_Setup.exe`, verify its SHA-256 hash against the published `SHA256SUMS.txt`:

```powershell
Get-FileHash .\ZenLive_Setup.exe -Algorithm SHA256
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local test setup and contribution guidelines.

## License

ZenLive is licensed under the **GNU General Public License v3.0** (`GPL-3.0`). See [LICENSE](LICENSE) for full terms and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for shader and library attributions.

## Disclaimer

ZenLive is an independent, non-commercial open-source client. It is not affiliated with, endorsed by, or sponsored by Twitch Interactive, Inc. or Kick Streaming Pty Ltd. All trademarks and brand names belong to their respective owners. Any optional credentials, OAuth tokens, or session cookies provided by the user are stored locally on the user's device and used solely at the user's own discretion.
