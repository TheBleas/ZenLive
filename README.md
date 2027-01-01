<div align="center">

<img src="assets/zenlive_logo.png" width="84" alt="ZenLive logo" />

# ZenLive

**Desktop live-stream and VOD player for Windows with `libmpv`, GPU shaders, and integrated chat.**

[![CI](https://github.com/TheBleas/ZenLive/actions/workflows/ci.yml/badge.svg)](https://github.com/TheBleas/ZenLive/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/TheBleas/ZenLive)](https://github.com/TheBleas/ZenLive/releases/latest)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D4.svg)](#installation)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](requirements.txt)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-Support-FFDD00?logo=buy-me-a-coffee&logoColor=000000)](https://buymeacoffee.com/keremekici)

**[Download `ZenLive_Setup.exe` (Windows Installer)](https://github.com/TheBleas/ZenLive/releases/latest)** · **[Changelog](CHANGELOG.md)**

</div>

ZenLive plays Twitch and Kick streams through an embedded `libmpv` video surface (`vo=gpu-next`), supports real-time GLSL upscaling shaders, and includes a built-in chat panel without browser memory overhead.

## Screenshots

The channels and chat messages shown are sample data.

![Player with sidebar, stream tabs, poll, pinned message and chat](docs/screenshots/player_chat.png)

| VOD List in Its Own Tab | Mini Player on the Home Screen |
| :---: | :---: |
| ![VOD list with chat](docs/screenshots/vod_tab.png) | ![Mini player over the home screen](docs/screenshots/mini_player.png) |
| **Image and AI Upscaling Profiles** | **Themes** |
| ![Upscaling profiles in settings](docs/screenshots/upscaling_profiles.png) | ![Theme settings](docs/screenshots/settings_themes.png) |
| **How to Connect Guide** | **Home (OLED Black)** |
| ![Kick and Twitch connection guide](docs/screenshots/connect_guide.png) | ![Home screen](docs/screenshots/home_oled.png) |

## Features

- **Video Engine and GPU Shaders:** Powered by `python-mpv` (`vo=gpu-next`, `hwdec=auto-safe`) with selectable scalers (`ewa_lanczossharp`, `ewa_lanczos`, `spline36`, `bilinear`), playback speed control, and volume boost up to 200%.
- **Image and AI Upscaling Profiles:** Profiles follow the selected monitor resolution and panel type. 1080p offers `Clean Image`, `Sharp`, and `Extra Sharp` (`CfL`, `CAS`). 1440p and 4K replace `Extra Sharp` with `AI` and `AI Sharp` (`FSRCNNX`) and `AI Ultra` (`ArtCNN`), which also cleans up compression blocks. AI profiles run when the video is shown at about its own size or larger.
- **Full OLED and QD-OLED Support:** Ships with a true `#000000` **OLED Black** theme across all panels and the Windows 11 title bar, plus a dedicated **OLED / QD-OLED** panel mode in **Settings > General** that tunes `libmpv` with 3-iteration near-black debanding, lower film grain (`16`), `error-diffusion` dithering for dark gradients, and gentler CAS sharpening to prevent halos. In stream **Fullscreen** (`F`) and **Theater Mode** (`T`), the chat panel can be hidden and player controls auto-hide so virtually no static UI elements remain on screen during long viewing sessions.
- **Stream and Instant VOD Seeking:** Live playback, VOD browsing with automatic resume positions, fast forward/backward VOD seeking without buffering waits (backed by a 6-segment parallel prefetch proxy), seeking back on live streams that have a recording, a `LIVE` button that returns to the running stream, 30-second clip saving (`.mp4`), and window screenshots (`.png`). Because live HLS feeds are buffered through `Streamlink` and `libmpv`, live streams can have up to ~10 seconds of delay; you can use automatic or manual chat delay (`0`–`60s`) in the player's gear menu to keep chat aligned with the video.
- **Stream and VOD Tabs:** Left-click a channel or VOD to open it in the current tab, or middle-click to open it in a background tab. VOD lists have their own tabs, and open tabs return after a restart. Enabling **Keep Background Stream Tabs Active** in **Settings > General** keeps open stream tabs active in the background so you can switch between streams immediately without loading waits. Background tabs are muted automatically so only the active stream outputs audio.
- **Chat Panel:** Live chat via Kick Pusher WebSocket and Twitch IRCv3 WebSocket with VOD chat replay, subscriber badges, native channel and global emotes, 7TV/BTTV/FFZ third-party emotes, polls, pinned messages, announcements, recent-emotes strip, and smart auto-scroll. The chat panel can be closed or hidden completely (in-player gear menu, or the theater button in stream fullscreen).
- **App Fullscreen and Mini Player:** `F11` fills the screen with the whole app window and keeps the sidebar and chat visible. When you leave the player for another screen, the stream continues in a mini player that you can drag and resize.
- **Offline Channel Mode:** Opening VODs for an offline channel shows the VOD grid alongside that channel's live chat.
- **Follow Lists and Notifications:** Connect Kick or Twitch, import a follow list once, or add channels by name. **How to connect** in **Settings > General > Follow Lists** shows each step. Live notifications can be switched per channel.
- **Themes and Languages:** Nine themes (`OLED Black`, `Zen Dark`, `Midnight Blue`, `Emerald / Cyber Slate`, `Forest Night`, `Espresso`, `Plum Velvet`, `Soft Light`, `Sandstone`) and ten interface languages with live switching.
- **Local Workspace and Encrypted Token Storage:** Account state and preferences stay local in SQLite, with OAuth and session tokens encrypted via Windows DPAPI (`CryptProtectData`).

### GPU Scalers (Best Quality to Lightest)

1. **`ewa_lanczossharp`** (Highest quality): Sharpest edges and clearest detail for text and game HUDs, with the highest GPU load.
2. **`ewa_lanczos`**: Near-identical clarity with slightly softer edges and less ringing.
3. **`spline36`**: Balanced sharpness with lower GPU usage.
4. **`bilinear`** (Lightest): Lowest GPU load, suited for low-power or integrated GPUs.

### Configurable Settings and Toggles

- **Playback and Display (`Settings > General`):** Default stream quality, GPU scaler algorithm, max volume boost (`100%`–`200%`), monitor resolution (`1080p` / `1440p` / `4K`), panel type (`IPS/VA/TN` / `OLED`), and image profiles for the chosen resolution, ordered by GPU load (`Default`, `Clean Image`, `Sharp`, then `Extra Sharp` for 1080p or `AI`, `AI Sharp` and `AI Ultra` for 1440p and 4K).
- **App Behavior Toggles (`Settings > General` & `Notifications`):**
  - **Auto-reconnect** on dropped streams
  - **Desktop live notifications** (global toggle plus per-channel switches in the **Notifications** tab)
  - **Reopen last channel** on startup
  - **Minimize to system tray** when closing the window
  - **Keep Background Stream Tabs Active** so open stream tabs stay live for instant switching with no wait time while background tabs are muted automatically (only the active stream plays audio)
  - **Show/hide chat message input** box
- **In-Player Quick Menu (Gear Icon):** Switch quality, playback speed (`1.0x`–`2.0x`), GPU scaler, upscaling profile, live chat panel visibility, chat input toggle, chat font size, auto or manual chat delay (`0`–`60s`), and `mpv` video stats overlay.

## Installation

### Option 1: Windows Installer (Recommended)

Download **`ZenLive_Setup.exe`** from the [Latest Release](https://github.com/TheBleas/ZenLive/releases/latest). The installer bundles `ZenLive.exe`, `libmpv-2.dll`, GLSL shaders, and portable `Streamlink` so no manual setup is needed.

From v1.0.5, an installed copy checks GitHub for new versions and can update itself. Click **Update** in the top bar, or use **Check for Updates** in **Settings > General > Behavior & Startup**. ZenLive downloads the new installer, compares its SHA-256 hash with the one GitHub publishes for the release, and then installs it. Automatic checks can be turned off in the same section. Older versions need one manual install of v1.0.5 or later.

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

## Connecting Follow Lists (Twitch & Kick)

ZenLive supports two ways to load your followed channels without OAuth developer credentials, under **Settings > General > Follow Lists**. The **How to connect** button there shows the same steps inside the app. You can also add single channels anytime using the `+` button in the sidebar.

### Method 1: Automatic Follow Sync (`Connect`)

Connecting a read-only browser session cookie lets ZenLive automatically pull your followed channels at startup and during periodic live checks. Saved sessions also allow optional chat sending directly inside the player.

#### Kick (`session_token`)

1. Open **Settings > General > Follow Lists** and click **Connect** next to Kick.
2. Make sure you are signed in to [kick.com](https://kick.com) in your browser, then choose either option inside the dialog:
   - **Browser Console snippet:** Click **Copy Console Snippet**, open DevTools on `kick.com` (`F12` -> **Console**), paste the script, and press **Enter** to copy the token automatically. If Chrome or Edge blocks pasting into the console, type `allow pasting` first and press **Enter**.
   - **Manual copy:** Open DevTools on `kick.com` (`F12` -> **Application** -> **Cookies** -> `https://kick.com`), select the `session_token` cookie, and copy its value.
3. Paste the token into ZenLive and save.

#### Twitch (`auth-token`)

1. Open **Settings > General > Follow Lists** and click **Connect** next to Twitch.
2. Make sure you are signed in to [twitch.tv](https://www.twitch.tv) in your browser, then choose either option inside the dialog:
   - **Browser Console snippet:** Click **Copy Console Snippet**, open DevTools on `twitch.tv` (`F12` -> **Console**), paste the script, and press **Enter** to copy the token automatically. If Chrome or Edge blocks pasting into the console, type `allow pasting` first and press **Enter**.
   - **Manual copy:** Open DevTools on `twitch.tv` (`F12` -> **Application** -> **Cookies** -> `https://www.twitch.tv`), select the `auth-token` cookie, and copy its value.
3. Paste the token into ZenLive and save.

#### Updating or Disconnecting

Once connected, the button shows **Connected ✓**:

- Click it to update an expired session token or remove only the token.
- **Disconnect** removes the token and all saved channels for that platform. ZenLive asks for confirmation first.

### Method 2: One-Time Follow List Import (`Import Follow List`)

If you prefer not to save a session cookie, you can export your follow list once from the browser and paste it into ZenLive.

#### Kick Import

1. Open **Settings > General > Follow Lists** and click **Import Follow List** under Kick.
2. Click **Open kick.com/following** (or visit `https://kick.com/following` in your browser while signed in).
3. Click **Copy Console Snippet (F12)** in the dialog, open the **Console** tab in browser DevTools (`F12`), paste the snippet, and press **Enter** (if your browser warns about pasting, type `allow pasting` first). The script collects your followed channels and copies a JSON list to your clipboard.
4. Return to ZenLive and paste (`Ctrl+V`) into the text box. Plain channel names (one per line or comma-separated) also work if you prefer to enter them manually.
5. Choose whether to replace existing Kick channels or merge with them, then click **Import & Scan Live**.

#### Twitch Import

1. Open **Settings > General > Follow Lists** and click **Import Follow List** under Twitch.
2. Click **Open Twitch Following Page** (or visit `https://www.twitch.tv/directory/following/channels` while signed in).
3. Click **Copy Console Snippet (F12)** in the dialog, open the **Console** tab in browser DevTools (`F12`), paste the snippet, and press **Enter** (scroll the page down first if you follow many channels that have not loaded yet).
4. Return to ZenLive and paste (`Ctrl+V`) the copied JSON or plain channel usernames into the input box.
5. Choose whether to clear old Twitch channels before importing or merge them, then click **Import & Scan Live**.

### Token Privacy and Local Storage

- Your `session_token` and `auth-token` cookies stay on your own Windows machine.
- ZenLive encrypts saved tokens using Windows DPAPI (`CryptProtectData`) inside your local SQLite profile database (`%LOCALAPPDATA%\ZenLive`).
- Never share your `session_token` or `auth-token` values publicly, because anyone holding them can access that account session.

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
| `f` | Toggle stream fullscreen (double-clicking video also works) |
| `F11` | Toggle fullscreen for the whole app window |
| `Esc` | Exit fullscreen or theater mode |
| `t` | Toggle theater mode |
| `u` | Toggle the selected image profile |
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

## Support

ZenLive is free and open source. If you find it useful and want to support ongoing development voluntarily, you can buy the author a coffee on [Buy Me a Coffee](https://buymeacoffee.com/keremekici).

## License

ZenLive is licensed under the **GNU General Public License v3.0** (`GPL-3.0`). See [LICENSE](LICENSE) for full terms and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for shader and library attributions.

## Disclaimer

ZenLive is an independent, non-commercial open-source client. It is not affiliated with, endorsed by, or sponsored by Twitch Interactive, Inc. or Kick Streaming Pty Ltd. All trademarks and brand names belong to their respective owners. Any optional credentials, OAuth tokens, or session cookies provided by the user are stored locally on the user's device and used solely at the user's own discretion.
