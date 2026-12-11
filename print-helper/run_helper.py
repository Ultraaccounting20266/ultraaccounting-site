"""UltraAccounting Print Helper 1.4 - program entry (this is what the exe runs).

    UltraPrintHelper.exe               start (tray icon); says so if already running
    UltraPrintHelper.exe --autostart   same, but silent if already running (Run key)
    UltraPrintHelper.exe --no-tray     no tray icon (CI / debugging)

Same HTTP API as 1.0-1.3 (/status, /pair, /printers, /print on 127.0.0.1:8765),
so the Passbook page needs no change.

What 1.4 does differently:
  * Printing goes through the Windows spooler in RAW mode (spool_backend.py):
    EnumPrintersW level 2 lists every installed printer (USB001, LPT1, ...), and
    OpenPrinterW / StartDocPrinterW("RAW") / StartPagePrinter / WritePrinter
    sends the bytes. USBPRINT direct (ultra_print_helper.WindowsBackend) is only
    a fallback: for a USB printer with no Windows queue, or when the spooler
    cannot even start the job.
  * Profile "driver" still renders through GDI (write_text) like 1.3.1.
  * A request without a profile uses PR2 (Olivetti PR2 for Epson PLQ-20/PLQ-30
    in PR2 mode).
  * Single instance: a named mutex plus an exclusive bind on port 8765. A second
    copy never fights the first one; it exits (with a message only when started
    by hand).
  * Pair once: see ultra_print_helper.Config.
"""

import argparse
import os
import sys
import threading
import webbrowser

import ultra_print_helper as H
from spool_backend import PREFIX, SpoolBackend, SpoolError, is_passbook_name, sort_printers

MUTEX_NAME = "Local\\UltraAccountingPrintHelper-8765"
_MUTEX = None


# ---------------------------------------------------------------- backend
class CompositeBackend:
    """Spooler first, USBPRINT direct only as fallback."""

    def __init__(self, spool=None, usb=None):
        self.spool = spool if spool is not None else SpoolBackend()
        if usb is None:
            usb = H.WindowsBackend() if H.IS_WINDOWS else H.NoBackend()
        self.usb = usb
        self.entries = {}

    @staticmethod
    def _ports(port):
        return {p.strip().upper() for p in (port or "").split(",") if p.strip()}

    def list_printers(self):
        spooled, usb = [], []
        try:
            spooled = self.spool.list_printers()
        except Exception as e:
            H.LOG.warning("spooler enumeration failed: %s", e)
        try:
            usb = self.usb.list_printers()
        except Exception as e:
            H.LOG.warning("usbprint enumeration failed: %s", e)
        covered = set()
        for p in spooled:
            covered |= self._ports(p.get("port"))
        extra = []
        for p in usb:
            if p.get("port") and p["port"].upper() in covered:
                continue        # this USB printer already has a Windows queue
            q = dict(p)
            q["kind"] = "usb"
            q["name"] = (p.get("name") or "USB printer") + " (direct USB)"
            q["passbook"] = is_passbook_name(p.get("name"), p.get("model"))
            extra.append(q)
        out = list(spooled) + sort_printers(extra)
        self.entries = {p["id"]: p for p in out}
        self._usb_cache = usb
        return out

    def _usb_for(self, spool_id):
        ent = self.entries.get(spool_id) or {}
        ports = self._ports(ent.get("port"))
        if not ports:
            return None
        try:
            usb = self.usb.list_printers()
        except Exception:
            return None
        for p in usb:
            if (p.get("port") or "").upper() in ports:
                return p["id"]
        return None

    def write_job(self, path, data, profile):
        path = str(path)
        if path.startswith(PREFIX):
            if profile == "driver":
                n = self.spool.write_text(path, data)
                return {"bytes": n, "via": "spooler-gdi"}
            try:
                return self.spool.write_raw(path, data)
            except SpoolError as e:
                if not getattr(e, "before_data", False):
                    raise
                dev = self._usb_for(path)
                if not dev:
                    raise
                H.LOG.warning("Spooler could not start the job (%s) - USBPRINT fallback", e)
                n = self.usb.write_raw(dev, data)
                return {"bytes": n, "via": "usbprint-fallback",
                        "warning": "Windows print queue failed (%s); sent directly over USB" % e}
        n = self.usb.write_raw(path, data)
        return {"bytes": n, "via": "usbprint"}

    def write_raw(self, path, data):          # 1.0 API
        r = self.write_job(path, data, H.DEFAULT_PROFILE)
        return r["bytes"] if isinstance(r, dict) else r

    def ask_pairing(self, origin):
        return H.ask_pairing_box(origin)


# ---------------------------------------------------------------- windows bits
def message_box(text, title="UltraAccounting Print Helper", icon=0x40):
    if not H.IS_WINDOWS:
        print(text)
        return
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
        u.MessageBoxW(None, text, title, icon | 0x40000 | 0x10000)   # TOPMOST | SETFOREGROUND
    except Exception:
        pass


def acquire_single_instance():
    """True if we are the only helper. Windows: named mutex."""
    global _MUTEX
    if not H.IS_WINDOWS:
        return True
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = wintypes.HANDLE
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        h = k.CreateMutexW(None, False, MUTEX_NAME)
        if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
            return False
        _MUTEX = h                               # keep it for the life of the process
    except Exception as e:
        H.LOG.warning("mutex check failed: %s", e)
    return True


# ---------------------------------------------------------------- app
class App:
    def __init__(self, srv, helper):
        self.srv = srv
        self.helper = helper
        self.stopped = threading.Event()

    def title(self):
        return "Print Helper v%s - running (127.0.0.1:%d)" % (H.VERSION, self.srv.server_address[1])

    def printers_text(self):
        try:
            ps = self.helper.backend.list_printers()
        except Exception as e:
            return "Could not read printers: %s" % e
        if not ps:
            return "No printer is installed in Windows."
        lines = []
        for p in ps:
            tag = []
            if p.get("passbook"):
                tag.append("passbook")
            if p.get("default"):
                tag.append("default")
            if p.get("offline"):
                tag.append("OFFLINE")
            lines.append("- %s (%s)%s" % (p["name"], p.get("port") or "?",
                                          "  [" + ", ".join(tag) + "]" if tag else ""))
        return "Printers on this computer:\n\n" + "\n".join(lines)

    def show_printers(self):
        threading.Thread(target=lambda: message_box(self.printers_text()), daemon=True).start()

    def open_page(self):
        webbrowser.open(H.SITE_ORIGIN + "/passbook/")

    def open_logs(self):
        try:
            os.startfile(H.data_dir())          # Windows only
        except Exception:
            pass

    def forget_sites(self):
        self.helper.config.forget_all()
        threading.Thread(target=lambda: message_box(
            "Remembered websites cleared. The UltraAccounting site is still trusted; "
            "other websites will ask Yes/No again."), daemon=True).start()

    def autostart_enabled(self):
        try:
            import autostart
            return autostart.is_enabled()
        except Exception:
            return False

    def toggle_autostart(self):
        try:
            import autostart
            on = autostart.toggle()
            H.LOG.info("Start with Windows: %s", "on" if on else "off")
        except Exception as e:
            H.LOG.warning("autostart toggle failed: %s", e)

    def stop(self):
        if not self.stopped.is_set():
            self.stopped.set()
            threading.Thread(target=self.srv.shutdown, daemon=True).start()


def make_server_for_offline():
    """Build the helper HTTP server without running it (used by the offline app)."""
    backend = CompositeBackend() if H.IS_WINDOWS else H.NoBackend()
    helper = H.Helper(backend, H.load_or_create_token())
    return H.make_server(helper)


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="UltraPrintHelper")
    ap.add_argument("--autostart", action="store_true", help="started by Windows; stay silent")
    ap.add_argument("--no-tray", action="store_true", help="run without the tray icon")
    ap.add_argument("--port", type=int, default=H.PORT, help=argparse.SUPPRESS)
    a, _unknown = ap.parse_known_args(argv)
    return a


def already_running_exit(args, reason):
    H.LOG.info("Not starting: %s", reason)
    if not args.autostart:
        message_box(reason)
    return 0


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not acquire_single_instance():
        return already_running_exit(args, "UltraAccounting Print Helper is already running "
                                    "(printer icon near the clock).")
    backend = CompositeBackend() if H.IS_WINDOWS else H.NoBackend()
    helper = H.Helper(backend, H.load_or_create_token())
    try:
        srv = H.make_server(helper, port=args.port)
    except OSError as e:
        st = H.probe_existing(port=args.port)
        if st and st.get("app") == H.APP_NAME:
            return already_running_exit(args, "UltraAccounting Print Helper v%s is already "
                                        "running." % st.get("version", "?"))
        return already_running_exit(args, "Port %d is used by another program (%s), so "
                                    "UltraAccounting Print Helper cannot start. Close that "
                                    "program or restart the computer." % (args.port, e))
    H.LOG.info("UltraPrintHelper %s (spooler RAW backend) on http://%s:%d%s",
               H.VERSION, H.HOST, args.port, " [autostart]" if args.autostart else "")
    app = App(srv, helper)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    t.start()
    try:
        shown = False
        if not args.no_tray and H.IS_WINDOWS:
            import tray
            shown = tray.run_tray(app, H.LOG)
        if not shown or not app.stopped.is_set():
            while not app.stopped.wait(1.0):
                pass
    except KeyboardInterrupt:
        app.stop()
    finally:
        t.join(5)
        srv.server_close()
        H.LOG.info("UltraPrintHelper stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
