#!/usr/bin/env python3
"""Screenshot vom CYD als PNG.

Laeuft die CYDamp-Bridge, holt sie das Bild ueber ihre bestehende Verbindung (Remote-Modus bleibt sichtbar).
Sonst wird der Port direkt geoeffnet (der CYD startet dabei neu).

Aufruf: screenshot.py [port] [ausgabe.png]   (port z.B. /dev/ttyUSB0 oder COM5, sonst der erste CH340; laeuft die App, egal)
"""
import os
import struct
import subprocess
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cydplat  # noqa: E402

W, H = 320, 240
REQ_DIR = cydplat.RUNTIME_DIR
REQ_FILE = os.path.join(REQ_DIR, "screenshot.req")
CMD_FILE = os.path.join(REQ_DIR, "command.req")  # beliebige Zeile, die die Bridge an den CYD weiterreicht


def to_png(data, path):
    """RGB565 (big endian, Zeile fuer Zeile) -> PNG-Datei, ohne Zusatzpakete."""
    rows = bytearray()
    for y in range(H):
        rows.append(0)
        line = [(data[(y * W + x) * 2] << 8) | data[(y * W + x) * 2 + 1] for x in range(W)]
        for x in range(W):
            v = line[x]
            # Das Panel liefert beim Auslesen Rot um ein Pixel verspaetet -> Rot vom naechsten Pixel nehmen
            r = line[min(x + 1, W - 1)] >> 11
            rows += bytes((r << 3, ((v >> 5) & 63) << 2, (v & 31) << 3))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def first_ch340():
    """Erster CH340-Port (USB-Seriell-Chip des CYD); ohne pyserial die uebliche Vorgabe."""
    try:
        from serial.tools import list_ports

        for p in list_ports.comports():
            if (p.vid, p.pid) == (0x1A86, 0x7523):
                return p.device
    except ImportError:
        pass
    return "COM3" if cydplat.IS_WIN else "/dev/ttyUSB0"


def bridge_active():
    """Haelt eine Bridge (CYDamp-App oder allein laufend) den Port? Dann geht alles ueber sie."""
    r = cydplat.ctl_request(dict(op="state"))
    if r is not None:
        return bool(r.get("connected"))
    if cydplat.IS_WIN:
        return False
    r = subprocess.run(["systemctl", "--user", "is-active", "cydamp-bridge.service"], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def via_bridge(outp):
    os.makedirs(REQ_DIR, exist_ok=True)
    if os.path.exists(outp):
        os.remove(outp)
    with open(REQ_FILE, "w") as f:
        f.write(outp)
    deadline = time.time() + 15
    while os.path.exists(REQ_FILE) and time.time() < deadline:
        time.sleep(0.2)
    if os.path.exists(REQ_FILE):
        os.remove(REQ_FILE)
        sys.exit("Bridge hat nicht geantwortet")
    if not os.path.exists(outp):
        sys.exit("Bridge konnte den Screenshot nicht holen (siehe ~/.cache/cydamp/app.log)")


def direct(port, outp):
    import serial

    s = serial.Serial()
    s.port, s.baudrate, s.timeout = port, 460800, 0.5
    s.dtr = False
    s.rts = False
    s.open()
    buf = b""
    deadline = time.time() + 10
    # Falls der CYD beim Oeffnen neu startet: so lange fragen, bis er antwortet
    while b"SCR\n" not in buf and time.time() < deadline:
        s.write(b"S\n")
        t = time.time() + 0.7
        while b"SCR\n" not in buf and time.time() < t:
            buf += s.read(256)
    if b"SCR\n" not in buf:
        sys.exit("keine Antwort vom CYD")
    data = buf.split(b"SCR\n", 1)[1]
    need = W * H * 2
    s.timeout = 3
    while len(data) < need:
        chunk = s.read(need - len(data))
        if not chunk:
            break
        data += chunk
    s.close()
    if len(data) < need:
        sys.exit("unvollstaendig: %d von %d Bytes" % (len(data), need))
    to_png(data[:need], outp)


def send_command(port, cmd):
    """Eine Zeile an den CYD schicken - ueber die Bridge, falls sie laeuft, sonst direkt."""
    if bridge_active():
        os.makedirs(REQ_DIR, exist_ok=True)
        with open(CMD_FILE, "w") as f:
            f.write(cmd + "\n")
        deadline = time.time() + 5
        while os.path.exists(CMD_FILE) and time.time() < deadline:
            time.sleep(0.1)
    else:
        import serial

        with serial.Serial(port, 460800, timeout=0.5) as s:
            time.sleep(2.5)  # CYD startet beim Oeffnen evtl. neu
            s.write(cmd.encode() + b"\n")
    time.sleep(1.5)  # neu zeichnen lassen


def main():
    args = sys.argv[1:]
    skin = None
    if "--skin" in args:
        i = args.index("--skin")
        skin = args[i + 1]
        del args[i:i + 2]
    port = args[0] if len(args) > 0 else first_ch340()
    outp = os.path.abspath(args[1] if len(args) > 1 else "screenshot.png")
    if skin is not None:
        send_command(port, "K " + skin)
    if bridge_active():
        via_bridge(outp)
    else:
        direct(port, outp)
    print("gespeichert:", outp)


if __name__ == "__main__":
    main()
