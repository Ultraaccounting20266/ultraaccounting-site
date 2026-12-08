"""Checks the driver-mode (GDI) layout reader on any OS."""
import unittest
from spool_backend import _layout

E = "\x1b"


class LayoutTest(unittest.TestCase):
    def test_positions_and_no_stray_chars(self):
        data = (E + "@" + E + "x1" + E + "P" + E + "E" + E + "3" + chr(31) + E + "J" + chr(142)
                + "   BRANCH NAME: X\r\n   IFSC CODE: Y\r\n\x0c").encode("latin-1")
        r = _layout(data)
        self.assertEqual([t for _, _, t, _, _ in r], ["BRANCH NAME: X", "IFSC CODE: Y"])
        self.assertAlmostEqual(r[0][0], 0.3, places=3)
        self.assertAlmostEqual(r[0][1], 142 / 180.0, places=3)
        self.assertAlmostEqual(r[1][1] - r[0][1], 31 / 180.0, places=3)
        self.assertTrue(r[0][4])


if __name__ == "__main__":
    unittest.main()
