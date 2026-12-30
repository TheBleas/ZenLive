# Changelog

All notable changes to **ZenLive** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and release installers are published on [GitHub Releases](https://github.com/TheBleas/ZenLive/releases).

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

[v1.0.2]: https://github.com/TheBleas/ZenLive/compare/v1.0.1...v1.0.2
[v1.0.1]: https://github.com/TheBleas/ZenLive/releases/tag/v1.0.1
