# UltraAccounting Print Helper (Windows)

Small local service for **direct USB printing** from UltraAccounting Passbook
(https://ultraaccounting-software.onrender.com/passbook/) — no print dialog.

* Listens only on `http://127.0.0.1:8765` (not reachable from the network).
* Finds USB printers through the Windows USBPRINT interface
  `{28d78fad-5a12-11d1-ae5b-0000f803a8c2}` and writes raw ESC/P bytes with
  `CreateFile` + `WriteFile`. No libusb / Zadig / WinUSB.
* Accepts requests only from the Passbook site origin (and `http://localhost` for testing).
* Pairing: the web page calls `/pair`; a Yes/No box appears on this PC. Only after
  **Yes** the page gets the token (saved in `%APPDATA%\UltraPrintHelper\token.txt`).
  Every `/printers` and `/print` call needs header `X-Helper-Token`.
* Log: `%APPDATA%\UltraPrintHelper\log.txt`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `/status` | `{ok, app, version, paired}` |
| GET | `/pair` | shows Yes/No box on the PC, returns `{token}` on Yes |
| GET | `/printers` | `{printers:[{id (device path), name, description, port, model}]}` |
| POST | `/print` | `{printer:id, data:"8-bit text incl. ESC codes" or data_b64, profile, copies}` |

## Install

Download `UltraPrintHelper-Setup.exe` from the GitHub release `print-helper-v1.0`,
run it (no admin needed). It installs to `%LOCALAPPDATA%\Programs\UltraPrintHelper`,
adds a Startup shortcut and starts the helper. Uninstall from Windows Settings > Apps.

The Epson driver is **not** needed for Direct USB mode (Windows' own
"USB Printing Support" is enough). It is only needed for Browser Print.

## Build

GitHub Actions workflow `.github/workflows/print-helper.yml` (windows-latest):
unit tests → PyInstaller onefile → Inno Setup → release.
