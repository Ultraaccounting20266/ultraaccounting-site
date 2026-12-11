"""Write icon.ico (exe + tray look the same). Used by the build: python make_icon.py"""
import sys

import tray

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "icon.ico"
    tray.save_ico(out)
    print("wrote", out)
