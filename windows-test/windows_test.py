# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "PySide6", "pyserial", "numpy", "pillow",
#   "winrt-runtime", "winrt-Windows.Foundation", "winrt-Windows.Foundation.Collections",
#   "winrt-Windows.Media", "winrt-Windows.Media.Control", "winrt-Windows.Storage.Streams",
#   "pycaw", "comtypes", "PyAudioWPatch",
# ]
# ///
"""Prueft die Windows-Teile von CYDamp einzeln, ohne CYD. Liest nur: aendert weder Wiedergabe noch Lautstaerke.
Ergebnis: ergebnis.txt neben diesem Skript (Titel werden nicht mitgeschrieben)."""
import os
import platform
import sys
import threading
import time
import traceback
from importlib import metadata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.dont_write_bytecode = True


class Tee:
    def __init__(self, con, f):
        self.con, self.f = con, f

    def write(self, s):
        self.f.write(s)
        self.f.flush()
        try:
            self.con.write(s)
        except UnicodeError:
            self.con.write(s.encode("ascii", "replace").decode())
        return len(s)

    def flush(self):
        self.f.flush()
        self.con.flush()


log = open(os.path.join(HERE, "ergebnis.txt"), "w", encoding="utf-8")
sys.stdout, sys.stderr = Tee(sys.stdout, log), Tee(sys.stderr, log)
results = []


def test(name):
    def deco(fn):
        print("\n=== %s" % name)
        try:
            r = fn()
        except Exception:
            traceback.print_exc()
            r = "FEHLER"
        results.append((name, r))
        print("-> %s" % r)
    return deco


print("Windows", platform.version(), "| Python", sys.version)
for p in ("PySide6", "numpy", "winrt-runtime", "winrt-Windows.Media.Control", "pycaw", "comtypes", "PyAudioWPatch"):
    try:
        print("  %s %s" % (p, metadata.version(p)))
    except metadata.PackageNotFoundError:
        print("  %s fehlt" % p)


@test("Module laden (Bridge und App)")
def _():
    import spotify_bridge  # noqa: F401
    import cydamp_tray  # noqa: F401
    return "OK"


@test("Media-Sessions und Cover")
def _():
    import media_win
    from PIL import Image
    w = media_win.PlayerWatch(lambda: None)
    t = threading.Thread(target=w.follow, args=(lambda: True,), daemon=True)
    t.start()
    time.sleep(5)
    names, data = w.snapshot()
    w.stop()
    t.join(3)
    if not w.list_at:
        return "FEHLER (keine Abfrage geschafft)"
    if not names:
        return "OFFEN (keine Wiedergabe gefunden)"
    covers = 0
    for n in names:
        f = data[n][0]
        print("  %s: %s, Titel %s, Artist %s, Position %.1f s, Laenge %.1f s, Shuffle %r, Loop %r" % (
            n, f[0], "ja" if f[2] else "nein", "ja" if f[1] else "nein", int(f[3]) / 1e6, int(f[4]) / 1e6, f[6], f[7]))
        if f[8]:
            with Image.open(f[8][7:]) as im:
                im.load()
                print("  Cover: %s %dx%d" % (im.format, *im.size))
            covers += 1
        else:
            print("  Cover: keins")
    return "OK (%d Player, %d Cover)" % (len(names), covers)


@test("Lautstaerke lesen")
def _():
    import media_win
    out = []
    t = threading.Thread(target=lambda: out.extend(media_win.volume_get() for _ in range(2)))  # wie in der Bridge
    t.start()
    t.join(10)
    print("  links/rechts:", out)
    return "OK" if len(out) == 2 and None not in out else "FEHLER"


@test("Spektrum (WASAPI-Loopback)")
def _():
    import numpy as np
    import media_win
    src = media_win.LoopbackSource()
    try:
        t0 = time.time()
        a = src.read(src.rate * 3)
        rms = float(np.sqrt(np.mean(a ** 2)))
        print("  %d Hz, %d Kanaele, %.1f s, Pegel %.1f" % (src.rate, src.chans, time.time() - t0, rms))
    finally:
        src.close()
    return "OK" if rms > 1 else "OFFEN (nur Stille - lief Musik?)"


@test("CYD am USB")
def _():
    import serial.tools.list_ports
    import cydamp_tray
    for p in serial.tools.list_ports.comports():
        print("  %s %s vid/pid %s/%s" % (p.device, p.description, p.vid, p.pid))
    port = cydamp_tray.find_port()
    return "OK (%s)" % port if port else "OFFEN (kein CYD gefunden)"


print("\n===== Zusammenfassung")
for n, r in results:
    print("%-32s %s" % (n, r))
print("FERTIG")
log.flush()
os._exit(0)  # haengende Hintergrund-Threads nicht abwarten
