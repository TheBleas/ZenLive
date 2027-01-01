# Changelog

All notable changes to **ZenLive** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and release installers are published on [GitHub Releases](https://github.com/TheBleas/ZenLive/releases).

## [Unreleased]

## [v1.0.6] - 2027-01-01

### Fixed

- A channel opened within the first minutes of a stream could only be rewound about two minutes, because its recording was looked up once, before the platform had it ready. ZenLive now keeps checking, and the seek bar covers the whole stream once the recording appears.

## [v1.0.5] - 2027-01-01

### Added

- In-app updates. ZenLive checks GitHub for a new version at startup and every six hours, then shows a notification and an **Update** button in the top bar. **Update Now** downloads the installer, verifies its SHA-256 hash, installs it, and opens ZenLive again.
- **Settings > General > Behavior & Startup** shows the installed version, a **Check for Updates** button, and a switch that turns off automatic checks.

### Fixed

- Changing the theme no longer pauses for about a second before the new colors appear. The delay started in v1.0.4.

## [v1.0.4] - 2027-01-01

### Fixed

- Dialogs, notifications, error messages, chat badges, and the tray menu now follow the selected language. Many of them were always shown in Turkish.
- Messages printed by the Kick and Twitch console codes are shown in the selected language too.
- OLED Black no longer shows gray lines around the chat, tab bar, and sidebar on displays scaled to 200% or 300%.
- Gray blocks no longer flash behind panels while the window is resized.
- In fullscreen, and in theater mode with `F11`, the message box, pinned messages, polls, and the mouse cursor hide when the mouse is idle. The tab bar stays hidden in both. Text typed in the message box is kept.
- Moving the mouse on another monitor no longer keeps the fullscreen controls open.

## [v1.0.3] - 2026-12-31

### Added

- **Forest Night**, **Espresso**, **Plum Velvet**, and **Sandstone** themes, bringing the total to nine.
- **How to connect** guide in **Settings > General > Follow Lists** and in both session dialogs, with Kick and Twitch steps in all ten languages.
- App-window fullscreen on `F11`. Press it again to return to the previous window size.
- Right-click menu with copy and paste in every text box. Hidden session tokens cannot be copied.
- Middle-click on a channel or VOD to open it in a background tab. Left-click opens it in the current tab.
- VOD lists open in their own tab in the stream tab bar and are restored after a restart.
- Short transitions between screens, settings tabs, and themes.

### Changed

- `F11` no longer puts the stream itself in fullscreen. Use `f`, a double-click on the video, or the player button.
- **AI Sharp** and **AI Ultra** now sharpen in two passes, and the other sharpening profiles are stronger, so the steps are easier to tell apart.
- Image profiles are listed for the selected monitor resolution and ordered by GPU load.
- Home cards show the live channel count and no longer show the saved channel total.
- **Settings > General** is split into sections that open on click, and its switches match the ones in **Notifications**.
- Live status checks redraw only the channels that changed.
- Darker stream tabs, poll, pinned message, and message box surfaces, adjusted for each theme.
- The VOD screen follows the active theme and no longer has a link box or its **Open** and **Close** buttons.
- The sidebar button in the player has no frame and glows on hover.

### Fixed

- Seeking on a live stream while its recording was still loading was ignored. The position is now applied once the recording opens.
- Returning to live within two minutes of seeking back reuses the running stream and skips resolving it again.
- Twitch follow sync could reject a valid `auth-token` because Twitch returned an empty list. ZenLive now uses the query from the Twitch website first and shows the reason if it fails.
- AI profiles did not run when the video was shown close to its own size.
- The Kick list in **Notifications** could stop loading partway.
- Adding or removing a channel now updates **Notifications** right away, and removing a channel clears its mute setting.
- The player status label, loading text, empty tab bar text, and **Clip** button follow the selected language.
- Mini player buttons stay on the player while it is dragged.
- The past broadcast count on the VOD screen was cut off.
- Switch edges are smooth on high-DPI displays.

## [v1.0.2] - 2026-12-30

### Added

- Step-by-step **Connecting Follow Lists (Twitch & Kick)** guide in `README.md` covering automatic `session_token` / `auth-token` cookie sync (`Connect`, `Update`, `Disconnect`) and one-time browser Console imports (`Import Follow List`).
- Documentation for static-free OLED Fullscreen and Theater Mode viewing with toggleable chat, instant muted background tab switching (**Keep background tabs playing**), and up to ~10 seconds of live HLS stream delay with chat delay alignment.
- Voluntary support link via Buy Me a Coffee (`.github/FUNDING.yml` and `README.md`).

### Changed

- Simplified Home screen platform cards (`ui/home_view.py`) to centered **Kick** and **Twitch** titles without badge icons or bottom white buttons while keeping each full card clickable.
- Updated `docs/screenshots/home_oled.png` to show the simplified Home screen layout.
- Removed the top-right dot from the navigation Twitch `T` monogram (`assets/logo_assets.py`) and centered it to match the Kick icon stroke weight.
- Updated the Windows GitHub Actions CI runner (`.github/workflows/ci.yml`) from Python `3.12` to Python `3.13`.

### Fixed

- Hardened Windows `Tk` root initialization and teardown in `tests/conftest.py` with garbage collection and retry handling to prevent intermittent `init.tcl` and `tcl_findLibrary` CI errors.

## [v1.0.1] - 2026-12-30

### Added

- Initial public open-source release under `GPL-3.0` (`LICENSE` and `THIRD_PARTY_LICENSES.md`).
- Embedded `libmpv` video player (`vo=gpu-next`, `hwdec=auto-safe`) with selectable GPU scalers (`ewa_lanczossharp`, `ewa_lanczos`, `spline36`, `bilinear`), optional GLSL upscaling profiles (`CfL + CAS`, `FSRCNNX`, `ArtCNN`), playback speed control (`1.0x` to `2.0x`), and volume boost up to `200%`.
- **OLED Black** `#000000` theme and dedicated **OLED / QD-OLED** panel mode tuning `libmpv` near-black debanding, lower film grain, error-diffusion dithering, and gentler CAS sharpening.
- Instant VOD forward/backward seeking backed by a 6-segment parallel prefetch proxy, live DVR seek support, automatic VOD resume positions, 30-second clip capture (`.mp4`), and PNG screenshots.
- Integrated Kick Pusher and Twitch IRCv3 WebSocket chat panel with VOD chat replay, native and third-party emotes (7TV, BTTV, FFZ), recent-emotes strip, polls, pinned messages, and announcements, plus offline side-by-side chat.
- Windows DPAPI (`CryptProtectData`) encryption for locally stored tokens and cookies in SQLite, plus five themes and ten interface languages.
- Windows installer (`ZenLive_Setup.exe`) bundling portable `Streamlink` and `libmpv-2.dll`, SHA-256 verification (`SHA256SUMS.txt`), and GitHub Actions CI.

[Unreleased]: https://github.com/TheBleas/ZenLive/compare/v1.0.6...main
[v1.0.6]: https://github.com/TheBleas/ZenLive/compare/v1.0.5...v1.0.6
[v1.0.5]: https://github.com/TheBleas/ZenLive/compare/v1.0.4...v1.0.5
[v1.0.4]: https://github.com/TheBleas/ZenLive/compare/v1.0.3...v1.0.4
[v1.0.3]: https://github.com/TheBleas/ZenLive/compare/v1.0.2...v1.0.3
[v1.0.2]: https://github.com/TheBleas/ZenLive/compare/v1.0.1...v1.0.2
[v1.0.1]: https://github.com/TheBleas/ZenLive/releases/tag/v1.0.1
