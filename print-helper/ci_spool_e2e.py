"""CI only: real Windows spooler RAW round trip.

The workflow installs a "Generic / Text Only" printer on a local port that is a
file path, then this script sends a PR2 job through SpoolBackend.write_raw
(OpenPrinterW / StartDocPrinterW "RAW" / StartPagePrinter / WritePrinter) and
checks the spooler wrote exactly the same bytes to the file.

Usage: python ci_spool_e2e.py "<printer name>" "<port file path>"
"""
import os
import sys
import time

from spool_backend import SpoolBackend

JOB = b"\x1bn\x1bl\x1bS5\x1b#0\x1b<\x1bL004\x1b&10   UPH 1.4 RAW TEST\r\n\x1bO"


def main():
    name, out = sys.argv[1], sys.argv[2]
    be = SpoolBackend()
    names = [p["name"] for p in be.list_printers()]
    print("printers:", names)
    assert name in names, "test printer not listed by EnumPrintersW"
    r = be.write_raw("spool:" + name, JOB)
    print("write_raw:", r)
    for _ in range(40):
        if os.path.exists(out) and os.path.getsize(out) >= len(JOB):
            break
        time.sleep(0.5)
    with open(out, "rb") as f:
        got = f.read()
    print("port file bytes:", got)
    assert got == JOB, "spooler changed the RAW bytes"
    print("OK: RAW bytes reached the port unchanged")


if __name__ == "__main__":
    main()
