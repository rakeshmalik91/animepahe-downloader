<p align="center">
  <img src="media/app_icon.png" width="128" height="128" alt="AnimePahe Auto-Downloader App Icon" />
</p>

# AnimePahe Auto-Downloader

A powerful set of scripts and modules designed to automate the process of tracking and downloading anime from AnimePahe.

## Features

- **Automated Tracking**: Scans your configured library directory to identify existing anime folders and automatically checks for new episodes.
- **Flexible Modes**:
  - **Manual Download**: Pass specific anime names to download them directly.
  - **Season Scanning**: Use `--more-seasons` or `--new-seasons` to automatically find sequels, movies, and new seasons for anime you already have.
  - **URL Support**: Use the `--url` flag to specify a direct AnimePahe series page if search results are ambiguous.
- **Customizable Quality**: Supports 360p, 720p, and 1080p downloads.
- **Audio Options**: Toggle between English Dub (`en`) and Japanese Sub (`jap`).
- **Mirror Support**: Automatically rotates through available AnimePahe and Kwik mirrors to ensure high availability.
- **Resilient Networking (DoH, ECH & Proxy)**: Uses `curl_cffi` with configurable DNS-over-HTTPS (`ENABLE_CUSTOM_DNS`), TLS 1.3 Encrypted Client Hello (`ENABLE_ECH`), optional `PROXY_URL`, and DoH-enabled Chrome fallback to handle ISP DNS poisoning, SNI resets, and Cloudflare TLS checks. See [`docs/networking.md`](docs/networking.md).
- **Database Persistence**: Uses a local SQLite database (`tracking.db`) to remember tracked folders and avoid duplicate downloads.

- **Modern Desktop GUI**: A standalone desktop GUI (`gui.py`) with real-time log output, mirror health monitoring, database tracking manager, and interactive prompts.

## Usage

### Graphical User Interface (GUI)
Launch the GUI either directly, via the CLI flag, or console-less via `run.pyw` / `run_gui.bat`:
```powershell
python gui.py
# OR
python animepahe_download.py --gui
# OR (no terminal window on Windows / double-click)
pythonw run.pyw
# OR simply double-click run.pyw or run_gui.bat
```

### Getting Started (CLI)
Simply run the script with no arguments to perform a full library scan and update:
```powershell
python animepahe_download.py
```

### Common Commands
- **Launch GUI**: `python animepahe_download.py --gui`
- **Download specific series**: `python animepahe_download.py "Frieren, Jujutsu Kaisen"`
- **Download all seasons of an anime**: `python animepahe_download.py "One Piece" --all-seasons`
- **Check for new sequel seasons**: `python animepahe_download.py --new-seasons`
- **Specify quality**: `python animepahe_download.py "Attack on Titan" -q 1080p`

## File Structure

- `run.pyw`: Console-less GUI launcher (ideal for shortcuts / double-clicking on Windows).
- `run_gui.bat`: One-click Windows batch launcher to start the GUI console-less via `pythonw`.
- `animepahe_download.py`: The entry point for the application CLI and `--gui` launcher.
- `gui.py`: Standalone Desktop Graphical User Interface script.
- `config.py`: Local settings including base download paths, default quality, and mirror lists.
- `media/`: Application assets including `app_icon.ico`, `app_icon.png`, and UI screenshots.
- `docs/`: Technical documentation — [`database.md`](docs/database.md) (SQLite schema & persistence) and [`networking.md`](docs/networking.md) (DoH, ECH, proxy & mirror diagnostics).
- `tracking.db`: Database file tracking which anime IDs map to which local folders.
- `modules/`: Contains the core logic for web scraping, database management, and download processing.
- `animepahe_download.bat`: A convenient shortcut for running the downloader on Windows.
- [tests/](file:///d:/Projects/scripts/animepahe/tests): The unit testing suite directory.

## Running Tests

To run the unit tests, execute the following commands from the root directory:

### Run All Tests
```powershell
python -m unittest discover -s tests
```

### Run Tests with Coverage Report
Ensure you have the `coverage` package installed:
```powershell
pip install coverage
python -m coverage run -m unittest discover -s tests
python -m coverage report
```

### Run a Specific Test Module
For example, to run database tests:
```powershell
python -m unittest tests/test_db.py
```

### Screenshots
<img src="media/ss1.jpg" alt="AnimePahe Auto-Downloader GUI" width="650" />