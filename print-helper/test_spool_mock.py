"""SpoolBackend against a fake winspool.drv (runs on Linux and Windows).

Checks the real ctypes code paths: PRINTER_INFO_2W parsing from an
EnumPrintersW buffer, the RAW call order OpenPrinterW -> StartDocPrinterW("RAW")
-> StartPagePrinter -> WritePrinter -> EndPagePrinter -> EndDocPrinter ->
ClosePrinter, the XPS_PASS retry, the offline refusal and job-status warnings.

Run: python -m unittest test_spool_mock -v
"""
import ctypes
import unittest
from ctypes import wintypes

import spool_backend as sb


class Fn:
    def __init__(self, impl):
        self.impl = impl
        self.restype = None
        self.argtypes = None

    def __call__(self, *a):
        return self.impl(*a)


def obj(x):
    """The object behind ctypes.byref(...)."""
    return getattr(x, "_obj", x)


class FakeWinspool:
    def __init__(self, printers, default=""):
        # printers: list of dicts name, port, driver, attrs, status
        self.printers = printers
        self.default = default
        self.calls = []
        self.data = bytearray()
        self.datatypes = []
        self.reject_raw = False
        self.fail_open = False
        self.job_status = [None]          # sequence returned by GetJobW
        self.last_error = 0
        self.write_chunk = None           # max bytes per WritePrinter call
        self._keep = []
        for name in ("OpenPrinterW", "ClosePrinter", "EnumPrintersW", "StartDocPrinterW",
                     "EndDocPrinter", "StartPagePrinter", "EndPagePrinter", "WritePrinter",
                     "GetDefaultPrinterW", "GetJobW"):
            setattr(self, name, Fn(getattr(self, "_" + name)))

    def _EnumPrintersW(self, flags, name, level, buf, cb, pneed, pcount):
        self.calls.append("EnumPrintersW")
        assert level == 2
        sz = ctypes.sizeof(sb.PRINTER_INFO_2W) * len(self.printers)
        obj(pneed).value = sz
        if buf is None or cb < sz:
            self.last_error = 122
            return False
        arr = (sb.PRINTER_INFO_2W * len(self.printers))()
        for i, p in enumerate(self.printers):
            s = [ctypes.create_unicode_buffer(p.get(k, "")) for k in ("name", "port", "driver")]
            self._keep.extend(s)
            arr[i].pPrinterName = ctypes.cast(s[0], wintypes.LPWSTR)
            arr[i].pPortName = ctypes.cast(s[1], wintypes.LPWSTR)
            arr[i].pDriverName = ctypes.cast(s[2], wintypes.LPWSTR)
            arr[i].Attributes = p.get("attrs", 0)
            arr[i].Status = p.get("status", 0)
            arr[i].cJobs = p.get("jobs", 0)
        ctypes.memmove(buf, arr, sz)
        obj(pcount).value = len(self.printers)
        return True

    def _GetDefaultPrinterW(self, buf, psize):
        need = len(self.default) + 1
        if buf is None:
            obj(psize).value = need if self.default else 0
            return False
        buf.value = self.default
        return True

    def _OpenPrinterW(self, name, ph, defaults):
        self.calls.append("OpenPrinterW:" + name)
        if self.fail_open:
            self.last_error = 1801
            return False
        obj(ph).value = 0x1234
        return True

    def _ClosePrinter(self, h):
        self.calls.append("ClosePrinter")
        return True

    def _StartDocPrinterW(self, h, level, pdoc):
        doc = obj(pdoc)
        self.datatypes.append(doc.pDatatype)
        self.calls.append("StartDocPrinterW:" + doc.pDatatype)
        if self.reject_raw and doc.pDatatype == "RAW":
            self.last_error = sb.ERROR_INVALID_DATATYPE
            return 0
        return 77

    def _StartPagePrinter(self, h):
        self.calls.append("StartPagePrinter")
        return True

    def _EndPagePrinter(self, h):
        self.calls.append("EndPagePrinter")
        return True

    def _EndDocPrinter(self, h):
        self.calls.append("EndDocPrinter")
        return True

    def _WritePrinter(self, h, buf, n, pwritten):
        self.calls.append("WritePrinter")
        k = n if self.write_chunk is None else min(n, self.write_chunk)
        self.data += buf.raw[:k]
        obj(pwritten).value = k
        return True

    def _GetJobW(self, h, job, level, buf, cb, pneed):
        if buf is None:     # first call of a pair: take the next status
            self._cur = self.job_status.pop(0) if len(self.job_status) > 1 else self.job_status[0]
        st = self._cur
        if st is None:
            obj(pneed).value = 0
            return False
        obj(pneed).value = ctypes.sizeof(sb.JOB_INFO_1W)
        if buf is None:
            return False
        ji = sb.JOB_INFO_1W()
        ji.JobId = job
        ji.Status = st
        ctypes.memmove(buf, ctypes.byref(ji), ctypes.sizeof(ji))
        return True


class FakeGdi:
    def __getattr__(self, name):
        f = Fn(lambda *a: 1)
        setattr(self, name, f)
        return f


class SpoolMockTests(unittest.TestCase):
    PRINTERS = [
        {"name": "Microsoft Print to PDF", "port": "PORTPROMPT:", "driver": "Microsoft Print To PDF"},
        {"name": "EPSON PLQ-20 ESC/P2", "port": "USB001", "driver": "EPSON PLQ-20 ESC/P2", "jobs": 1},
        {"name": "Olivetti PR2 Passbook", "port": "LPT1:", "driver": "Generic / Text Only",
         "attrs": sb.PRINTER_ATTRIBUTE_WORK_OFFLINE},
        {"name": "HP LaserJet", "port": "USB002", "driver": "HP Universal"},
    ]

    def setUp(self):
        self.fake = FakeWinspool([dict(p) for p in self.PRINTERS], default="HP LaserJet")
        self.saved = {k: getattr(ctypes, k, None) for k in ("WinDLL", "get_last_error")}
        fake = self.fake

        def windll(name, use_last_error=False):
            return fake if name == "winspool.drv" else FakeGdi()

        ctypes.WinDLL = windll
        ctypes.get_last_error = lambda: fake.last_error
        self.old_watch = sb.JOB_WATCH_SECONDS
        sb.JOB_WATCH_SECONDS = 0.3
        self.be = sb.SpoolBackend()

    def tearDown(self):
        sb.JOB_WATCH_SECONDS = self.old_watch
        for k, v in self.saved.items():
            if v is None:
                delattr(ctypes, k)
            else:
                setattr(ctypes, k, v)

    def test_enum_level2_parsing_and_order(self):
        ps = self.be.list_printers()
        names = [p["name"] for p in ps]
        self.assertEqual(names[0], "EPSON PLQ-20 ESC/P2")       # passbook first
        self.assertEqual(names[1], "Olivetti PR2 Passbook")
        self.assertEqual(names[2], "HP LaserJet")               # Windows default
        self.assertEqual(names[-1], "Microsoft Print to PDF")   # virtual last
        e = ps[0]
        self.assertEqual(e["id"], "spool:EPSON PLQ-20 ESC/P2")
        self.assertEqual(e["port"], "USB001")
        self.assertEqual(e["kind"], "spooler")
        self.assertTrue(e["passbook"])
        self.assertEqual(e["jobs"], 1)
        self.assertTrue(ps[1]["use_offline"])
        self.assertTrue(ps[2]["default"])
        self.assertTrue(ps[-1]["virtual"])

    def test_raw_call_order(self):
        self.be.list_printers()
        data = b"\x1bn\x1bl\x1bS5\x1b#0\x1b<\x1bL004HELLO\r\n\x1bO"
        r = self.be.write_raw("spool:EPSON PLQ-20 ESC/P2", data)
        self.assertEqual(r["bytes"], len(data))
        self.assertEqual(r["via"], "spooler-raw")
        self.assertEqual(bytes(self.fake.data), data)
        order = [c for c in self.fake.calls if c != "EnumPrintersW"]
        self.assertEqual(order, ["OpenPrinterW:EPSON PLQ-20 ESC/P2", "StartDocPrinterW:RAW",
                                 "StartPagePrinter", "WritePrinter", "EndPagePrinter",
                                 "EndDocPrinter", "ClosePrinter"])

    def test_partial_writes_loop(self):
        self.fake.write_chunk = 7
        data = bytes(range(256)) * 3
        self.be.write_raw("spool:HP LaserJet", data)
        self.assertEqual(bytes(self.fake.data), data)

    def test_xps_pass_retry(self):
        self.fake.reject_raw = True
        self.be.write_raw("spool:HP LaserJet", b"AB")
        self.assertEqual(self.fake.datatypes, ["RAW", "XPS_PASS"])
        self.assertEqual(bytes(self.fake.data), b"AB")

    def test_offline_queue_refused_before_data(self):
        self.be.list_printers()
        with self.assertRaises(sb.SpoolError) as cm:
            self.be.write_raw("spool:Olivetti PR2 Passbook", b"A")
        self.assertTrue(cm.exception.before_data)
        self.assertIn("Use Printer Offline", str(cm.exception))
        self.assertEqual(self.fake.data, bytearray())

    def test_open_failure_is_before_data(self):
        self.fake.fail_open = True
        with self.assertRaises(sb.SpoolError) as cm:
            self.be.write_raw("spool:HP LaserJet", b"A")
        self.assertTrue(cm.exception.before_data)
        self.assertEqual(cm.exception.code, 1801)

    def test_job_warning_paper_out(self):
        self.fake.job_status = [sb.JOB_STATUS_PAPEROUT | sb.JOB_STATUS_ERROR]
        r = self.be.write_raw("spool:HP LaserJet", b"A")
        self.assertIn("paper", r["warning"])

    def test_job_done_no_warning(self):
        self.fake.job_status = [0, sb.JOB_STATUS_PRINTED]
        r = self.be.write_raw("spool:HP LaserJet", b"A")
        self.assertEqual(r["warning"], "")

    def test_job_warning_text(self):
        self.assertIn("offline", sb.job_warning(sb.JOB_STATUS_OFFLINE))
        self.assertEqual(sb.job_warning(0), "")

    def test_passbook_names(self):
        for n in ("EPSON PLQ-30", "Olivetti PR2", "PR2E", "TVS MSP 250 Passbook", "OLIVITTI PR2"):
            self.assertTrue(sb.is_passbook_name(n), n)
        for n in ("HP LaserJet 1020", "Canon LBP2900", "EPSON L3250 Series"):
            self.assertFalse(sb.is_passbook_name(n), n)


if __name__ == "__main__":
    unittest.main()
