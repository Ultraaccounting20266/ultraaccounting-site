"""Windows spooler backend for UltraAccounting Print Helper.

The stock helper finds printers only through the USBPRINT device interface
({28d78fad-...}). On a normal shop PC the passbook printer is installed with the
Epson driver on a spooler port (USB001 / LPT1), so USBPRINT enumerates nothing
and the web app shows "No USB printer found".

This backend enumerates the Windows print spooler instead (EnumPrintersW level 2)
and submits raw ESC/P bytes with StartDocPrinterW(datatype="RAW") - the same path
BmBooks uses through System.Printing. Works with any installed driver.

Printer ids are returned as "spool:<printer name>" so the caller can tell them
apart from USBPRINT device paths.
"""

import ctypes
from ctypes import wintypes

PREFIX = "spool:"

PRINTER_ENUM_LOCAL = 0x00000002
PRINTER_ENUM_CONNECTIONS = 0x00000004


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
            raise OSError(ctypes.get_last_error(), "OpenPrinter failed: %s" % name)
        return h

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
            raise OSError(ctypes.get_last_error(), "EnumPrinters failed")
        arr = ctypes.cast(buf, ctypes.POINTER(PRINTER_INFO_2W))
        out = []
        for i in range(count.value):
            p = arr[i]
            name = p.pPrinterName or ""
            if not name:
                continue
            out.append({
                "id": PREFIX + name,
                "name": name,
                "description": p.pDriverName or "",
                "port": p.pPortName or "",
                "model": p.pDriverName or "",
            })
        return out

    def write_raw(self, path, data):
        return self._submit(path, data, "RAW")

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

    def _submit(self, path, data, datatype):
        name = path[len(PREFIX):] if path.startswith(PREFIX) else path
        h = self._open(name)
        try:
            doc = DOC_INFO_1W("UltraAccounting Passbook", None, datatype)
            if not self.sp.StartDocPrinterW(h, 1, ctypes.byref(doc)):
                raise OSError(ctypes.get_last_error(), "StartDocPrinter failed")
            try:
                if not self.sp.StartPagePrinter(h):
                    raise OSError(ctypes.get_last_error(), "StartPagePrinter failed")
                try:
                    buf = ctypes.create_string_buffer(data, len(data))
                    written = wintypes.DWORD(0)
                    if not self.sp.WritePrinter(h, buf, len(data), ctypes.byref(written)):
                        raise OSError(ctypes.get_last_error(), "WritePrinter failed")
                    if written.value != len(data):
                        raise OSError("short write: %d of %d bytes"
                                      % (written.value, len(data)))
                finally:
                    self.sp.EndPagePrinter(h)
            finally:
                self.sp.EndDocPrinter(h)
        finally:
            self.sp.ClosePrinter(h)
        return len(data)

    def ask_pairing(self, origin):
        raise NotImplementedError
