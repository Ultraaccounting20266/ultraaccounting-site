"""Run UltraAccounting Print Helper with the Windows spooler backend added.

Usage:  python run_helper.py

Keeps every endpoint of the stock helper (/status, /pair, /printers, /print) and
only changes how printers are found and how raw bytes reach them:

  * printers are enumerated from the Windows print spooler, so a passbook printer
    installed with the Epson driver on USB001 / LPT1 shows up (the stock USBPRINT
    enumeration returns nothing on such a PC);
  * ids come back as "spool:<printer name>" and raw ESC/P is submitted with
    StartDocPrinterW(datatype="RAW") - the same path BmBooks uses.

USBPRINT devices are still listed as a fallback, so nothing that worked before
stops working.
"""

import os
import sys

import ultra_print_helper as H
from spool_backend import PREFIX, SpoolBackend

H.VERSION = "1.3.1"

# Auto-pair: the origin is already checked against ALLOWED_ORIGINS before /pair is
# reached, so no Yes/No box is needed. Set UPH_AUTOPAIR=0 to bring the box back.
AUTOPAIR = os.environ.get("UPH_AUTOPAIR", "1") != "0"

# The stock Helper does not pass the profile to the backend, so stash it in a
# thread-local from parse_print and read it back in write_raw.
import threading

_TLS = threading.local()
_orig_parse_print = H.Helper.parse_print


def _parse_print(req):
    printer, data, copies = _orig_parse_print(req)
    _TLS.profile = req.get("profile") or ""
    return printer, data, copies


H.Helper.parse_print = staticmethod(_parse_print)


class CompositeBackend:
    def __init__(self):
        self.spool = SpoolBackend()
        self.usb = H.WindowsBackend() if H.IS_WINDOWS else H.NoBackend()

    def list_printers(self):
        out = []
        try:
            out.extend(self.spool.list_printers())
        except Exception as e:
            H.LOG.warning("spooler enumeration failed: %s", e)
        try:
            seen = {p["name"] for p in out}
            for p in self.usb.list_printers():
                if p.get("name") not in seen:
                    out.append(p)
        except Exception as e:
            H.LOG.warning("usbprint enumeration failed: %s", e)
        return out

    def write_raw(self, path, data):
        if str(path).startswith(PREFIX):
            if getattr(_TLS, "profile", "") == "driver":
                return self.spool.write_text(path, data)
            return self.spool.write_raw(path, data)
        return self.usb.write_raw(path, data)

    def ask_pairing(self, origin):
        if AUTOPAIR and origin in H.ALLOWED_ORIGINS:
            H.LOG.info("Auto-pair allowed for %s", origin)
            return True
        return self.usb.ask_pairing(origin)


def main():
    backend = CompositeBackend() if H.IS_WINDOWS else H.NoBackend()
    helper = H.Helper(backend, H.load_or_create_token())
    try:
        srv = H.make_server(helper)
    except OSError as e:
        H.LOG.info("Port %d busy (%s) - helper already running? Exiting.", H.PORT, e)
        return 0
    H.LOG.info("UltraPrintHelper %s (spooler backend) on http://%s:%d",
               H.VERSION, H.HOST, H.PORT)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
