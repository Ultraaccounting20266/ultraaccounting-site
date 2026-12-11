"""Tests for the 1.4 features that run on any OS (Windows APIs faked).

Run: python -m unittest test_v14 -v
"""
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

os.environ["APPDATA"] = tempfile.mkdtemp()
import ultra_print_helper as uph  # noqa: E402
import run_helper  # noqa: E402
import autostart  # noqa: E402
from spool_backend import SpoolError  # noqa: E402

SITE = uph.SITE_ORIGIN
OTHER = "https://other-shop.example"
TOKEN = "k" * 48


def cfg():
    return uph.Config(os.path.join(tempfile.mkdtemp(), "config.json"))


def H(origin=SITE, token=None, host="127.0.0.1:8765", **extra):
    h = {"Host": host}
    if origin:
        h["Origin"] = origin
    if token:
        h["X-Helper-Token"] = token
    h.update(extra)
    return h


def J(r):
    return json.loads(r[2].decode())


# ---------------------------------------------------------------- fakes
class FakeSpool:
    def __init__(self, printers=None):
        self.printers = printers if printers is not None else [
            {"id": "spool:EPSON PLQ-20 ESC/P2", "name": "EPSON PLQ-20 ESC/P2", "port": "USB001",
             "kind": "spooler", "passbook": True, "description": "EPSON PLQ-20 ESC/P2",
             "model": "EPSON PLQ-20 ESC/P2"},
            {"id": "spool:Microsoft Print to PDF", "name": "Microsoft Print to PDF",
             "port": "PORTPROMPT:", "kind": "spooler", "virtual": True,
             "description": "", "model": ""},
        ]
        self.raw, self.text = [], []
        self.fail = None

    def list_printers(self):
        return [dict(p) for p in self.printers]

    def write_raw(self, path, data):
        if self.fail:
            raise self.fail
        self.raw.append((path, data))
        return {"bytes": len(data), "via": "spooler-raw", "warning": ""}

    def write_text(self, path, data):
        self.text.append((path, data))
        return len(data)


class FakeUsb:
    def __init__(self, devs=None):
        self.devs = devs if devs is not None else []
        self.writes = []

    def list_printers(self):
        return [dict(d) for d in self.devs]

    def write_raw(self, path, data):
        self.writes.append((path, data))
        return len(data)


class FakeBoxBackend:
    """Wraps a composite backend and counts Yes/No boxes."""

    def __init__(self, inner, answer=True):
        self.inner = inner
        self.answer = answer
        self.asked = []

    def list_printers(self):
        return self.inner.list_printers()

    def write_job(self, p, d, prof):
        return self.inner.write_job(p, d, prof)

    def ask_pairing(self, origin):
        self.asked.append(origin)
        return self.answer


def make(answer=True, spool=None, usb=None):
    comp = run_helper.CompositeBackend(spool=spool or FakeSpool(), usb=usb or FakeUsb())
    be = FakeBoxBackend(comp, answer)
    return uph.Helper(be, TOKEN, cfg()), be, comp


# ---------------------------------------------------------------- origins / pairing
class OriginTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(uph.normalize_origin("https://A.example:443"), "https://a.example")
        self.assertEqual(uph.normalize_origin("http://localhost:5500"), "http://localhost:5500")
        for bad in ("", "null", "file://x", "https://x.com/path", "javascript:alert(1)",
                    "https://user@x.com"):
            self.assertEqual(uph.normalize_origin(bad), "", bad)

    def test_pairable(self):
        self.assertTrue(uph.origin_pairable(OTHER))
        self.assertTrue(uph.origin_pairable("http://127.0.0.1:9000"))
        self.assertFalse(uph.origin_pairable("http://evil.example"))   # plain http website
        self.assertFalse(uph.origin_pairable("null"))

    def test_site_trusted_without_box(self):
        hp, be, _ = make(answer=False)
        r = hp.handle("GET", "/pair", H())
        self.assertEqual(r[0], 200)
        self.assertEqual(J(r)["token"], TOKEN)
        self.assertEqual(be.asked, [])

    def test_unknown_origin_box_once_then_remembered(self):
        hp, be, _ = make(answer=True)
        # before pairing an unknown origin can only reach /pair (+ its preflight)
        self.assertEqual(hp.handle("GET", "/status", H(origin=OTHER))[0], 403)
        pre = hp.handle("OPTIONS", "/pair", H(origin=OTHER))
        self.assertEqual(pre[0], 204)
        self.assertEqual(pre[1]["Access-Control-Allow-Origin"], OTHER)
        self.assertEqual(pre[1]["Access-Control-Allow-Private-Network"], "true")
        self.assertEqual(hp.handle("OPTIONS", "/print", H(origin=OTHER))[0], 403)
        r = hp.handle("GET", "/pair", H(origin=OTHER))
        self.assertEqual(r[0], 200)
        self.assertEqual(be.asked, [OTHER])
        # second time: no box
        r = hp.handle("GET", "/pair", H(origin=OTHER))
        self.assertEqual(r[0], 200)
        self.assertEqual(be.asked, [OTHER])
        # and it survives a restart (config.json)
        c2 = uph.Config(hp.config.path)
        self.assertTrue(c2.trusted(OTHER))
        # now it can print with the token
        self.assertEqual(hp.handle("GET", "/printers", H(origin=OTHER, token=TOKEN))[0], 200)

    def test_refused_not_remembered_and_cooldown(self):
        hp, be, _ = make(answer=False)
        self.assertEqual(hp.handle("GET", "/pair", H(origin=OTHER))[0], 403)
        self.assertEqual(hp.handle("GET", "/pair", H(origin=OTHER))[0], 429)   # no box spam
        self.assertEqual(len(be.asked), 1)
        self.assertFalse(hp.config.trusted(OTHER))

    def test_forget_all(self):
        hp, be, _ = make(answer=True)
        hp.handle("GET", "/pair", H(origin=OTHER))
        hp.config.forget_all()
        self.assertFalse(uph.Config(hp.config.path).trusted(OTHER))
        self.assertTrue(hp.config.trusted(SITE))    # built-in site stays trusted

    def test_plain_http_site_never_pairs(self):
        hp, be, _ = make(answer=True)
        r = hp.handle("GET", "/pair", H(origin="http://evil.example"))
        self.assertEqual(r[0], 403)
        self.assertNotIn("Access-Control-Allow-Origin", r[1])
        self.assertEqual(be.asked, [])

    def test_token_from_other_origin_not_usable_by_stranger(self):
        hp, be, _ = make()
        r = hp.handle("POST", "/print", H(origin="https://stranger.example", token=TOKEN),
                      json.dumps({"printer": "EPSON PLQ-20 ESC/P2", "data": "x"}).encode())
        self.assertEqual(r[0], 403)

    def test_bad_config_file_ignored(self):
        p = os.path.join(tempfile.mkdtemp(), "config.json")
        with open(p, "w") as f:
            f.write("{not json")
        c = uph.Config(p)
        self.assertEqual(c.default_profile, "pr2")
        with open(p, "w") as f:
            json.dump({"paired_origins": ["https://ok.example", "javascript:x", 5],
                       "default_profile": "weird"}, f)
        c = uph.Config(p)
        self.assertEqual(c.data["paired_origins"], ["https://ok.example"])
        self.assertEqual(c.default_profile, "pr2")

    def test_autopair_env_off(self):
        os.environ["UPH_AUTOPAIR"] = "0"
        try:
            c = cfg()
        finally:
            del os.environ["UPH_AUTOPAIR"]
        self.assertFalse(c.trusted(SITE))


# ---------------------------------------------------------------- printing / profiles
class PrintTests(unittest.TestCase):
    def post(self, hp, obj, origin=SITE):
        return hp.handle("POST", "/print", H(origin=origin, token=TOKEN), json.dumps(obj).encode())

    def test_status_reports_default_profile(self):
        hp, _, _ = make()
        r = hp.handle("GET", "/status", H(token=TOKEN))
        self.assertEqual(J(r)["version"], "1.4.0")
        self.assertEqual(J(r)["default_profile"], "pr2")
        self.assertTrue(J(r)["paired"])

    def test_print_by_id_raw(self):
        hp, _, comp = make()
        r = self.post(hp, {"printer": "spool:EPSON PLQ-20 ESC/P2", "data": "\x1bnHI\x1bO",
                           "profile": "pr2"})
        self.assertEqual(r[0], 200, r[2])
        self.assertEqual(J(r)["via"], "spooler-raw")
        self.assertEqual(J(r)["profile"], "pr2")
        self.assertEqual(comp.spool.raw[-1][1], b"\x1bnHI\x1bO")

    def test_print_by_plain_name_case_insensitive(self):
        hp, _, comp = make()
        r = self.post(hp, {"printer": "epson plq-20 esc/p2", "data": "A"})
        self.assertEqual(r[0], 200, r[2])
        self.assertEqual(comp.spool.raw[-1][0], "spool:EPSON PLQ-20 ESC/P2")

    def test_default_profile_pr2_when_missing(self):
        hp, _, _ = make()
        r = self.post(hp, {"printer": "spool:EPSON PLQ-20 ESC/P2", "data": "A"})
        self.assertEqual(J(r)["profile"], "pr2")

    def test_driver_profile_uses_gdi(self):
        hp, _, comp = make()
        r = self.post(hp, {"printer": "spool:EPSON PLQ-20 ESC/P2", "data": "A", "profile": "driver"})
        self.assertEqual(r[0], 200)
        self.assertEqual(J(r)["via"], "spooler-gdi")
        self.assertEqual(len(comp.spool.text), 1)
        self.assertEqual(comp.spool.raw, [])

    def test_new_printer_found_without_refresh(self):
        sp = FakeSpool()
        hp, _, comp = make(spool=sp)
        hp.handle("GET", "/printers", H(token=TOKEN))
        sp.printers.append({"id": "spool:EPSON PLQ-30", "name": "EPSON PLQ-30", "port": "USB002",
                            "kind": "spooler"})
        r = self.post(hp, {"printer": "spool:EPSON PLQ-30", "data": "A"})
        self.assertEqual(r[0], 200, r[2])

    def test_unknown_printer_404(self):
        hp, _, _ = make()
        self.assertEqual(self.post(hp, {"printer": "spool:Nope", "data": "A"})[0], 404)

    def test_usb_fallback_only_when_spooler_never_started(self):
        usb = FakeUsb([{"id": r"\\?\usb#vid_04b8&pid_0005#1", "name": "EPSON PLQ-20",
                        "port": "USB001", "model": "EPSON PLQ-20"}])
        sp = FakeSpool()
        hp, _, comp = make(spool=sp, usb=usb)
        hp.handle("GET", "/printers", H(token=TOKEN))
        sp.fail = SpoolError("Cannot open printer", 5, before_data=True)
        r = self.post(hp, {"printer": "spool:EPSON PLQ-20 ESC/P2", "data": "A"})
        self.assertEqual(r[0], 200, r[2])
        self.assertEqual(J(r)["via"], "usbprint-fallback")
        self.assertIn("warning", J(r))
        self.assertEqual(len(usb.writes), 1)
        # after data reached the spooler: no fallback (would print twice)
        sp.fail = SpoolError("WritePrinter failed", 31, before_data=False)
        r = self.post(hp, {"printer": "spool:EPSON PLQ-20 ESC/P2", "data": "A"})
        self.assertEqual(r[0], 502)
        self.assertEqual(len(usb.writes), 1)

    def test_listing_hides_usb_dup_and_keeps_queue_less_usb(self):
        usb = FakeUsb([
            {"id": "dev1", "name": "EPSON PLQ-20", "port": "USB001", "model": "EPSON PLQ-20"},
            {"id": "dev2", "name": "OLIVETTI PR2", "port": "USB003", "model": "PR2"},
        ])
        hp, _, _ = make(usb=usb)
        r = hp.handle("GET", "/printers", H(token=TOKEN))
        ps = J(r)["printers"]
        ids = [p["id"] for p in ps]
        self.assertNotIn("dev1", ids)                    # has a Windows queue on USB001
        self.assertIn("dev2", ids)                       # no queue -> direct USB fallback
        d2 = [p for p in ps if p["id"] == "dev2"][0]
        self.assertEqual(d2["kind"], "usb")
        self.assertTrue(d2["passbook"])
        self.assertTrue(d2["name"].endswith("(direct USB)"))
        self.assertEqual(ids[0], "spool:EPSON PLQ-20 ESC/P2")
        self.assertEqual(J(r)["default_profile"], "pr2")

    def test_usb_device_path_prints_direct(self):
        usb = FakeUsb([{"id": "dev2", "name": "OLIVETTI PR2", "port": "USB003", "model": "PR2"}])
        hp, _, _ = make(usb=usb)
        r = self.post(hp, {"printer": "dev2", "data": "A"})
        self.assertEqual(r[0], 200, r[2])
        self.assertEqual(J(r)["via"], "usbprint")

    def test_copies(self):
        hp, _, comp = make()
        r = self.post(hp, {"printer": "spool:EPSON PLQ-20 ESC/P2", "data": "AB", "copies": 3})
        self.assertEqual(J(r)["bytes"], 6)
        self.assertEqual(len(comp.spool.raw), 3)


# ---------------------------------------------------------------- HTTP / CORS / PNA
class HttpPnaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hp, cls.be, cls.comp = make(answer=True)
        cls.srv = uph.make_server(cls.hp, port=0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=body,
                                   method=method, headers=headers or {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(r, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_chrome_pna_preflight(self):
        st, hd, body = self.req("OPTIONS", "/print", headers={
            "Origin": SITE,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-helper-token",
            "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(st, 204)
        self.assertEqual(body, b"")
        self.assertEqual(hd["Access-Control-Allow-Origin"], SITE)
        self.assertEqual(hd["Access-Control-Allow-Private-Network"], "true")
        self.assertIn("POST", hd["Access-Control-Allow-Methods"])
        self.assertIn("X-Helper-Token", hd["Access-Control-Allow-Headers"])

    def test_page_flow_like_passbook_index_html(self):
        # same calls dpCheck / dpPair / dpRefresh / dpPrint make
        st, _, b = self.req("GET", "/status", headers={"Origin": SITE})
        self.assertEqual(st, 200)
        self.assertFalse(json.loads(b)["paired"])
        st, _, b = self.req("GET", "/pair", headers={"Origin": SITE})
        tok = json.loads(b)["token"]
        st, _, b = self.req("GET", "/printers", headers={"Origin": SITE, "X-Helper-Token": tok})
        pid = json.loads(b)["printers"][0]["id"]
        body = json.dumps({"printer": pid, "data": "\x1bn\x1bl\x1bS5HELLO\r\n\x1bO",
                           "profile": "pr2", "copies": 1}).encode()
        st, hd, b = self.req("POST", "/print", body, {"Origin": SITE, "X-Helper-Token": tok,
                                                      "Content-Type": "application/json"})
        self.assertEqual(st, 200, b)
        self.assertEqual(hd["Access-Control-Allow-Origin"], SITE)
        self.assertEqual(self.comp.spool.raw[-1][1], b"\x1bn\x1bl\x1bS5HELLO\r\n\x1bO")

    def test_too_big_body(self):
        # send only the headers: the helper must answer 413 without reading the body
        c = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            c.sendall(("POST /print HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: %s\r\n"
                       "Content-Length: %d\r\n\r\n" % (SITE, uph.MAX_BODY + 1)).encode())
            first = c.recv(100).split(b"\r\n")[0]
        finally:
            c.close()
        self.assertIn(b" 413", first)

    def test_dns_rebinding_host_blocked(self):
        st, _, _ = self.req("GET", "/status", headers={"Origin": SITE, "Host": "evil.example:8765"})
        self.assertEqual(st, 403)


# ---------------------------------------------------------------- single instance
class SingleInstanceTests(unittest.TestCase):
    def test_second_bind_fails_and_probe_identifies_helper(self):
        hp, _, _ = make()
        srv = uph.make_server(hp, port=0)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(OSError):
                uph.make_server(hp, port=port)
            st = uph.probe_existing(port=port)
            self.assertEqual(st["app"], "UltraPrintHelper")
            # run_helper.main exits 0 quietly (--autostart = no message box)
            self.assertEqual(run_helper.main(["--autostart", "--no-tray", "--port", str(port)]), 0)
            # first helper still serves
            self.assertEqual(uph.probe_existing(port=port)["app"], "UltraPrintHelper")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_port_held_by_other_program(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            self.assertIsNone(uph.probe_existing(port=port, timeout=0.5))
            self.assertEqual(run_helper.main(["--autostart", "--no-tray", "--port", str(port)]), 0)
        finally:
            s.close()

    def test_windows_server_is_exclusive(self):
        # the class must not set SO_REUSEADDR on Windows
        self.assertEqual(uph.HelperServer.allow_reuse_address, not uph.IS_WINDOWS)


# ---------------------------------------------------------------- autostart (fake winreg)
class FakeKey:
    def __init__(self, store, path):
        self.store, self.path = store, path

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ, KEY_SET_VALUE, REG_SZ = 1, 2, 1

    def __init__(self):
        self.store = {}

    def OpenKey(self, root, path, res=0, access=0):
        if (root, path) not in self.store:
            raise FileNotFoundError(path)
        return FakeKey(self.store[(root, path)], path)

    def CreateKeyEx(self, root, path, res=0, access=0):
        self.store.setdefault((root, path), {})
        return FakeKey(self.store[(root, path)], path)

    def QueryValueEx(self, k, name):
        if name not in k.store:
            raise FileNotFoundError(name)
        return k.store[name], self.REG_SZ

    def SetValueEx(self, k, name, res, typ, val):
        k.store[name] = val

    def DeleteValue(self, k, name):
        if name not in k.store:
            raise FileNotFoundError(name)
        del k.store[name]


class AutostartTests(unittest.TestCase):
    def test_enable_disable_toggle(self):
        reg = FakeWinreg()
        self.assertFalse(autostart.is_enabled(reg))
        autostart.enable(r"C:\Users\a\AppData\Local\Programs\UltraPrintHelper\UltraPrintHelper.exe", reg)
        self.assertEqual(autostart.get(reg),
                         '"C:\\Users\\a\\AppData\\Local\\Programs\\UltraPrintHelper\\UltraPrintHelper.exe"'
                         ' --autostart')
        self.assertFalse(autostart.toggle(reg))
        self.assertFalse(autostart.is_enabled(reg))
        self.assertTrue(autostart.disable(reg))     # already off is fine
        self.assertTrue(autostart.toggle(reg, exe="x.exe"))
        self.assertTrue(autostart.is_enabled(reg))

    def test_args(self):
        a = run_helper.parse_args(["--autostart"])
        self.assertTrue(a.autostart)
        self.assertEqual(a.port, 8765)
        a = run_helper.parse_args(["-psn_0_123"])     # unknown args ignored
        self.assertFalse(a.autostart)


# ---------------------------------------------------------------- tray menu (dummy backend)
class TrayTests(unittest.TestCase):
    def test_menu_and_exit(self):
        os.environ.setdefault("PYSTRAY_BACKEND", "dummy")
        try:
            import pystray
        except Exception:
            self.skipTest("pystray not installed")
        import tray
        calls = []

        class A:
            def title(self): return "T"
            def show_printers(self): calls.append("show")
            def open_page(self): calls.append("page")
            def open_logs(self): calls.append("logs")
            def forget_sites(self): calls.append("forget")
            def autostart_enabled(self): return True
            def toggle_autostart(self): calls.append("toggle")
            def stop(self): calls.append("stop")

        orig = pystray.Icon.run

        def fake_run(icon, setup=None):
            items = {i.text: i for i in icon.menu.items}
            self.assertTrue(items["Start with Windows"].checked)
            items["Start with Windows"](icon)
            items["Exit Print Helper"](icon)

        pystray.Icon.run = fake_run
        try:
            self.assertTrue(tray.run_tray(A()))
        finally:
            pystray.Icon.run = orig
        self.assertEqual(calls, ["toggle", "stop"])
        self.assertEqual(tray.icon_image(32).size, (32, 32))


if __name__ == "__main__":
    unittest.main()
