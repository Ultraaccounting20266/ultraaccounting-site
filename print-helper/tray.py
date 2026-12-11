"""System tray icon for UltraAccounting Print Helper (pystray + Pillow).

If pystray / Pillow are missing or the tray cannot be created (no desktop, e.g.
a CI runner), run_tray() returns False and the caller keeps the helper running
without an icon. Printing never depends on the tray.
"""


def icon_image(size=64):
    """A small printer glyph drawn in code (no image file needed)."""
    from PIL import Image, ImageDraw
    s = size
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    blue, white, dark = (21, 101, 192, 255), (255, 255, 255, 255), (13, 60, 120, 255)
    u = s / 64.0
    r = lambda *a: [int(round(x * u)) for x in a]
    d.rectangle(r(18, 6, 46, 24), fill=white, outline=dark, width=max(1, int(2 * u)))     # paper in
    d.rounded_rectangle(r(4, 20, 60, 46), radius=int(6 * u), fill=blue, outline=dark,
                        width=max(1, int(2 * u)))                                          # body
    d.rectangle(r(16, 38, 48, 60), fill=white, outline=dark, width=max(1, int(2 * u)))    # paper out
    for y in (44, 49, 54):
        d.line(r(21, y, 43, y), fill=dark, width=max(1, int(2 * u)))
    d.ellipse(r(50, 25, 55, 30), fill=(76, 217, 100, 255))                                  # ready light
    return im


def save_ico(path):
    im = icon_image(256)
    im.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                                       (128, 128), (256, 256)])


def run_tray(app, log=None):
    """Blocks until Exit is chosen. `app` provides:
    title(), printers_text(), open_page(), open_logs(), forget_sites(),
    autostart_enabled(), toggle_autostart(), stop()."""
    try:
        import pystray
        from pystray import Menu, MenuItem as Item
        image = icon_image(64)
    except Exception as e:  # pragma: no cover - depends on build
        if log:
            log.warning("Tray not available (%s) - running without tray icon", e)
        return False

    def on_exit(icon, item):
        try:
            app.stop()
        finally:
            icon.stop()

    menu = Menu(
        Item(lambda item: app.title(), lambda icon, item: None, enabled=False),
        Menu.SEPARATOR,
        Item("Show printers", lambda icon, item: app.show_printers(), default=True),
        Item("Open Passbook page", lambda icon, item: app.open_page()),
        Item("Open log folder", lambda icon, item: app.open_logs()),
        Item("Forget remembered websites", lambda icon, item: app.forget_sites()),
        Item("Start with Windows", lambda icon, item: app.toggle_autostart(),
             checked=lambda item: app.autostart_enabled()),
        Menu.SEPARATOR,
        Item("Exit Print Helper", on_exit),
    )
    icon = pystray.Icon("UltraPrintHelper", image, "UltraAccounting Print Helper", menu)
    try:
        icon.run()
        return True
    except Exception as e:  # pragma: no cover
        if log:
            log.warning("Tray failed (%s) - running without tray icon", e)
        return False
