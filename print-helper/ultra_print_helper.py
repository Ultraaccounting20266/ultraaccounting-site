"""UltraAccounting Print Helper - core (HTTP API, pairing, USBPRINT fallback)

A tiny local HTTP service (127.0.0.1:8765 only) that lets the UltraAccounting
Passbook web app send raw printer bytes (ESC/P, Olivetti PR2) to a printer on
this PC without the browser print dialog.

1.4:
  * Main print path is the Windows print spooler (spool_backend.py):
    EnumPrintersW level 2 + StartDocPrinterW(datatype "RAW") + WritePrinter.
    The USBPRINT device path below ({28d78fad-...}, CreateFile + WriteFile) is
    kept as a fallback only.
  * Pair once: the site origin is trusted out of the box, and any other website
    the user answers "Yes" for is remembered in config.json, so the Yes box is
    shown only once per website.
  * CORS preflight answers Chrome Private Network Access / Local Network Access
    (Access-Control-Allow-Private-Network: true).
  * Exclusive port bind, so a second helper can never share port 8765.

Only plain Python + ctypes here (no pywin32).

HTTP API (unchanged from 1.0 - the Passbook page needs no change):
  GET  /status    {ok, app, version, platform, paired, ...}
  GET  /pair      {ok, token}
  GET  /printers  {ok, printers:[{id, name, description, port, model, ...}]}
  POST /print     {printer, data | data_b64, profile, copies}
"""

import base64
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

VERSION = "1.4.0"
APP_NAME = "UltraPrintHelper"
HOST = "127.0.0.1"
PORT = 8765
SITE_ORIGIN = "https://ultraaccounting-software.onrender.com"
ALLOWED_ORIGINS = {SITE_ORIGIN}          # trusted out of the box (no Yes box)
DEFAULT_PROFILE = "pr2"                  # Olivetti PR2 (Epson PLQ-20/30 in PR2 mode)
KNOWN_PROFILES = ("pr2", "epson", "generic", "custom", "driver")
MAX_BODY = 512 * 1024          # 512 KB is far more than a passbook page
MAX_COPIES = 10
WRITE_TIMEOUT = 30.0           # seconds
PAIR_REFUSE_COOLDOWN = 60.0    # after "No", the same website cannot re-open the box for 60 s

IS_WINDOWS = sys.platform == "win32"


# ---------------------------------------------------------------- paths/log
def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, APP_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def setup_logging():
    log = logging.getLogger(APP_NAME)
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    try:
        from logging.handlers import RotatingFileHandler
        h = RotatingFileHandler(os.path.join(data_dir(), "log.txt"),
                                maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
    except Exception:  # pragma: no cover
        h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    return log


LOG = setup_logging()


def load_or_create_token():
    p = os.path.join(data_dir(), "token.txt")
    try:
        with open(p, "r", encoding="ascii") as f:
            t = f.read().strip()
        if len(t) >= 32:
            return t
    except FileNotFoundError:
        pass
    t = secrets.token_hex(24)
    with open(p, "w", encoding="ascii") as f:
        f.write(t)
    LOG.info("New pairing token created")
    return t


# ---------------------------------------------------------------- config (pair once)
def normalize_origin(origin):
    """Return scheme://host[:port] in lower case, or "" if it is not a web origin."""
    if not origin or not isinstance(origin, str) or origin == "null":
        return ""
    try:
        u = urlparse(origin.strip())
    except Exception:
        return ""
    if u.scheme not in ("http", "https") or not u.hostname:
        return ""
    if u.path.strip("/") or u.query or u.fragment or u.username or u.password:
        return ""
    host = u.hostname.lower()
    try:
        port = u.port
    except ValueError:
        return ""
    default = 443 if u.scheme == "https" else 80
    return "%s://%s%s" % (u.scheme, host, "" if port in (None, default) else ":%d" % port)


def is_localhost_origin(origin):
    o = normalize_origin(origin)
    if not o.startswith("http://"):
        return False
    return urlparse(o).hostname in ("localhost", "127.0.0.1")


class Config:
    """%APPDATA%\\UltraPrintHelper\\config.json

    {
      "paired_origins": ["https://other-site.example"],   # websites the user said Yes to
      "trust_site": true,                                  # site origin needs no Yes box
      "default_profile": "pr2"                             # used when a request has no profile
    }
    """

    DEFAULTS = {"paired_origins": [], "trust_site": True, "default_profile": DEFAULT_PROFILE}

    def __init__(self, path=None):
        self.path = path or os.path.join(data_dir(), "config.json")
        self.lock = threading.Lock()
        self.data = dict(self.DEFAULTS)
        self.load()
        # 1.3.1 compatibility: UPH_AUTOPAIR=0 brings the Yes box back for the site too
        if os.environ.get("UPH_AUTOPAIR") == "0":
            self.data["trust_site"] = False

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                for k in self.DEFAULTS:
                    if k in d:
                        self.data[k] = d[k]
        except FileNotFoundError:
            pass
        except Exception as e:
            LOG.warning("config.json unreadable (%s) - using defaults", e)
        po = self.data.get("paired_origins")
        self.data["paired_origins"] = sorted({normalize_origin(o) for o in po
                                              if normalize_origin(o)}) if isinstance(po, list) else []
        if self.data.get("default_profile") not in KNOWN_PROFILES:
            self.data["default_profile"] = DEFAULT_PROFILE

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    @property
    def default_profile(self):
        return self.data.get("default_profile") or DEFAULT_PROFILE

    def trusted(self, origin):
        """True when this website may get the token without a Yes box."""
        o = normalize_origin(origin)
        if not o:
            return False
        if self.data.get("trust_site", True) and o in {normalize_origin(x) for x in ALLOWED_ORIGINS}:
            return True
        return o in self.data["paired_origins"]

    def remember(self, origin):
        o = normalize_origin(origin)
        if not o:
            return
        with self.lock:
            if o not in self.data["paired_origins"]:
                self.data["paired_origins"].append(o)
                self.data["paired_origins"].sort()
                try:
                    self.save()
                except Exception as e:
                    LOG.warning("Could not save config.json: %s", e)
        LOG.info("Remembered website %s (no Yes box next time)", o)

    def forget_all(self):
        with self.lock:
            self.data["paired_origins"] = []
            try:
                self.save()
            except Exception as e:
                LOG.warning("Could not save config.json: %s", e)
        LOG.info("Forgot all remembered websites")


# ---------------------------------------------------------------- origin rules
def origin_allowed(origin, config=None):
    """Origins that may use the API (CORS + token): trusted / remembered sites,
    and http://localhost for local testing. Kept for 1.0 compatibility."""
    if not origin:
        return False
    if is_localhost_origin(origin):
        return True
    if config is not None:
        return config.trusted(origin)
    return normalize_origin(origin) in {normalize_origin(x) for x in ALLOWED_ORIGINS} \
        and origin == normalize_origin(origin)


def origin_pairable(origin):
    """Origins that may ask for the Yes box: any https website, or localhost."""
    o = normalize_origin(origin)
    if not o or o != origin.strip().rstrip("/"):
        return False
    return o.startswith("https://") or is_localhost_origin(o)


def host_allowed(host):
    # Blocks DNS-rebinding: the Host header must be our loopback address.
    if not host:
        return False
    h = host.split(":")[0].strip().lower()
    return h in ("127.0.0.1", "localhost")


def ask_pairing_box(origin):
    """Windows Yes/No box for a website that is not trusted yet."""
    if not IS_WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    MB_YESNO, MB_ICONQUESTION = 0x4, 0x20
    MB_TOPMOST, MB_SETFOREGROUND, MB_SYSTEMMODAL = 0x40000, 0x10000, 0x1000
    IDYES = 6
    text = ("The website\n\n%s\n\nwants to print on the printers of this computer "
            "using UltraAccounting Print Helper.\n\nAllow?\n\n(Yes is remembered for this "
            "website, so you are asked only once.)" % origin)
    r = user32.MessageBoxW(None, text, "UltraAccounting Print Helper",
                           MB_YESNO | MB_ICONQUESTION | MB_TOPMOST
                           | MB_SETFOREGROUND | MB_SYSTEMMODAL)
    return r == IDYES


# ---------------------------------------------------------------- Windows backend
# ---------------------------------------------------------------- Windows backend
class WindowsBackend:
    """USBPRINT enumeration + raw write via ctypes (no pywin32).

    In 1.4 this is the FALLBACK path only: it is used for a USB printer that has
    no Windows print queue, or when the spooler cannot even open/start a job.
    """

    GUID_USBPRINT = "{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        self.wt = wintypes
        self.setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                        ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]

        class SP_DEVINFO_DATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                        ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]

        self.GUID = GUID
        self.SP_DEVICE_INTERFACE_DATA = SP_DEVICE_INTERFACE_DATA
        self.SP_DEVINFO_DATA = SP_DEVINFO_DATA

        sa = self.setupapi
        sa.SetupDiGetClassDevsW.restype = ctypes.c_void_p
        sa.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR,
                                            wintypes.HWND, wintypes.DWORD]
        sa.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
        sa.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                                   ctypes.POINTER(GUID), wintypes.DWORD,
                                                   ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
        sa.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
        sa.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p,
                                                        ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                        ctypes.c_void_p, wintypes.DWORD,
                                                        ctypes.POINTER(wintypes.DWORD),
                                                        ctypes.POINTER(SP_DEVINFO_DATA)]
        sa.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
        sa.SetupDiGetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p,
                                                         ctypes.POINTER(SP_DEVINFO_DATA),
                                                         wintypes.DWORD,
                                                         ctypes.POINTER(wintypes.DWORD),
                                                         ctypes.c_void_p, wintypes.DWORD,
                                                         ctypes.POINTER(wintypes.DWORD)]
        sa.SetupDiOpenDeviceInterfaceRegKey.restype = ctypes.c_void_p
        sa.SetupDiOpenDeviceInterfaceRegKey.argtypes = [ctypes.c_void_p,
                                                        ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                        wintypes.DWORD, wintypes.DWORD]
        sa.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

        k = self.k32
        k.CreateFileW.restype = ctypes.c_void_p
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p]
        k.WriteFile.restype = wintypes.BOOL
        k.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.DeviceIoControl.restype = wintypes.BOOL
        k.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                      wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.advapi.RegQueryValueExW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                                 ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
                                                 ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        self.advapi.RegCloseKey.argtypes = [ctypes.c_void_p]
        self.user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR,
                                            wintypes.LPCWSTR, wintypes.UINT]

    def _guid(self):
        import uuid
        u = uuid.UUID(self.GUID_USBPRINT)
        g = self.GUID()
        g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g

    def _reg_prop(self, hdev, devinfo, prop):
        ct, wt = self.ct, self.wt
        buf = ct.create_unicode_buffer(512)
        need = wt.DWORD(0)
        typ = wt.DWORD(0)
        if self.setupapi.SetupDiGetDeviceRegistryPropertyW(hdev, ct.byref(devinfo), prop,
                                                           ct.byref(typ), buf, ct.sizeof(buf),
                                                           ct.byref(need)):
            return buf.value.strip()
        return ""

    def _port_name(self, hdev, ifdata):
        # HKLM\...\DeviceClasses\{usbprint}\...\#\Device Parameters: "Base Name" + "Port Number"
        ct, wt = self.ct, self.wt
        KEY_READ = 0x20019
        hkey = self.setupapi.SetupDiOpenDeviceInterfaceRegKey(hdev, ct.byref(ifdata), 0, KEY_READ)
        if not hkey or hkey == ct.c_void_p(-1).value:
            return ""
        try:
            num = wt.DWORD(0)
            sz = wt.DWORD(4)
            ok_num = self.advapi.RegQueryValueExW(hkey, "Port Number", None, None,
                                                  ct.byref(num), ct.byref(sz)) == 0
            name = ct.create_unicode_buffer(64)
            sz2 = wt.DWORD(ct.sizeof(name))
            ok_name = self.advapi.RegQueryValueExW(hkey, "Base Name", None, None,
                                                   name, ct.byref(sz2)) == 0
            if ok_num:
                return "%s%03d" % (name.value if ok_name and name.value else "USB", num.value)
        finally:
            self.advapi.RegCloseKey(hkey)
        return ""

    def _ieee1284_id(self, path):
        ct, wt = self.ct, self.wt
        IOCTL_USBPRINT_GET_1284_ID = 0x220034
        h = self._open(path, write=False)
        if h is None:
            return ""
        try:
            buf = ct.create_string_buffer(1024)
            got = wt.DWORD(0)
            if self.k32.DeviceIoControl(h, IOCTL_USBPRINT_GET_1284_ID, None, 0, buf,
                                        ct.sizeof(buf), ct.byref(got), None) and got.value > 2:
                raw = buf.raw[2:got.value]  # first 2 bytes = length
                return raw.decode("latin-1", "replace").strip("\x00 ")
        finally:
            self.k32.CloseHandle(h)
        return ""

    @staticmethod
    def parse_1284(dev_id):
        out = {}
        for part in dev_id.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                out[k.strip().upper()] = v.strip()
        mfg = out.get("MFG") or out.get("MANUFACTURER") or ""
        mdl = out.get("MDL") or out.get("MODEL") or ""
        return (mfg + " " + mdl).strip()

    def list_printers(self):
        ct, wt = self.ct, self.wt
        DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x2, 0x10
        SPDRP_DEVICEDESC, SPDRP_FRIENDLYNAME = 0x0, 0xC
        guid = self._guid()
        hdev = self.setupapi.SetupDiGetClassDevsW(ct.byref(guid), None, None,
                                                  DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
        if not hdev or hdev == ct.c_void_p(-1).value:
            raise OSError("SetupDiGetClassDevs failed: %d" % ct.get_last_error())
        result = []
        try:
            idx = 0
            while True:
                ifdata = self.SP_DEVICE_INTERFACE_DATA()
                ifdata.cbSize = ct.sizeof(self.SP_DEVICE_INTERFACE_DATA)
                if not self.setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ct.byref(guid),
                                                                 idx, ct.byref(ifdata)):
                    break
                idx += 1
                need = wt.DWORD(0)
                self.setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ct.byref(ifdata), None, 0,
                                                               ct.byref(need), None)
                if not need.value:
                    continue
                buf = ct.create_string_buffer(need.value + 8)
                # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize: 8 on 64-bit, 6 on 32-bit
                ct.c_uint32.from_buffer(buf).value = 8 if ct.sizeof(ct.c_void_p) == 8 else 6
                devinfo = self.SP_DEVINFO_DATA()
                devinfo.cbSize = ct.sizeof(self.SP_DEVINFO_DATA)
                if not self.setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ct.byref(ifdata), buf,
                                                                      need.value + 8, None,
                                                                      ct.byref(devinfo)):
                    continue
                path = ct.wstring_at(ct.addressof(buf) + 4)
                friendly = (self._reg_prop(hdev, devinfo, SPDRP_FRIENDLYNAME)
                            or self._reg_prop(hdev, devinfo, SPDRP_DEVICEDESC))
                port = self._port_name(hdev, ifdata)
                model = ""
                try:
                    model = self.parse_1284(self._ieee1284_id(path))
                except Exception as e:  # pragma: no cover
                    LOG.info("1284 id read failed: %s", e)
                name = model or friendly or "USB printer"
                result.append({"id": path, "name": name, "description": friendly,
                               "port": port, "model": model})
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(hdev)
        return result

    def _open(self, path, write=True):
        ct = self.ct
        GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
        FILE_SHARE_READ, FILE_SHARE_WRITE = 0x1, 0x2
        OPEN_EXISTING = 3
        access = GENERIC_WRITE | GENERIC_READ if write else GENERIC_READ
        h = self.k32.CreateFileW(path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                                 OPEN_EXISTING, 0, None)
        if not h or h == ct.c_void_p(-1).value:
            if write:  # some drivers refuse GENERIC_READ; retry write-only
                h = self.k32.CreateFileW(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                         None, OPEN_EXISTING, 0, None)
                if h and h != ct.c_void_p(-1).value:
                    return h
            return None
        return h

    def write_raw(self, path, data):
        ct, wt = self.ct, self.wt
        h = self._open(path, write=True)
        if h is None:
            raise OSError("Cannot open printer (error %d). Is it switched on and connected?"
                          % ct.get_last_error())
        state = {"done": 0, "err": None}

        def work():
            try:
                off = 0
                while off < len(data):
                    chunk = data[off:off + 4096]
                    n = wt.DWORD(0)
                    cbuf = ct.create_string_buffer(chunk, len(chunk))
                    if not self.k32.WriteFile(h, cbuf, len(chunk), ct.byref(n), None):
                        state["err"] = "WriteFile failed (error %d)" % ct.get_last_error()
                        return
                    if n.value == 0:
                        state["err"] = "Printer accepted 0 bytes"
                        return
                    off += n.value
                    state["done"] = off
            except Exception as e:  # pragma: no cover
                state["err"] = str(e)

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(WRITE_TIMEOUT)
        if t.is_alive():
            try:
                self.k32.CancelIoEx(h, None)
            except Exception:
                pass
            t.join(2)
            self.k32.CloseHandle(h)
            raise OSError("Printer did not take the data in %d s (paper/cover/offline?)"
                          % WRITE_TIMEOUT)
        self.k32.CloseHandle(h)
        if state["err"]:
            raise OSError(state["err"])
        return state["done"]

    def ask_pairing(self, origin):
        return ask_pairing_box(origin)


class NoBackend:
    """Used on non-Windows systems (development only)."""

    def list_printers(self):
        return []

    def write_raw(self, path, data):
        raise OSError("Printing works only on Windows")

    def ask_pairing(self, origin):
        return False


# ---------------------------------------------------------------- request logic
PAIR_ROUTES = ("/pair",)
TOKEN_ROUTES = ("/printers", "/print")


class Helper:
    def __init__(self, backend, token, config=None):
        self.backend = backend
        self.token = token
        self.config = config if config is not None else Config()
        self.pair_lock = threading.Lock()
        self.print_lock = threading.Lock()
        self.known = {}       # id -> printer dict, from last /printers
        self.refused = {}     # origin -> time of last "No"

    # ---- helpers
    def _cors(self, origin):
        return {
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-Helper-Token",
            # Chrome Private Network Access / Local Network Access: a public https
            # page calling 127.0.0.1 needs this on the preflight answer.
            "Access-Control-Allow-Private-Network": "true",
            "Access-Control-Max-Age": "600",
        }

    def _refresh_known(self):
        ps = self.backend.list_printers()
        self.known = {p["id"]: p for p in ps}
        return ps

    def resolve_printer(self, ref):
        """Find a printer by id ("spool:<name>", USB device path) or by its Windows
        name (case-insensitive). Re-reads the printer list once if needed."""
        for attempt in (0, 1):
            if attempt or not self.known:
                try:
                    self._refresh_known()
                except Exception as e:
                    LOG.warning("printer list failed: %s", e)
            if ref in self.known:
                return ref
            low = ref.strip().lower()
            if low.startswith("spool:"):
                low = low[6:]
            for pid, p in self.known.items():
                if (p.get("name") or "").strip().lower() == low:
                    return pid
        return None

    # returns (status, headers(dict), body(bytes))
    def handle(self, method, path, headers, body=b""):
        origin = (headers.get("Origin") or headers.get("origin") or "").strip()
        host = headers.get("Host") or headers.get("host") or ""
        route = urlparse(path).path.rstrip("/") or "/"

        known_origin = bool(origin) and origin_allowed(origin, self.config)
        pair_only = (bool(origin) and not known_origin and route in PAIR_ROUTES
                     and origin_pairable(origin))
        cors = self._cors(origin) if (known_origin or pair_only) else {}

        def reply(status, obj):
            h = dict(cors)
            h["Content-Type"] = "application/json; charset=utf-8"
            h["Cache-Control"] = "no-store"
            return status, h, json.dumps(obj).encode("utf-8")

        if not host_allowed(host):
            return reply(403, {"ok": False, "error": "bad host"})
        if origin and not (known_origin or pair_only):
            LOG.warning("Blocked origin %s %s %s", origin, method, route)
            return 403, {"Content-Type": "application/json; charset=utf-8",
                         "Cache-Control": "no-store"}, \
                b'{"ok": false, "error": "origin not allowed"}'

        if method == "OPTIONS":
            return 204, dict(cors), b""

        if method == "GET" and route == "/status":
            return reply(200, {"ok": True, "app": APP_NAME, "version": VERSION,
                               "platform": sys.platform,
                               "paired": self._token_ok(headers),
                               "trusted": bool(origin) and self.config.trusted(origin),
                               "default_profile": self.config.default_profile,
                               "backend": "spooler-raw"})

        if method == "GET" and route == "/pair":
            return self._pair(origin, reply)

        if route in TOKEN_ROUTES and not self._token_ok(headers):
            return reply(401, {"ok": False, "error": "not paired"})

        if method == "GET" and route == "/printers":
            try:
                ps = self._refresh_known()
            except Exception as e:
                LOG.exception("list printers failed")
                return reply(500, {"ok": False, "error": str(e)})
            return reply(200, {"ok": True, "printers": ps,
                               "default_profile": self.config.default_profile})

        if method == "POST" and route == "/print":
            return self._print(body, reply)

        return reply(404, {"ok": False, "error": "not found"})

    def _pair(self, origin, reply):
        if not origin:
            return reply(403, {"ok": False, "error": "origin required"})
        if self.config.trusted(origin):
            LOG.info("Pairing: %s is trusted/remembered - no box", origin)
            return reply(200, {"ok": True, "token": self.token, "remembered": True})
        last = self.refused.get(origin)
        if last and time.time() - last < PAIR_REFUSE_COOLDOWN:
            return reply(429, {"ok": False, "error": "refused on the computer - try again in a minute"})
        if not self.pair_lock.acquire(blocking=False):
            return reply(409, {"ok": False, "error": "a pairing window is already open"})
        try:
            LOG.info("Pairing asked by %s", origin)
            if self.backend.ask_pairing(origin):
                self.config.remember(origin)
                self.refused.pop(origin, None)
                LOG.info("Pairing allowed for %s", origin)
                return reply(200, {"ok": True, "token": self.token, "remembered": True})
            self.refused[origin] = time.time()
            LOG.info("Pairing refused for %s", origin)
            return reply(403, {"ok": False, "error": "refused on the computer"})
        finally:
            self.pair_lock.release()

    def _print(self, body, reply):
        try:
            req = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(req, dict):
                raise ValueError
        except Exception:
            return reply(400, {"ok": False, "error": "bad json"})
        try:
            printer, data, copies = self.parse_print(req)
        except ValueError as e:
            return reply(400, {"ok": False, "error": str(e)})
        profile = req.get("profile")
        if not isinstance(profile, str) or not profile.strip():
            profile = self.config.default_profile
        profile = profile.strip().lower()
        pid = self.resolve_printer(printer)
        if pid is None:
            return reply(404, {"ok": False, "error": "printer not found - press Refresh"})
        pname = self.known.get(pid, {}).get("name", pid)
        warning = ""
        via = ""
        with self.print_lock:
            try:
                total = 0
                for _ in range(copies):
                    r = self._write(pid, data, profile)
                    if isinstance(r, dict):
                        total += int(r.get("bytes", 0))
                        via = r.get("via", via)
                        warning = r.get("warning") or warning
                    else:
                        total += int(r)
            except Exception as e:
                LOG.error("Print failed on %s (profile %s): %s", pname, profile, e)
                return reply(502, {"ok": False, "error": str(e)})
        LOG.info("Printed %d bytes x%d on %s (profile %s, via %s)%s", len(data), copies,
                 pname, profile, via or "?", (" WARNING " + warning) if warning else "")
        out = {"ok": True, "bytes": total, "copies": copies, "printer": pname,
               "profile": profile}
        if via:
            out["via"] = via
        if warning:
            out["warning"] = warning
        return reply(200, out)

    def _write(self, pid, data, profile):
        if hasattr(self.backend, "write_job"):
            return self.backend.write_job(pid, data, profile)
        return self.backend.write_raw(pid, data)

    def _token_ok(self, headers):
        t = headers.get("X-Helper-Token") or headers.get("x-helper-token") or ""
        return bool(t) and secrets.compare_digest(t, self.token)

    @staticmethod
    def parse_print(req):
        printer = req.get("printer")
        if not isinstance(printer, str) or not printer.strip():
            raise ValueError("printer missing")
        if "data_b64" in req:
            try:
                data = base64.b64decode(req["data_b64"], validate=True)
            except Exception:
                raise ValueError("bad data_b64")
        else:
            text = req.get("data")
            if not isinstance(text, str):
                raise ValueError("data missing")
            try:
                data = text.encode("latin-1")
            except UnicodeEncodeError:
                raise ValueError("data must be plain ASCII / 8-bit text")
        if not data:
            raise ValueError("nothing to print")
        try:
            copies = int(req.get("copies", 1))
        except Exception:
            raise ValueError("bad copies")
        copies = max(1, min(MAX_COPIES, copies))
        return printer, data, copies


# ---------------------------------------------------------------- HTTP server
def make_handler(helper):
    class H(BaseHTTPRequestHandler):
        server_version = "UltraPrintHelper/" + VERSION
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet; we log ourselves
            pass

        def _go(self, method):
            body = b""
            if method == "POST":
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if n > MAX_BODY or n < 0:
                    self.send_response(413)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    return
                body = self.rfile.read(n) if n else b""
            hd = {k: v for k, v in self.headers.items()}
            try:
                st, hh, out = helper.handle(method, self.path, hd, body)
            except Exception:
                LOG.exception("handler crash")
                st, hh, out = 500, {}, b'{"ok":false,"error":"internal"}'
            self.send_response(st)
            for k, v in hh.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            if out:
                self.wfile.write(out)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def do_OPTIONS(self):
            self._go("OPTIONS")

    return H


class HelperServer(ThreadingHTTPServer):
    """Never shares the port with another program.

    http.server.HTTPServer sets SO_REUSEADDR. On Windows that lets a SECOND
    process bind the same port, so two helpers could both 'listen' on 8765 and
    fight over requests. We switch it off and ask for SO_EXCLUSIVEADDRUSE, so a
    second helper gets 'port busy' and exits instead.
    """
    daemon_threads = True
    allow_reuse_address = not IS_WINDOWS

    def server_bind(self):
        if IS_WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(helper, host=HOST, port=PORT):
    return HelperServer((host, port), make_handler(helper))


def probe_existing(host=HOST, port=PORT, timeout=2.0):
    """Ask whoever holds the port for /status. Returns the JSON dict, or None."""
    import urllib.request
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request("http://%s:%d/status" % (host, port),
                                     headers={"Host": "%s:%d" % (host, port)})
        with opener.open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace") or "{}")
            return d if isinstance(d, dict) else None
    except Exception:
        return None


def main():
    backend = WindowsBackend() if IS_WINDOWS else NoBackend()
    helper = Helper(backend, load_or_create_token())
    try:
        srv = make_server(helper)
    except OSError as e:
        LOG.info("Port %d busy (%s) - helper already running? Exiting.", PORT, e)
        return 0
    LOG.info("UltraPrintHelper %s listening on http://%s:%d", VERSION, HOST, PORT)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
