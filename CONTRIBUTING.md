# Contributing to ZenLive

Contributions are welcome. Follow the steps below to run ZenLive and its test suite locally before opening a pull request.

## Local Development Setup (Windows 10/11)

1. Install Python 3.10+ (64-bit).
2. Install [Streamlink](https://streamlink.github.io) and download `libmpv-2.dll` into the repository root if testing live video playback.
3. Install Python dependencies and `pytest`:

   ```powershell
   pip install -r requirements.txt pytest
   ```

4. Run the full test suite:

   ```powershell
   pytest -q
   ```

## Guidelines

- Keep all 10 language tables in `core/i18n.py` synchronized whenever adding or renaming translation keys (`test_responsive_and_redesign.py` enforces exact key parity).
- Keep `providers/` modular under `BasePlatformProvider` so platforms stay independent of UI code.
- Never commit `.env`, SQLite databases, logs, or machine-specific paths (`tests/test_release_security.py` validates repository cleanliness).
- All contributions are licensed under the GNU General Public License v3.0 (`GPL-3.0`), matching [LICENSE](LICENSE).
