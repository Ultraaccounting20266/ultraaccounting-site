"""Start-with-Windows switch for UltraAccounting Print Helper.

Uses the per-user Run key (no admin needed):
  HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
  value "UltraPrintHelper" = "<exe>" --autostart

The installer writes the same value (task "autostart"), and the tray menu item
"Start with Windows" turns it on or off. --autostart makes the helper start
silently: no message box if another copy is already running.
"""

import os
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "UltraPrintHelper"


def _winreg():
    import winreg  # Windows only
    return winreg


def command(exe=None):
    """Command line stored in the Run key."""
    if exe is None:
        if getattr(sys, "frozen", False):
            exe = sys.executable
        else:  # running from source: pythonw + this folder's run_helper.py
            py = sys.executable
            w = os.path.join(os.path.dirname(py), "pythonw.exe")
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_helper.py")
            return '"%s" "%s" --autostart' % (w if os.path.exists(w) else py, script)
    return '"%s" --autostart' % exe


def get(reg=None):
    reg = reg or _winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_READ) as k:
            v, _ = reg.QueryValueEx(k, VALUE_NAME)
            return v
    except OSError:
        return None


def is_enabled(reg=None):
    return bool(get(reg))


def enable(exe=None, reg=None):
    reg = reg or _winreg()
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as k:
        reg.SetValueEx(k, VALUE_NAME, 0, reg.REG_SZ, command(exe))
    return True


def disable(reg=None):
    reg = reg or _winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as k:
            reg.DeleteValue(k, VALUE_NAME)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def toggle(reg=None, exe=None):
    if is_enabled(reg):
        disable(reg)
        return False
    enable(exe, reg)
    return True
