"""Read-only per-user NSIS footprint shared by isolated Windows QA smokes."""

from __future__ import annotations

import sys


def product_installations() -> set[str]:
    if sys.platform != "win32":
        return set()
    import winreg

    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall")
    except FileNotFoundError:
        return set()
    found: set[str] = set()
    with root:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(root, index)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 259:  # ERROR_NO_MORE_ITEMS
                    break
                raise
            index += 1
            try:
                with winreg.OpenKey(root, name) as subkey:
                    display, _ = winreg.QueryValueEx(subkey, "DisplayName")
            except FileNotFoundError:
                continue
            if isinstance(display, str) and "nexo desktop" in display.lower():
                found.add(display)
    return found
