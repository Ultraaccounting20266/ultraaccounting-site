# UltraAccounting Print Helper 1.4 (Windows)

Small local service for **direct printing** from UltraAccounting Passbook
(https://ultraaccounting-software.onrender.com/passbook/) — no print dialog.

* Listens only on `http://127.0.0.1:8765` (not reachable from the network).
* **Printers come from Windows** (`EnumPrintersW` level 2): every installed
  printer is listed — Epson PLQ-20 / PLQ-30, Olivetti PR2, TVS, on USB001,
  USB002, LPT1 … Passbook printers are listed first.
* **Printing goes through the Windows spooler in RAW mode**
  (`OpenPrinterW` → `StartDocPrinterW` datatype `RAW` → `StartPagePrinter` →
  `WritePrinter`). The printer gets the exact bytes the page built
  (Olivetti PR2 or ESC/P). v4/XPS drivers that refuse RAW are retried with
  `XPS_PASS`.
* **USBPRINT direct** (`CreateFile` + `WriteFile` on the USB printer device) is a
  **fallback only**: for a USB printer with no Windows queue, or when the
  spooler cannot even start the job.
* Profile `driver` still prints through the Windows driver (GDI), as in 1.3.1.
* A print request without a profile uses **PR2** (Olivetti PR2 — Epson
  PLQ-20/PLQ-30 in PR2 / bank mode).
* **Tray icon** near the clock: Show printers, Open Passbook page, Open log
  folder, Forget remembered websites, Start with Windows (on/off), Exit.
* **Starts with Windows** (per-user Run key, set by the installer; can be
  switched off in the tray menu).
* **One copy only**: if the helper (or anything else) already uses port 8765, a
  second copy exits by itself and never fights the first one.
* **Pair once**: the UltraAccounting site is trusted out of the box (no Yes box).
  Any other website gets a Yes/No box once; Yes is remembered in
  `%APPDATA%\UltraPrintHelper\config.json`.
* Chrome / Edge local-network checks: CORS preflight answers with
  `Access-Control-Allow-Private-Network: true`.

## Endpoints (unchanged since 1.0)

| Method | Path | Notes |
|---|---|---|
| GET | `/status` | `{ok, app, version, paired, trusted, default_profile}` |
| GET | `/pair` | `{token}` — no box for trusted / remembered websites |
| GET | `/printers` | `{printers:[{id, name, description, port, model, kind, passbook, default, offline}]}` |
| POST | `/print` | `{printer: id or Windows printer name, data or data_b64, profile, copies}` → `{ok, bytes, via, warning?}` |

`id` is `spool:<Windows printer name>` for spooler printers.

## Install

Download `UltraPrintHelper-Setup.exe` from the GitHub release `print-helper-v1.0`
and run it (no admin needed). It installs to
`%LOCALAPPDATA%\Programs\UltraPrintHelper`, adds itself to Windows startup
(option ticked by default) and starts the helper. Uninstall from
Windows Settings > Apps.

The printer must be installed in Windows once (Epson PLQ-20/PLQ-30 driver, or
Generic / Text Only on the right port), so it shows in Settings > Printers.

## Files on the PC

* Log: `%APPDATA%\UltraPrintHelper\log.txt`
* Token: `%APPDATA%\UltraPrintHelper\token.txt`
* Remembered websites / default profile: `%APPDATA%\UltraPrintHelper\config.json`

## Build

GitHub Actions workflow `.github/workflows/print-helper.yml` (windows-latest,
**32-bit x86 Python 3.12**): unit tests → spooler RAW end-to-end test to a file
port → PyInstaller onefile (checked to be a 32-bit exe) → exe checks
(`/status`, PNA preflight, single instance) → Inno Setup → silent install /
uninstall check → release.

Local: `build.bat` (needs 32-bit Python 3.12 and Inno Setup 6.3+).

Tests (any OS, Windows APIs faked):

```
python -m unittest test_helper test_layout test_v14 test_spool_mock -v
```
