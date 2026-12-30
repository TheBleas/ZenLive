# ZenLive

ZenLive is a desktop live-stream and VOD player for Windows. It plays Twitch and Kick broadcasts through an embedded `libmpv` video surface (`vo=gpu-next`), supports real-time GLSL upscaling shaders, and includes a built-in chat panel.

## Features

- **Video Engine and GPU Shaders:** Powered by `python-mpv` (`vo=gpu-next`, `hwdec=auto-safe`) with selectable scalers (`ewa_lanczossharp`, `ewa_lanczos`, `spline36`, `bilinear`), optional upscaling profiles (`FSRCNNX`, `ArtCNN`, `CAS`), playback speed control, and volume boost up to 200%.
- **Stream and VOD Playback:** Live playback, VOD browsing with automatic resume positions, live DVR seek support, instant 30-second clip saving (`.mp4`), and scaled window screenshots (`.png`).
- **Chat Panel:** Live chat via Kick Pusher WebSocket and Twitch IRCv3 WebSocket with VOD chat replay, subscriber badges, native channel/global emotes, 7TV/BTTV/FFZ third-party emotes, polls, pinned messages, announcements, recent-emotes strip, and smart auto-scroll.
- **Offline Channel Mode:** Opening VODs for an offline channel displays the VOD list alongside that channel's live chat.
- **Themes and Languages:** Five built-in themes (`OLED Black`, `Zen Dark`, `Midnight Blue`, `Soft Light`, `Cyber Slate`) and ten interface languages with live switching.
- **Local Workspace and Encrypted Token Storage:** Account state and preferences are stored locally in SQLite, with OAuth/session tokens encrypted using Windows DPAPI (`CryptProtectData`).

## Requirements (Running from Source)

1. **Python 3.10+** (Windows 10/11 64-bit)
2. **`libmpv-2.dll`:** Download a Windows `libmpv` build (such as the shinchiro mpv-winbuild releases on SourceForge) and place `libmpv-2.dll` in the repository root.
3. **Streamlink CLI:** Install Streamlink so stream URLs can be resolved:
   ```powershell
   winget install Streamlink.Streamlink
   ```

## Installation and Running

```powershell
pip install -r requirements.txt
python main.py
```

Optional TLS client dependency (falls back to `urllib` and `curl.exe` when absent):

```powershell
pip install curl_cffi
```

## Optional OAuth Configuration (`.env`)

ZenLive works out of the box with a local profile and manually added channels. If you want official OAuth sync, copy `.env.example` to `.env` in the repository root (or `%LOCALAPPDATA%\ZenLive\.env` for installed builds):

| Platform | Environment Variables | Redirect URI | Notes |
| :--- | :--- | :--- | :--- |
| **Twitch** | `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET`, `TWITCH_REDIRECT_PORT` | `http://localhost:17563/callback` | Leave `TWITCH_CLIENT_SECRET` blank for Implicit flow, or set it for automatic token refresh. |
| **Kick** | `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET`, `KICK_REDIRECT_PORT` | `http://127.0.0.1:17564/callback` | Uses `user:read channel:read` scopes. |

You can also connect a read/sync follow list or optional session token in **Settings** without configuring OAuth developer keys.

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

## Building the Windows Executable and Installer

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

## License

ZenLive is licensed under the **GNU General Public License v3.0** (`GPL-3.0`). See [LICENSE](LICENSE) for full terms and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for shader and library attributions.

## Disclaimer

ZenLive is an independent, non-commercial open-source client. It is not affiliated with, endorsed by, or sponsored by Twitch Interactive, Inc. or Kick Streaming Pty Ltd. All trademarks and brand names belong to their respective owners. Any optional credentials, OAuth tokens, or session cookies provided by the user are stored locally on the user's device and used solely at the user's own discretion.
