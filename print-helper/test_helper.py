"""Tests for the HTTP layer of ultra_print_helper (Windows parts mocked).
Run: python -m unittest test_helper -v
"""
import base64
import json
import os
import tempfile
import threading
import unittest
import urllib.request
import urllib.error

os.environ["APPDATA"] = tempfile.mkdtemp()
import ultra_print_helper as uph  # noqa: E402


def fresh_config():
    return uph.Config(os.path.join(tempfile.mkdtemp(), "config.json"))

SITE = uph.SITE_ORIGIN
TOKEN = "t" * 48
DEV = r"\\?\usb#vid_04b8&pid_0005#x#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"


class FakeBackend:
    def __init__(self, allow=True, fail=False):
        self.allow = allow
        self.fail = fail
        self.writes = []

    def list_printers(self):
        return [{"id": DEV, "name": "EPSON PLQ-20", "description": "USB Printing Support",
                 "port": "USB001", "model": "EPSON PLQ-20"}]

    def write_raw(self, path, data):
        if self.fail:
            raise OSError("paper out")
        self.writes.append((path, data))
        return len(data)

    def ask_pairing(self, origin):
        return self.allow


def H(origin=SITE, token=None, host="127.0.0.1:8765"):
    h = {"Host": host}
    if origin:
        h["Origin"] = origin
    if token:
        h["X-Helper-Token"] = token
    return h


class LogicTests(unittest.TestCase):
    def setUp(self):
        self.be = FakeBackend()
        self.hp = uph.Helper(self.be, TOKEN, fresh_config())

    def j(self, r):
        return json.loads(r[2].decode())

    def test_status_and_cors(self):
        r = self.hp.handle("GET", "/status", H())
        self.assertEqual(r[0], 200)
        self.assertEqual(r[1]["Access-Control-Allow-Origin"], SITE)
        self.assertEqual(r[1]["Access-Control-Allow-Private-Network"], "true")
        self.assertEqual(self.j(r)["version"], uph.VERSION)
        self.assertFalse(self.j(r)["paired"])

    def test_preflight(self):
        r = self.hp.handle("OPTIONS", "/print", H())
        self.assertEqual(r[0], 204)
        self.assertIn("X-Helper-Token", r[1]["Access-Control-Allow-Headers"])

    def test_bad_origin_blocked(self):
        for o in ("https://evil.example", "https://ultraaccounting-software.onrender.com.evil.com",
                  "http://ultraaccounting-software.onrender.com"):
            r = self.hp.handle("GET", "/status", H(origin=o))
            self.assertEqual(r[0], 403, o)
            self.assertNotIn("Access-Control-Allow-Origin", r[1])

    def test_localhost_origin_ok(self):
        self.assertEqual(self.hp.handle("GET", "/status", H(origin="http://localhost:5500"))[0], 200)

    def test_bad_host_blocked(self):
        self.assertEqual(self.hp.handle("GET", "/status", H(host="evil.com:8765"))[0], 403)

    def test_pair(self):
        # 1.4: the site is trusted out of the box -> token without a Yes box
        self.be.allow = False
        r = self.hp.handle("GET", "/pair", H())
        self.assertEqual(r[0], 200)
        self.assertEqual(self.j(r)["token"], TOKEN)
        self.assertEqual(self.hp.handle("GET", "/pair", H(origin=None))[0], 403)
        # with trust_site off (UPH_AUTOPAIR=0) the box decides, as in 1.0
        self.hp.config.data["trust_site"] = False
        self.assertEqual(self.hp.handle("GET", "/pair", H())[0], 403)
        self.hp.refused.clear()
        self.be.allow = True
        r = self.hp.handle("GET", "/pair", H())
        self.assertEqual(r[0], 200)
        self.assertIn(SITE, self.hp.config.data["paired_origins"])

    def test_printers_need_token(self):
        self.assertEqual(self.hp.handle("GET", "/printers", H())[0], 401)
        self.assertEqual(self.hp.handle("GET", "/printers", H(token="wrong"))[0], 401)
        r = self.hp.handle("GET", "/printers", H(token=TOKEN))
        self.assertEqual(r[0], 200)
        self.assertEqual(self.j(r)["printers"][0]["port"], "USB001")

    def test_print_text(self):
        body = json.dumps({"printer": DEV, "data": "\x1b@HELLO\r\n\x0c", "copies": 2,
                           "profile": "epson"}).encode()
        r = self.hp.handle("POST", "/print", H(token=TOKEN), body)
        self.assertEqual(r[0], 200, r[2])
        self.assertEqual(len(self.be.writes), 2)
        self.assertEqual(self.be.writes[0][1], b"\x1b@HELLO\r\n\x0c")

    def test_print_b64_and_limits(self):
        body = json.dumps({"printer": DEV, "data_b64": base64.b64encode(b"\x1b@A").decode(),
                           "copies": 99}).encode()
        r = self.hp.handle("POST", "/print", H(token=TOKEN), body)
        self.assertEqual(r[0], 200)
        self.assertEqual(self.j(r)["copies"], uph.MAX_COPIES)

    def test_print_errors(self):
        t = H(token=TOKEN)
        self.assertEqual(self.hp.handle("POST", "/print", t, b"{bad")[0], 400)
        self.assertEqual(self.hp.handle("POST", "/print", t,
                         json.dumps({"printer": DEV, "data": "\u0995"}).encode())[0], 400)
        self.assertEqual(self.hp.handle("POST", "/print", t,
                         json.dumps({"printer": "nope", "data": "x"}).encode())[0], 404)
        self.be.fail = True
        r = self.hp.handle("POST", "/print", t, json.dumps({"printer": DEV, "data": "x"}).encode())
        self.assertEqual(r[0], 502)
        self.assertIn("paper out", self.j(r)["error"])

    def test_parse_1284(self):
        s = "MFG:EPSON;CMD:ESCPL2,BDC;MDL:PLQ-20;CLS:PRINTER;"
        self.assertEqual(uph.WindowsBackend.parse_1284(s), "EPSON PLQ-20")

    def test_token_file(self):
        t1 = uph.load_or_create_token()
        t2 = uph.load_or_create_token()
        self.assertEqual(t1, t2)
        self.assertGreaterEqual(len(t1), 32)


class HttpTests(unittest.TestCase):
    """Real HTTP server on a free port with the fake backend."""

    @classmethod
    def setUpClass(cls):
        cls.be = FakeBackend()
        cls.srv = uph.make_server(uph.Helper(cls.be, TOKEN, fresh_config()), port=0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        h = {"Origin": SITE}
        h.update(headers or {})
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=body,
                                   method=method, headers=h)
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(r, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_flow(self):
        st, hd, _ = self.req("OPTIONS", "/print", headers={
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(st, 204)
        self.assertEqual(hd.get("Access-Control-Allow-Private-Network"), "true")
        st, _, b = self.req("GET", "/status")
        self.assertEqual(st, 200)
        st, _, b = self.req("GET", "/pair")
        tok = json.loads(b)["token"]
        st, _, b = self.req("GET", "/printers", headers={"X-Helper-Token": tok})
        dev = json.loads(b)["printers"][0]["id"]
        st, _, b = self.req("POST", "/print", json.dumps({"printer": dev, "data": "\x1b@HI\x0c"}).encode(),
                            {"X-Helper-Token": tok, "Content-Type": "application/json"})
        self.assertEqual(st, 200, b)
        self.assertEqual(self.be.writes[-1][1], b"\x1b@HI\x0c")
        st, _, _ = self.req("GET", "/printers", headers={"Origin": "https://evil.example",
                                                         "X-Helper-Token": tok})
        self.assertEqual(st, 403)


if __name__ == "__main__":
    unittest.main()
