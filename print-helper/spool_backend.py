"""Windows spooler backend for UltraAccounting Print Helper (1.4: main print path).

Printers come from the Windows print spooler (EnumPrintersW level 2), so every
installed queue shows up: Epson PLQ-20 / PLQ-30, Olivetti PR2, TVS, on USB001,
USB002, LPT1, ... Raw printer bytes (ESC/P or Olivetti PR2 commands) are sent with
OpenPrinterW + StartDocPrinterW(datatype "RAW") + StartPagePrinter +
WritePrinter, which passes them to the printer untouched by the driver.

  * v4 / XPS-only drivers refuse "RAW" (ERROR_INVALID_DATATYPE 1804); the job is
    then retried once with datatype "XPS_PASS".
  * A queue set to "Use Printer Offline" in Windows is refused with a clear error
    instead of silently piling up jobs.
  * After the job is handed over, its status is watched for a moment and any
    error / paper-out / offline state is returned as a warning.
  * Failures before any byte was handed to the spooler (OpenPrinter /
    StartDocPrinter) raise SpoolError(before_data=True), so the caller may fall
    back to USBPRINT direct on the same port.

write_text() (GDI, profile "driver") is kept from 1.3.1 unchanged.

Printer ids are returned as "spool:<printer name>" so the caller can tell them
apart from USBPRINT device paths.
"""

import ctypes
import re
import time
from ctypes import wintypes

PREFIX = "spool:"

PRINTER_ENUM_LOCAL = 0x00000002
PRINTER_ENUM_CONNECTIONS = 0x00000004

PRINTER_ATTRIBUTE_WORK_OFFLINE = 0x00000400
PRINTER_STATUS_PAUSED = 0x00000001
PRINTER_STATUS_ERROR = 0x00000002
PRINTER_STATUS_PAPER_OUT = 0x00000010
PRINTER_STATUS_OFFLINE = 0x00000080

JOB_STATUS_PAUSED = 0x00000001
JOB_STATUS_ERROR = 0x00000002
JOB_STATUS_OFFLINE = 0x00000020
JOB_STATUS_PAPEROUT = 0x00000040
JOB_STATUS_PRINTED = 0x00000080
JOB_STATUS_BLOCKED_DEVQ = 0x00000200
JOB_STATUS_USER_INTERVENTION = 0x00000400
JOB_STATUS_COMPLETE = 0x00001000

ERROR_INVALID_DATATYPE = 1804
JOB_WATCH_SECONDS = 2.0          # how long to watch a job after handing it over

PASSBOOK_RE = re.compile(r"PLQ|PR\s*-?\s*2|OLIVETTI|OLIVITTI|PASSBOOK|TVS|COMPUPRINT|WINCOR|NIXDORF",
                         re.I)
VIRTUAL_RE = re.compile(r"PDF|XPS|ONENOTE|FAX|SEND TO|SNAGIT|ANYDESK", re.I)


class SpoolError(OSError):
    """Spooler error. before_data=True: nothing reached the spooler yet."""

    def __init__(self, msg, code=0, before_data=False):
        super().__init__(msg if not code else "%s (Windows error %d)" % (msg, code))
        self.code = code
        self.before_data = before_data


def _last_error():
    try:
        return ctypes.get_last_error()
    except AttributeError:  # non-Windows (tests)
        return 0


def is_passbook_name(*names):
    return any(n and PASSBOOK_RE.search(n) for n in names)


def is_virtual_name(*names):
    return any(n and VIRTUAL_RE.search(n) for n in names)


def sort_printers(lst):
    """Passbook printers first, then the Windows default, real printers, virtual ones last."""
    def key(p):
        return (0 if p.get("passbook") else 1,
                0 if p.get("default") else 1,
                1 if p.get("virtual") else 0,
                (p.get("name") or "").lower())
    return sorted(lst, key=key)


def job_warning(status):
    msgs = []
    if status & JOB_STATUS_PAPEROUT:
        msgs.append("printer is out of paper / passbook not inserted")
    if status & JOB_STATUS_OFFLINE:
        msgs.append("printer is offline (switched off or cable out?)")
    if status & JOB_STATUS_USER_INTERVENTION:
        msgs.append("printer needs attention (cover / lever / paper)")
    if status & JOB_STATUS_BLOCKED_DEVQ:
        msgs.append("printer driver blocked the job")
    if status & JOB_STATUS_ERROR and not msgs:
        msgs.append("printer reported an error")
    if status & JOB_STATUS_PAUSED:
        msgs.append("job is paused in Windows")
    return "; ".join(msgs)


def _layout(data):
    """Interpret the ESC/P2 stream the web app builds and return the page layout.

    Returns a list of (x_inch, y_inch, text, cpi, bold) runs. Positions come from
    the same commands a real ESC/P printer obeys, so the driver (GDI) print lands
    where the raw print would: ESC J n moves down n/180", ESC 3 n sets the line
    spacing, ESC P/M/g/SI set the pitch, spaces before text give the left margin.
    Unknown ESC commands are skipped with their parameter bytes, never printed.
    """
    runs = []
    cpi, condensed, bold = 10, False, False
    ls = 30.0 / 180.0           # default 1/6 inch
    x = y = 0.0
    cur, cur_x = [], None
    pitch = lambda: 17.14 if (condensed and cpi == 10) else (20.0 if condensed and cpi == 12 else float(cpi))

    def flush():
        nonlocal cur, cur_x
        if cur:
            s = "".join(cur)
            if s.strip():
                lead = len(s) - len(s.lstrip(" "))
                runs.append((cur_x + lead / pitch(), y, s.strip(" ").rstrip(), pitch(), bold))
        cur, cur_x = [], None

    # parameter byte counts for one-letter ESC commands we do not act on
    skip1 = set(b"!-WwSUpqrsktRCNQlx+A")
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b == 0x1B and i + 1 < n:
            c = data[i + 1]
            i += 2
            if c == 0x40:                         # ESC @ reset
                flush(); cpi, condensed, bold, ls = 10, False, False, 30.0 / 180.0
            elif c == 0x4A and i < n:             # ESC J n  feed n/180
                flush(); y += data[i] / 180.0; x = 0.0; i += 1
            elif c == 0x33 and i < n:             # ESC 3 n  line spacing n/180
                ls = data[i] / 180.0; i += 1
            elif c == 0x32:                       # ESC 2  1/6 inch
                ls = 30.0 / 180.0
            elif c in (0x50, 0x4D, 0x67):         # ESC P / M / g
                flush(); cpi = {0x50: 10, 0x4D: 12, 0x67: 15}[c]
            elif c == 0x45:
                flush(); bold = True
            elif c == 0x46:
                flush(); bold = False
            elif c == 0x28 and i + 2 < n:         # ESC ( x nL nH ...
                i += 1; ln = data[i] | (data[i + 1] << 8); i += 2 + ln
            elif c in (0x24, 0x5C):               # ESC $ / ESC \ nL nH
                i += 2
            elif c in skip1:
                i += 1
            continue
        if b == 0x0F:
            flush(); condensed = True
        elif b == 0x12:
            flush(); condensed = False
        elif b == 0x0D:
            flush(); x = 0.0
        elif b == 0x0A:
            flush(); y += ls; x = 0.0
        elif b == 0x0C:
            flush(); break                        # one passbook page per job
        elif b == 0x09:
            if cur_x is None: cur_x = x
            cur.append(" " * 8)
        elif b >= 0x20:
            if cur_x is None: cur_x = x
            cur.append(chr(b))
        i += 1
    flush()
    return runs


class PRINTER_INFO_2W(ctypes.Structure):
    _fields_ = [
        ("pServerName", wintypes.LPWSTR),
        ("pPrinterName", wintypes.LPWSTR),
        ("pShareName", wintypes.LPWSTR),
        ("pPortName", wintypes.LPWSTR),
        ("pDriverName", wintypes.LPWSTR),
        ("pComment", wintypes.LPWSTR),
        ("pLocation", wintypes.LPWSTR),
        ("pDevMode", ctypes.c_void_p),
        ("pSepFile", wintypes.LPWSTR),
        ("pPrintProcessor", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
        ("pParameters", wintypes.LPWSTR),
        ("pSecurityDescriptor", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
        ("Priority", wintypes.DWORD),
        ("DefaultPriority", wintypes.DWORD),
        ("StartTime", wintypes.DWORD),
        ("UntilTime", wintypes.DWORD),
        ("Status", wintypes.DWORD),
        ("cJobs", wintypes.DWORD),
        ("AveragePPM", wintypes.DWORD),
    ]


class DOC_INFO_1W(ctypes.Structure):
    _fields_ = [
        ("pDocName", wintypes.LPWSTR),
        ("pOutputFile", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
    ]


class SYSTEMTIME(ctypes.Structure):
    _fields_ = [(n, wintypes.WORD) for n in ("wYear", "wMonth", "wDayOfWeek", "wDay",
                                              "wHour", "wMinute", "wSecond", "wMilliseconds")]


class JOB_INFO_1W(ctypes.Structure):
    _fields_ = [
        ("JobId", wintypes.DWORD),
        ("pPrinterName", wintypes.LPWSTR),
        ("pMachineName", wintypes.LPWSTR),
        ("pUserName", wintypes.LPWSTR),
        ("pDocument", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
        ("pStatus", wintypes.LPWSTR),
        ("Status", wintypes.DWORD),
        ("Priority", wintypes.DWORD),
        ("Position", wintypes.DWORD),
        ("TotalPages", wintypes.DWORD),
        ("PagesPrinted", wintypes.DWORD),
        ("Submitted", SYSTEMTIME),
    ]


class DOCINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_int),
        ("lpszDocName", wintypes.LPCWSTR),
        ("lpszOutput", wintypes.LPCWSTR),
        ("lpszDatatype", wintypes.LPCWSTR),
        ("fwType", wintypes.DWORD),
    ]


class LOGFONTW(ctypes.Structure):
    _fields_ = [
        ("lfHeight", ctypes.c_long),
        ("lfWidth", ctypes.c_long),
        ("lfEscapement", ctypes.c_long),
        ("lfOrientation", ctypes.c_long),
        ("lfWeight", ctypes.c_long),
        ("lfItalic", ctypes.c_ubyte),
        ("lfUnderline", ctypes.c_ubyte),
        ("lfStrikeOut", ctypes.c_ubyte),
        ("lfCharSet", ctypes.c_ubyte),
        ("lfOutPrecision", ctypes.c_ubyte),
        ("lfClipPrecision", ctypes.c_ubyte),
        ("lfQuality", ctypes.c_ubyte),
        ("lfPitchAndFamily", ctypes.c_ubyte),
        ("lfFaceName", ctypes.c_wchar * 32),
    ]


class SpoolBackend:
    def __init__(self):
        self.sp = ctypes.WinDLL("winspool.drv", use_last_error=True)
        sp = self.sp
        sp.OpenPrinterW.restype = wintypes.BOOL
        sp.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(ctypes.c_void_p),
                                    ctypes.c_void_p]
        sp.ClosePrinter.argtypes = [ctypes.c_void_p]
        sp.EnumPrintersW.restype = wintypes.BOOL
        sp.EnumPrintersW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.DWORD,
                                     ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.DWORD),
                                     ctypes.POINTER(wintypes.DWORD)]
        sp.StartDocPrinterW.restype = wintypes.DWORD
        sp.StartDocPrinterW.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        sp.EndDocPrinter.restype = wintypes.BOOL
        sp.EndDocPrinter.argtypes = [ctypes.c_void_p]
        sp.StartPagePrinter.restype = wintypes.BOOL
        sp.StartPagePrinter.argtypes = [ctypes.c_void_p]
        sp.EndPagePrinter.restype = wintypes.BOOL
        sp.EndPagePrinter.argtypes = [ctypes.c_void_p]
        sp.WritePrinter.restype = wintypes.BOOL
        sp.WritePrinter.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD)]
        sp.GetDefaultPrinterW.restype = wintypes.BOOL
        sp.GetDefaultPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        sp.GetJobW.restype = wintypes.BOOL
        sp.GetJobW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                               ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        self.cache = {}     # printer name -> last list entry

        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        g = self.gdi
        g.CreateDCW.restype = ctypes.c_void_p
        g.CreateDCW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                wintypes.LPCWSTR, ctypes.c_void_p]
        g.DeleteDC.argtypes = [ctypes.c_void_p]
        g.StartDocW.restype = ctypes.c_int
        g.StartDocW.argtypes = [ctypes.c_void_p, ctypes.POINTER(DOCINFOW)]
        g.EndDoc.restype = ctypes.c_int
        g.EndDoc.argtypes = [ctypes.c_void_p]
        g.StartPage.restype = ctypes.c_int
        g.StartPage.argtypes = [ctypes.c_void_p]
        g.EndPage.restype = ctypes.c_int
        g.EndPage.argtypes = [ctypes.c_void_p]
        g.CreateFontIndirectW.restype = ctypes.c_void_p
        g.CreateFontIndirectW.argtypes = [ctypes.POINTER(LOGFONTW)]
        g.SelectObject.restype = ctypes.c_void_p
        g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        g.DeleteObject.argtypes = [ctypes.c_void_p]
        g.SetBkMode.restype = ctypes.c_int
        g.SetBkMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        g.GetDeviceCaps.restype = ctypes.c_int
        g.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        g.SetTextAlign.restype = wintypes.UINT
        g.SetTextAlign.argtypes = [ctypes.c_void_p, wintypes.UINT]
        g.ExtTextOutW.restype = wintypes.BOOL
        g.ExtTextOutW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT, ctypes.c_void_p, wintypes.LPCWSTR,
                                  wintypes.UINT, ctypes.c_void_p]

    def _open(self, name):
        h = ctypes.c_void_p()
        if not self.sp.OpenPrinterW(name, ctypes.byref(h), None):
            raise SpoolError("Cannot open printer '%s'" % name, _last_error(), before_data=True)
        return h

    def default_printer(self):
        size = wintypes.DWORD(0)
        self.sp.GetDefaultPrinterW(None, ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_unicode_buffer(size.value + 1)
        if not self.sp.GetDefaultPrinterW(buf, ctypes.byref(size)):
            return ""
        return buf.value

    def list_printers(self):
        flags = PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
        need = wintypes.DWORD(0)
        count = wintypes.DWORD(0)
        self.sp.EnumPrintersW(flags, None, 2, None, 0,
                              ctypes.byref(need), ctypes.byref(count))
        if need.value == 0:
            return []
        buf = ctypes.create_string_buffer(need.value)
        if not self.sp.EnumPrintersW(flags, None, 2, buf, need.value,
                                     ctypes.byref(need), ctypes.byref(count)):
            raise SpoolError("EnumPrinters failed", _last_error())
        try:
            dflt = self.default_printer()
        except Exception:
            dflt = ""
        arr = ctypes.cast(buf, ctypes.POINTER(PRINTER_INFO_2W))
        out = []
        for i in range(count.value):
            p = arr[i]
            name = p.pPrinterName or ""
            if not name:
                continue
            driver = p.pDriverName or ""
            port = p.pPortName or ""
            attrs = int(p.Attributes)
            status = int(p.Status)
            out.append({
                "id": PREFIX + name,
                "name": name,
                "description": driver,
                "port": port,
                "model": driver,
                "kind": "spooler",
                "default": bool(dflt) and name == dflt,
                "passbook": is_passbook_name(name, driver),
                "virtual": is_virtual_name(name, driver, port),
                "offline": bool(attrs & PRINTER_ATTRIBUTE_WORK_OFFLINE
                                or status & PRINTER_STATUS_OFFLINE),
                "use_offline": bool(attrs & PRINTER_ATTRIBUTE_WORK_OFFLINE),
                "status": status,
                "jobs": int(p.cJobs),
            })
        out = sort_printers(out)
        self.cache = {p["name"]: p for p in out}
        return out

    def write_raw(self, path, data):
        """Send raw bytes through the spooler. Returns {"bytes", "via", "warning"}."""
        name = path[len(PREFIX):] if path.startswith(PREFIX) else path
        info = self.cache.get(name)
        if info is None:
            try:
                self.list_printers()
            except Exception:
                pass
            info = self.cache.get(name)
        if info and info.get("use_offline"):
            raise SpoolError("Windows has '%s' set to 'Use Printer Offline'. Open Settings > "
                             "Printers, click the printer, Open print queue > Printer menu and "
                             "untick 'Use Printer Offline'." % name, before_data=True)
        written, warning = self._submit(path, data, "RAW")
        return {"bytes": written, "via": "spooler-raw", "warning": warning}

    def write_text(self, path, data, outfile=None):
        """Render the slip through the printer driver with GDI (BmBooks path).

        Positions and pitch are read from the ESC/P stream (see _layout) and
        converted with the printer's real DPI, so text is the right size and
        lands on the same spot as a raw ESC/P print.
        """
        name = path[len(PREFIX):] if path.startswith(PREFIX) else path
        runs = _layout(data)
        g = self.gdi
        hdc = g.CreateDCW("WINSPOOL", name, None, None)
        if not hdc:
            raise OSError(ctypes.get_last_error(), "CreateDC failed: %s" % name)
        fonts = {}
        try:
            dpx = g.GetDeviceCaps(hdc, 88) or 180     # LOGPIXELSX
            dpy = g.GetDeviceCaps(hdc, 90) or 180     # LOGPIXELSY
            offx = g.GetDeviceCaps(hdc, 112)          # PHYSICALOFFSETX
            offy = g.GetDeviceCaps(hdc, 113)          # PHYSICALOFFSETY
            doc = DOCINFOW()
            doc.cbSize = ctypes.sizeof(DOCINFOW)
            doc.lpszDocName = "UltraAccounting Passbook"
            if outfile:
                doc.lpszOutput = outfile
            if g.StartDocW(hdc, ctypes.byref(doc)) <= 0:
                raise OSError(ctypes.get_last_error(), "StartDoc failed")
            try:
                if g.StartPage(hdc) <= 0:
                    raise OSError(ctypes.get_last_error(), "StartPage failed")
                try:
                    g.SetBkMode(hdc, 1)
                    g.SetTextAlign(hdc, 0)            # TA_TOP | TA_LEFT
                    for (xi, yi, text, pitch, bold) in runs:
                        cw = dpx / pitch                       # one character cell
                        key = (round(pitch, 2), bold)
                        if key not in fonts:
                            lf = LOGFONTW()
                            # Courier New: char width ~0.6 em, so em = cell / 0.6
                            lf.lfHeight = -int(round(cw / 0.6 * dpy / dpx))
                            lf.lfWeight = 700 if bold else 400
                            lf.lfPitchAndFamily = 0x31         # FIXED_PITCH | FF_MODERN
                            lf.lfFaceName = "Courier New"
                            fonts[key] = g.CreateFontIndirectW(ctypes.byref(lf))
                        g.SelectObject(hdc, fonts[key])
                        dx = (ctypes.c_int * len(text))(*([int(round(cw))] * len(text)))
                        px = int(round(xi * dpx)) - offx
                        py = int(round(yi * dpy)) - offy
                        g.ExtTextOutW(hdc, max(0, px), max(0, py), 0, None,
                                      text, len(text), dx)
                finally:
                    g.EndPage(hdc)
            finally:
                g.EndDoc(hdc)
        finally:
            for f in fonts.values():
                if f:
                    g.DeleteObject(f)
            g.DeleteDC(hdc)
        return len(data)

    def _start_doc(self, h, datatype):
        doc = DOC_INFO_1W("UltraAccounting Passbook", None, datatype)
        job = self.sp.StartDocPrinterW(h, 1, ctypes.byref(doc))
        return job, (0 if job else _last_error())

    def _job_status(self, h, job):
        """Return the job Status bits, or None when the job has left the queue."""
        need = wintypes.DWORD(0)
        self.sp.GetJobW(h, job, 1, None, 0, ctypes.byref(need))
        if not need.value:
            return None
        buf = ctypes.create_string_buffer(max(need.value, ctypes.sizeof(JOB_INFO_1W)))
        if not self.sp.GetJobW(h, job, 1, buf, len(buf), ctypes.byref(need)):
            return None
        return int(ctypes.cast(buf, ctypes.POINTER(JOB_INFO_1W))[0].Status)

    def _watch(self, h, job, seconds=None):
        seconds = JOB_WATCH_SECONDS if seconds is None else seconds
        end = time.monotonic() + seconds
        bad = (JOB_STATUS_ERROR | JOB_STATUS_OFFLINE | JOB_STATUS_PAPEROUT
               | JOB_STATUS_BLOCKED_DEVQ | JOB_STATUS_USER_INTERVENTION | JOB_STATUS_PAUSED)
        while True:
            try:
                st = self._job_status(h, job)
            except Exception:
                return ""
            if st is None or st & (JOB_STATUS_PRINTED | JOB_STATUS_COMPLETE):
                return ""
            if st & bad:
                return job_warning(st)
            if time.monotonic() >= end:
                return ""
            time.sleep(0.25)

    def _submit(self, path, data, datatype):
        """OpenPrinterW -> StartDocPrinterW(datatype) -> StartPagePrinter ->
        WritePrinter (loop) -> EndPagePrinter -> EndDocPrinter -> ClosePrinter.
        Returns (bytes_written, warning)."""
        name = path[len(PREFIX):] if path.startswith(PREFIX) else path
        h = self._open(name)
        warning = ""
        try:
            job, err = self._start_doc(h, datatype)
            if not job and datatype == "RAW" and err == ERROR_INVALID_DATATYPE:
                # v4 (XPS) driver: RAW is not accepted, XPS_PASS passes bytes through
                job, err = self._start_doc(h, "XPS_PASS")
            if not job:
                raise SpoolError("StartDocPrinter failed on '%s'" % name, err, before_data=True)
            try:
                if not self.sp.StartPagePrinter(h):
                    raise SpoolError("StartPagePrinter failed", _last_error())
                try:
                    off, total = 0, len(data)
                    while off < total:
                        chunk = data[off:off + 65536]
                        buf = ctypes.create_string_buffer(chunk, len(chunk))
                        written = wintypes.DWORD(0)
                        if not self.sp.WritePrinter(h, buf, len(chunk), ctypes.byref(written)):
                            raise SpoolError("WritePrinter failed", _last_error())
                        if written.value == 0:
                            raise SpoolError("WritePrinter accepted 0 bytes")
                        off += written.value
                finally:
                    self.sp.EndPagePrinter(h)
            finally:
                self.sp.EndDocPrinter(h)
            warning = self._watch(h, job)
        finally:
            self.sp.ClosePrinter(h)
        return len(data), warning

    def ask_pairing(self, origin):
        raise NotImplementedError   # handled by ultra_print_helper.ask_pairing_box
