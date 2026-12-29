#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyserial", "numpy", "pillow", "resvg-py"]
# ///
"""CYDamp-Bridge: macht den CYD zur Winamp-Fernbedienung fuer Spotify (oder jeden MPRIS-Player).

Start:  uv run tools/spotify_bridge.py [--port /dev/ttyUSB0] [--player spotify,%any]
Braucht unter Linux: playerctl, pactl und parec (pipewire-pulse) fuers Spektrum.
Unter Windows: Media-Sessions, Core Audio und WASAPI-Loopback (tools/media_win.py, Pakete siehe dort).
"""
import argparse
import html.parser
import io
import json
import os
import socket
import re
import secrets
import select
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

import numpy as np
import serial
from PIL import Image, ImageOps

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cydplat  # noqa: E402  (Ordner, Steuer-Socket - Linux/Windows)
import screenshot  # noqa: E402  (PNG-Erzeugung + Anfrage-Datei, gleiches Verzeichnis)
import spotify_api  # noqa: E402  (Spotify Web API: Wiedergabe auf anderen Geraeten, z.B. Echo)
import steamgame  # noqa: E402  (laufendes Steam-Spiel -> Vollbild am CYD)

IS_WIN = cydplat.IS_WIN
if IS_WIN:
    import media_win  # noqa: E402

API_PLAYER = "spotify-api"  # Pseudo-Player in der Liste fuer Spotify Connect (anderes Geraet)

FIELDS = [
    "{{status}}",
    "{{artist}}",
    "{{title}}",
    "{{position}}",
    "{{mpris:length}}",
    "{{volume}}",
    "{{shuffle}}",
    "{{loop}}",
    # Zusatzinfos fuer die Now-Playing-Ansicht
    "{{mpris:artUrl}}",
    "{{xesam:album}}",
    "{{xesam:albumArtist}}",
    "{{xesam:trackNumber}}",
    "{{xesam:genre}}",
    "{{xesam:url}}",  # Seitenadresse (Browser) - fuers Ersatz-Cover, wenn die Seite kein Bild meldet
]
NFIELDS = len(FIELDS)
SEP, END = "\x1f", "\x1e"  # Feld- und Satzende (Titel koennen Tabs und Zeilenumbrueche enthalten)
PC_FMT = SEP.join(["{{playerInstance}}"] + FIELDS) + END
BAUD = 460800
COVER = 112  # Pixel, muss zu COVER_W/COVER_H in der Firmware passen
STATUS_DE = dict(Playing="spielt", Paused="pausiert", Stopped="gestoppt")
BARS = 25
VIS_H = 18
RATE = 44100
WAVE_PTS = 50  # Oszilloskop: Punkte pro Bild (CYD zeichnet sie 2 px breit)
WAVE_STEP = 8  # Samples pro Punkt -> 400 Samples = ~9 ms
FS_PTS, FS_STEP, FS_BARS, FS_MAX = 160, 4, 32, 62  # Vollbild-Visualisierung (F-Zeile)
FFT_N = 2048

# Einstellungen der Bridge (setzt die Companion-App, tools/cydamp_tray.py); gelten sofort, ohne Neustart
CONFIG_FILE = os.path.join(spotify_api.CONF_DIR, "config.json")
CONFIG_DEFAULTS = dict(player="spotify,%any", weather_loc="", lyrics=True, steam=True, spotify_api=True, wlan_id="", wlan_key="", wlan_ip="")
WLAN_TCP, WLAN_UDP = 4210, 4211  # siehe src/netlink.h
CFG_POLL_S = 5  # so oft die Einstellungen des CYD abfragen (er kann sie auch per Touch aendern)


def load_config():
    cfg = dict(CONFIG_DEFAULTS)
    try:
        with open(CONFIG_FILE) as f:
            cfg.update((k, v) for k, v in json.load(f).items() if k in CONFIG_DEFAULTS)
    except (OSError, ValueError):
        pass
    return cfg


def public_config(cfg):
    """Einstellungen fuer die App, ohne den WLAN-Schluessel."""
    return dict((k, v) for k, v in cfg.items() if k != "wlan_key")


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, CONFIG_FILE)


class PlayerWatch:
    """Zustand aller MPRIS-Player, ohne jede halbe Sekunde playerctl zu starten: ein dauerhaft laufendes
    "playerctl --follow" meldet Aenderungen (Status, Titel, Spulen; beim zuletzt aktiven Player jede Sekunde
    die Position). Den Startzustand meldet es aber nur fuer einen Player und verschwundene Player im
    Hintergrund gar nicht - darum alle LIST_S Sekunden "playerctl -l", neue Player und den gesteuerten
    fragt es dann einmal frisch ab."""

    LIST_S = 5

    def __init__(self, on_change):
        self.on_change = on_change  # bei echten Aenderungen (nicht beim Weiterzaehlen der Position)
        self.names = []  # Reihenfolge wie "playerctl -l"
        self.data = dict()  # Instanz -> (Felder, Zeitpunkt)
        self.lock = threading.Lock()
        self.list_at = 0.0
        self.proc = None

    def store(self, rec, t):
        f = rec.replace("\n", " ").split(SEP)
        if len(f) != NFIELDS + 1 or not f[0]:
            return
        inst, f = f[0], f[1:]
        with self.lock:
            old = self.data.get(inst)
            self.data[inst] = (f, t)
            if inst not in self.names:
                self.names.append(inst)
        if old is None or old[0][:3] != f[:3] or old[0][4:] != f[4:]:
            self.on_change()

    def follow(self, alive):
        while alive():
            try:
                self.proc = subprocess.Popen(
                    ["playerctl", "-a", "--follow", "metadata", "--format", PC_FMT],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                )
            except OSError as e:
                print("playerctl --follow:", e, file=sys.stderr)
                return
            rec = ""
            for line in self.proc.stdout:
                if line == "\n" and not rec:
                    self.list_at = 0.0  # zuletzt aktiver Player beendet: Liste gleich neu holen
                    continue
                rec += line
                if rec.endswith(END + "\n"):
                    self.store(rec[:-2], time.time())
                    rec = ""
            self.proc.wait()
            if alive():
                time.sleep(1)  # playerctl beendet (z.B. D-Bus neu gestartet): neu starten

    def fetch(self, inst):
        """Einen Player einmal frisch abfragen (Startzustand, neuer Player, Abgleich der Position)."""
        try:
            r = subprocess.run(["playerctl", "-p", inst, "metadata", "--format", PC_FMT], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=2)
        except subprocess.TimeoutExpired:
            return
        out = r.stdout.rstrip("\n")
        if r.returncode == 0 and out.endswith(END):
            self.store(out[:-1], time.time())

    def refresh(self, current):
        try:
            r = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=2)
        except subprocess.TimeoutExpired:
            return
        names = r.stdout.split() if r.returncode == 0 else []
        with self.lock:
            self.names = names
            for k in [k for k in self.data if k not in names]:
                del self.data[k]
            todo = [p for p in names if p not in self.data]
        if current in names and current not in todo:
            todo.append(current)  # Position abgleichen (beim Folgen rechnet playerctl sie nur hoch)
        for p in todo:
            self.fetch(p)
        self.list_at = time.time()

    def snapshot(self):
        with self.lock:
            return list(self.names), dict(self.data)

    @staticmethod
    def fields_now(entry, now):
        """Felder eines Players mit hochgerechneter Position (gemeldet wird sie nur ab und zu)."""
        f, t = entry
        f = list(f)
        if f[0] == "Playing" and f[3].strip().isdigit():
            pos = int(f[3]) + int((now - t) * 1e6)
            if f[4].strip().isdigit() and int(f[4]) > 0:
                pos = min(pos, int(f[4]))
            f[3] = str(pos)
        return f

    def stop(self):
        if self.proc:
            self.proc.kill()


class ParecSource:
    """Mono-Samples (float32, Bereich wie int16) vom Monitor der Standard-Ausgabe (PipeWire/Pulse)."""

    def __init__(self):
        self.rate = RATE
        self.proc = subprocess.Popen(["parec", "-d", "@DEFAULT_MONITOR@", "--raw", "--format=s16le", "--channels=1",
                                      "--rate=%d" % RATE, "--latency-msec=20"],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def read(self, n):
        raw = self.proc.stdout.read(n * 2)
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) if raw else None

    def close(self):
        self.proc.kill()


# Zeichen, die der CYD-Zeichensatz (CP437) nicht hat, lesbar ersetzen statt als "?"
_CP437_SUBST = str.maketrans({"\u2014": "-", "\u2013": "-", "\u2012": "-", "\u2010": "-", "\u2212": "-",
                              "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"',
                              "\u201e": '"', "\u2026": "...", "\u00b4": "'", "\u2022": "\u2219"})


def to_cp437(s):
    s = s.translate(_CP437_SUBST)
    out = []
    for c in s:
        try:
            c.encode("cp437")
        except UnicodeEncodeError:  # z.B. "č" -> "c": Akzent weg, Grundbuchstabe bleibt
            c = "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x)) or c
        out.append(c)
    return "".join(out)


class _IconFinder(html.parser.HTMLParser):
    """Sammelt Bild-Kandidaten aus dem <head> einer Seite: <link rel="...icon..."> und og:image."""

    def __init__(self):
        super().__init__()
        self.found = []  # (Rang, Adresse) - kleiner ist besser

    def handle_starttag(self, tag, attrs):
        a = dict((k.lower(), v or "") for k, v in attrs)
        if tag == "link" and "icon" in a.get("rel", "").lower() and a.get("href"):
            rel, href = a["rel"].lower(), a["href"]
            svg = href.lower().split("?")[0].endswith(".svg") or "svg" in a.get("type", "")
            sizes = [int(x) for x in re.findall(r"(\d+)x\d+", a.get("sizes", ""))]
            size = 256 if svg else max(sizes) if sizes else (180 if "apple-touch" in rel else 32)  # SVG: beliebig scharf
            self.found.append((0 if size >= 96 else 2, -size, href))
        elif tag == "meta" and a.get("property", a.get("name", "")).lower() in ("og:image", "twitter:image") and a.get("content"):
            self.found.append((1, 0, a["content"]))


class SiteIcons:
    """Ersatz-Cover fuer Browser-Wiedergaben ohne Bild: Symbol der Webseite (Apple-Touch-Icon, grosses Favicon,
    og:image, sonst /favicon.ico). Laedt im Hintergrund, merkt sich das Ergebnis je Seite (auch "keins") und
    legt ein fertiges 112x112-Bild in den Cache-Ordner. get() liefert sofort: file://-Adresse oder ""."""

    DIR = os.path.join(cydplat.CACHE_DIR, "siteicons")
    UA = "Mozilla/5.0 (X11; Linux x86_64) CYDamp"

    def __init__(self):
        self.known = dict()  # Seite -> file://-Adresse oder "" (keins gefunden)
        self.busy = set()

    @staticmethod
    def site(url):
        u = urllib.parse.urlsplit(url)
        return "%s://%s" % (u.scheme, u.netloc) if u.scheme in ("http", "https") and u.netloc else ""

    def get(self, page_url, done):
        site = self.site(page_url)
        if not site:
            return ""
        if site in self.known:
            return self.known[site]
        if site not in self.busy:
            self.busy.add(site)
            threading.Thread(target=self.fetch, args=(site, page_url, done), daemon=True).start()
        return ""

    def fetch(self, site, page_url, done):
        url = ""
        try:
            url = self.find(site, page_url)
        except Exception as e:
            print("Seiten-Symbol %s: %s" % (site, e), file=sys.stderr)
        self.known[site] = url
        self.busy.discard(site)
        print("Seiten-Symbol %s: %s" % (site, "gefunden" if url else "keins"))
        if url:
            done()  # Status-Schleife schickt das Bild gleich

    def open(self, url, limit):
        req = urllib.request.Request(url, headers={"User-Agent": self.UA})
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.read(limit), r.geturl()

    def find(self, site, page_url):
        cands = []
        try:
            raw, base = self.open(page_url, 400_000)
            p = _IconFinder()
            p.feed(raw.decode("utf-8", "replace"))
            cands = [urllib.parse.urljoin(base, h) for _, _, h in sorted(p.found)]
        except Exception as e:
            print("Seiten-Symbol: Seite nicht lesbar (%s)" % e, file=sys.stderr)
        cands.append(site + "/favicon.ico")
        for c in dict.fromkeys(cands):  # Reihenfolge behalten, doppelte weg
            try:
                data, _ = self.open(c, 2_000_000)
                img = self.square(self.decode(data))
            except Exception:
                continue
            os.makedirs(self.DIR, exist_ok=True)
            path = os.path.join(self.DIR, re.sub(r"[^a-z0-9.-]", "_", site.split("://", 1)[1].lower()) + ".png")
            img.save(path)
            return "file://" + path
        return ""

    @staticmethod
    def decode(data):
        """Bilddaten -> PIL-Bild; SVG ueber resvg (eigenstaendig, ohne Systembibliotheken, auch unter Windows)."""
        head = data[:512].lstrip().lower()
        if head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in head:
            import resvg_py
            png = resvg_py.svg_to_bytes(svg_string=data.decode("utf-8", "replace"), width=COVER, height=COVER)
            data = bytes(png)
        return Image.open(io.BytesIO(data))

    @staticmethod
    def square(img):
        """Fertiges COVERxCOVER-Bild. Grosse Bilder zuschneiden; kleine Symbole nicht verwaschen hochrechnen,
        sondern ganzzahlig vergroessern (scharfe Pixel) und auf ihre Randfarbe mittig setzen."""
        img = img.convert("RGBA")  # .ico: PIL nimmt von selbst die groesste Fassung
        if min(img.size) >= COVER * 0.8:
            bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
            return ImageOps.fit(Image.alpha_composite(bg, img).convert("RGB"), (COVER, COVER), Image.LANCZOS)
        k = max(1, (COVER * 3 // 4) // max(img.size))
        icon = img.resize((img.width * k, img.height * k), Image.NEAREST)
        px = [img.getpixel((x, y)) for x, y in ((0, 0), (img.width - 1, 0), (0, img.height - 1), (img.width - 1, img.height - 1))]
        edge = max(set(px), key=px.count)
        bg = Image.new("RGBA", (COVER, COVER), edge[:3] + (255,) if edge[3] > 128 else (0, 0, 0, 255))
        bg.alpha_composite(icon, ((COVER - icon.width) // 2, (COVER - icon.height) // 2))
        return bg.convert("RGB")


class NetPort:
    """Verhaelt sich wie serial.Serial (read/write/close), spricht aber per TCP mit dem CYD im WLAN.
    Erste Zeile ist die Anmeldung "A <Schluessel>", der CYD antwortet "#ok"."""

    def __init__(self, host, port, key):
        self.timeout = 0.2
        self.rest = b""
        self.sock = socket.create_connection((host, port), timeout=5)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock.sendall(("A %s\n" % key).encode("ascii", "replace"))
            buf = b""
            while b"\n" not in buf:
                chunk = self.sock.recv(256)
                if not chunk:
                    raise ConnectionError("CYD hat die Verbindung getrennt")
                buf += chunk
            line, self.rest = buf.split(b"\n", 1)
            if not line.startswith(b"#ok"):
                raise ConnectionError("CYD lehnt ab (WLAN neu einrichten)")
            self.sock.settimeout(3)  # fuer sendall; gelesen wird per select
        except Exception:
            self.sock.close()
            raise

    def read(self, n):
        if self.rest:
            d, self.rest = self.rest, b""
            return d
        try:
            if not select.select([self.sock], [], [], self.timeout)[0]:
                return b""
            d = self.sock.recv(max(n, 4096))
        except OSError as e:
            raise serial.SerialException(str(e))
        if not d:
            raise serial.SerialException("WLAN-Verbindung getrennt")
        return d

    def write(self, data):
        try:
            self.sock.sendall(data)
        except OSError as e:  # auch Zeitlimit: halb gesendete Zeilen lassen sich nicht retten -> neu verbinden
            raise serial.SerialException(str(e))

    def reset_input_buffer(self):
        pass

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Beacons:
    """Hoert auf die Meldungen der CYDs im WLAN (UDP-Broadcast alle 2 s): Kennung -> (IP, TCP-Port, Zeitpunkt)."""

    def __init__(self):
        self.seen = dict()
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("", WLAN_UDP))
                while True:
                    data, addr = s.recvfrom(256)
                    f = data.decode("ascii", "replace").split()
                    if len(f) >= 3 and f[0] == "CYDAMP" and f[2].isdigit():
                        self.seen[f[1]] = (addr[0], int(f[2]), time.time())
            except OSError as e:
                print("WLAN-Suche (UDP %d):" % WLAN_UDP, e, file=sys.stderr)
                time.sleep(30)

    def find(self, wid, max_age=7):
        hit = self.seen.get(wid)
        if hit and time.time() - hit[2] < max_age:
            return "wlan:%s:%d" % hit[:2]
        return None

    def guess(self, wid, last_ip):
        """Falls die Broadcasts nicht ankommen (Firewall blockt eingehendes UDP, z.B. ufw): zuletzt bekannte IP
        und Geraete aus der Nachbartabelle, deren MAC auf die Kennung endet. Probiert nur den TCP-Port."""
        cands = [last_ip] if last_ip else []
        cands += [ip for ip in neighbor_ips(wid) if ip not in cands]
        for ip in cands:
            try:
                socket.create_connection((ip, WLAN_TCP), timeout=0.7).close()
                return "wlan:%s:%d" % (ip, WLAN_TCP)
            except OSError:
                pass
        return None


def neighbor_ips(wid):
    """IPs aus der ARP-/Nachbartabelle, deren MAC-Adresse auf die CYD-Kennung (letzte 3 Bytes) endet."""
    if len(wid) != 6:
        return []
    want = [sep.join(wid[i:i + 2] for i in (0, 2, 4)) for sep in (":", "-")]
    try:
        out = subprocess.run(["arp", "-a"] if cydplat.IS_WIN else ["ip", "neigh"], capture_output=True, text=True,
                             timeout=3, **(dict(creationflags=0x08000000) if cydplat.IS_WIN else dict())).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    ips = []
    for ln in out.lower().splitlines():
        f = ln.split()
        if f and any(x.endswith(w) for x in f for w in want):
            ips.append(f[0])
    return ips


class Bridge:
    def __init__(self, port, config, use_api=True):
        self.config = config
        self.port = port
        self.player = config["player"]  # Startwunsch, z.B. "spotify,%any"
        self.cyd_cfg, self.cyd_cfg_at, self.cfg_ask_at = dict(), 0.0, 0.0  # Einstellungen des CYD (Antwort auf "Q")
        # Firmware am anderen Ende (Antwort auf "?": "#id\t<Name>\t<Version>"). Per USB kann auch ein CYD mit
        # anderer Firmware haengen (z.B. CYDmirror) - dann nichts von ihm uebernehmen (siehe cyd_is_cydamp).
        self.cyd_app, self.cyd_ver, self.id_ask_at = "", "", 0.0
        self.cfg_poll = CFG_POLL_S  # die Simulation der App fragt oefter (Standby, Ansichten wechseln am CYD)
        self.mirror = dict()  # zuletzt an den CYD Geschicktes (siehe mirror_line)
        self.weather_wake = threading.Event()
        self.weather_text = ""
        self.chosen = None  # am CYD ausgewaehlter Player (Instanzname)
        self.current = None  # tatsaechlich gesteuerter Player
        self.players = []
        self.vol, self.bal = -1, 0
        self.fs_at = 0.0  # zuletzt "!fs" vom CYD (Vollbild-Visualisierung aktiv)
        self.np = ("", "", "", 0, 0.0, "Stopped", 0.0)  # artist, title, album, Laenge, Position, Status, Zeitpunkt
        self.lyrics = []  # [(Sekunde, Zeile)] des aktuellen Titels
        self.lyrics_cache = dict()
        self.weather_line = b""
        self.api = spotify_api.SpotifyAPI()
        if not use_api or not config["spotify_api"]:
            self.api.ok = False
            print("Spotify Web API: abgeschaltet")
        else:
            print("Spotify Web API:", "angemeldet" if self.api.ok else "nicht angemeldet (optional, --spotify-login)")
        self.weather_loc = config["weather_loc"]
        self.last_art = None  # zuletzt gesendetes Cover
        self.icons = SiteIcons()
        self.game = (0, "", None)  # laufendes Steam-Spiel: ID, Name, JPEG
        self.game_resend = threading.Event()  # CYD will das Spielbild (neu) haben
        self.art_fails = 0
        self.scr_path = None  # laufender Screenshot: Zieldatei
        self.scr_need = 0
        self.scr_started = 0.0
        self.lock = threading.Lock()
        self.poke = threading.Event()
        self.alive = True
        self.watch = (media_win.PlayerWatch if IS_WIN else PlayerWatch)(self.poke.set)  # neue Titel sofort zum CYD
        self.vol_dirty, self.vol_at, self.vol_proc = True, 0.0, None
        self.wlan = port.startswith("wlan:")
        self.wifi_scan = ("", 0.0)  # letzte Antwort der WLAN-Suche (Zeile, Zeitpunkt)
        self.wlan_pending = False  # WLAN gerade per USB eingerichtet: Kennung aus der naechsten #cfg merken
        self.paired = False  # Schluessel dieser App beim CYD angemeldet (einmal je USB-Verbindung)
        if self.wlan:  # "wlan:IP:Port" - CYD im WLAN (siehe Beacons)
            host, tcp = port[5:].rsplit(":", 1)
            self.ser = NetPort(host, int(tcp), config.get("wlan_key", ""))
            return
        self.ser = serial.Serial()
        self.ser.port, self.ser.baudrate, self.ser.timeout = port, BAUD, 0.2
        self.ser.write_timeout = 3  # ein Cover (~25 KB) braucht ~0,6 s
        self.ser.dtr = False  # CYD nicht resetten
        self.ser.rts = False
        self.ser.open()
        time.sleep(2)  # CYD startet beim Oeffnen neu
        self.ser.reset_input_buffer()

    # ---------- Serial ----------
    def send(self, data: bytes, force=False):
        # waehrend der CYD einen Screenshot schickt, liest er nichts - sonst laeuft sein Puffer ueber
        if (self.scr_path and not force) or not self.alive:
            return
        self.mirror_line(data)
        with self.lock:
            try:
                self.ser.write(data)
            except serial.SerialTimeoutException:
                pass  # CYD haengt kurz (z.B. Neustart) - Daten verwerfen
            except serial.SerialException as e:
                print("Serial-Fehler:", e, file=sys.stderr)
                self.alive = False

    def mirror_line(self, data):
        """Merkt sich, was der CYD bekommt, fuer die Bildschirm-Simulation der App (gleiche Daten wie der CYD)."""
        m, k = self.mirror, data[:2]
        if k == b"V ":
            m["v"] = (data[2:2 + BARS], data[3 + BARS:3 + BARS + WAVE_PTS], time.time())
            return
        if k == b"C ":
            head, _, px = data.partition(b"\n")
            m["cover"] = px if len(px) == COVER * COVER * 2 else None
            m["cover_ver"] = m.get("cover_ver", 0) + 1
            return
        if k == b"D ":
            m["game"] = data.partition(b"\n")[2] or None
            return
        line = data.rstrip(b"\n").decode("cp437", "replace")
        if k == b"T\t":
            m["t"], m["t_at"] = line.split("\t")[1:], time.time()
        elif k == b"I\t":
            m["i"] = line.split("\t")[1:]
        elif k == b"P\t":
            f = line.split("\t")
            m["p"] = (int(f[1]) if f[1].lstrip("-").isdigit() else -1, [f[j:j + 3] for j in range(2, len(f) - 2, 3)])
        elif line == "L" or k == b"L\t":
            m["l"] = (line.split("\t") + ["", "", ""])[1:4] if k == b"L\t" else None
        elif k == b"E\t":
            m["e"] = line.split("\t")[1:]

    def reader(self):
        buf = b""
        errors = 0
        while self.alive:
            try:
                buf += self.ser.read(256)
                errors = 0
            except serial.SerialException as e:
                # kurzzeitig beim Reset des CYD nach dem Oeffnen - einfach weiterlesen
                errors += 1
                if errors > 50:
                    print("Serial-Fehler:", e, file=sys.stderr)
                    self.alive = False
                    return
                time.sleep(0.1)
                continue
            while True:
                if self.scr_need:  # Rohdaten des Screenshots
                    if len(buf) < self.scr_need:
                        break
                    data, buf = buf[: self.scr_need], buf[self.scr_need :]
                    self.scr_need = 0
                    self.finish_screenshot(data)
                    continue
                if b"\n" not in buf:
                    break
                line, buf = buf.split(b"\n", 1)
                line = line.strip().decode("utf-8", "replace")  # SSIDs der WLAN-Suche koennen Umlaute haben
                if line == "SCR" and self.scr_path:
                    self.scr_need = screenshot.W * screenshot.H * 2
                elif line.startswith("!"):
                    self.command(line[1:])
                elif line.startswith("#wifi"):
                    self.wifi_scan = (line, time.time())
                elif line.startswith("#id\t"):
                    f = line.split("\t")
                    if f[1] != self.cyd_app:
                        print("CYD meldet sich als", " ".join(f[1:3]))
                    self.cyd_app, self.cyd_ver = f[1], (f[2] if len(f) > 2 else "")
                elif line.startswith("#cfg\t") and not self.cyd_is_cydamp():
                    pass  # andere Firmware: deren Einstellungen (IP, Kennung) nicht uebernehmen
                elif line.startswith("#cfg\t"):
                    self.cyd_cfg = dict(kv.split("=", 1) for kv in line.split("\t")[1:] if "=" in kv)
                    self.cyd_cfg_at = time.time()
                    wid, ip = self.cyd_cfg.get("wid", ""), self.cyd_cfg.get("ip", "")
                    if ip and ip != self.config.get("wlan_ip"):  # fuer die Suche ohne Broadcast (Firewall)
                        self.apply_config(dict(wlan_ip=ip))
                    if self.wlan_pending and wid:  # gerade eingerichtet: diesen CYD kuenftig im WLAN suchen
                        self.wlan_pending = False
                        self.apply_config(dict(wlan_id=wid))
                    if not self.wlan and not self.paired:
                        self.pair(wid)
                elif line.startswith("#"):
                    print("CYD:", line[1:])  # Diagnose (z.B. Antwort auf "X")
            if self.scr_path and time.time() - self.scr_started > 10:
                print("Screenshot abgebrochen (Zeitlimit)", file=sys.stderr)
                self.scr_need = 0
                self.end_screenshot()

    def cyd_is_cydamp(self):
        """Laeuft am anderen Ende CYDamp? Per WLAN ja (der Beacon "CYDAMP ..." hat ihn ausgewiesen), per USB erst,
        wenn er sich mit "#id\tCYDamp" gemeldet hat."""
        return self.wlan or self.cyd_app == "CYDamp"

    def pair(self, wid):
        """Per USB: Schluessel dieser App beim CYD anmelden (er merkt sich mehrere, z.B. fuer Linux und Windows
        auf demselben PC) und die WLAN-Kennung uebernehmen, falls er schon eingerichtet ist - auch wenn das
        WLAN von einem anderen Rechner aus eingerichtet wurde."""
        self.paired = True
        key = self.config.get("wlan_key") or secrets.token_hex(16)
        changes = dict()
        if key != self.config.get("wlan_key"):
            changes["wlan_key"] = key
        if wid and self.cyd_cfg.get("wifi", "0") != "0" and wid != self.config.get("wlan_id"):
            changes["wlan_id"] = wid
        if changes:
            self.apply_config(changes)
        self.send(("G %s\n" % key).encode("ascii"), force=True)

    # ---------- Screenshot (Anfrage per Datei von tools/screenshot.py) ----------
    def check_screenshot_request(self):
        if self.scr_path or not os.path.exists(screenshot.REQ_FILE):
            return
        with open(screenshot.REQ_FILE) as f:
            path = f.read().strip()
        if not path:
            self.end_screenshot()
            return
        self.scr_path = path
        self.scr_started = time.time()
        print("Screenshot ->", path)
        self.send(b"S\n", force=True)

    def check_command_request(self):
        if self.scr_path or not os.path.exists(screenshot.CMD_FILE):
            return
        # erst lesen und loeschen, dann senden: eine kaputte Datei darf die Bridge nicht dauerhaft lahmlegen.
        # Bytes unveraendert weiterreichen (der CYD erwartet CP437, z.B. fuer Umlaute in Testzeilen)
        try:
            with open(screenshot.CMD_FILE, "rb") as f:
                data = f.read()
        finally:
            os.remove(screenshot.CMD_FILE)
        for l in data.split(b"\n"):
            l = l.strip(b"\r")
            if l.strip():
                print("Befehl ->", l.decode("cp437"))
                self.send(l + b"\n", force=True)

    def finish_screenshot(self, data):
        try:
            screenshot.to_png(data, self.scr_path)
        except OSError as e:
            print("Screenshot-Fehler:", e, file=sys.stderr)
        self.end_screenshot()

    def end_screenshot(self):
        self.scr_path = None
        try:
            os.remove(screenshot.REQ_FILE)
        except FileNotFoundError:
            pass
        self.poke.set()  # sofort wieder Status schicken

    # ---------- playerctl ----------
    def pc(self, *args, player=None):
        if IS_WIN:
            return self.watch.control(player or self.current, *args)
        try:
            r = subprocess.run(
                ["playerctl", "-p", player or self.current or self.player, *args],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return r.stdout.strip() if r.returncode == 0 else None
        except subprocess.TimeoutExpired:
            return None

    def command(self, cmd):
        if cmd == "fs":
            self.fs_at = time.time()  # CYD zeigt Vollbild-Visualisierung (meldet sich jede Sekunde)
            return
        print("CYD ->", cmd)
        parts = cmd.split(" ", 1)
        name, arg = parts[0], parts[1] if len(parts) > 1 else ""
        simple = dict(play="play", playpause="play-pause", stop="pause", next="next", prev="previous")
        if self.current == API_PLAYER and self.api_command(name, arg):
            self.poke.set()
            return
        if name in simple:
            self.pc(simple[name])
        elif name == "seek":
            self.pc("position", "%.1f" % float(arg))
        elif name == "vol":
            self.sink_set(int(arg), self.bal)
        elif name == "bal":
            self.sink_set(self.vol if self.vol >= 0 else 50, int(arg))
        elif name == "cover":
            self.last_art = None  # CYD will das Cover (neu) haben
        elif name == "game":
            self.game_resend.set()
        elif name == "player":
            i = int(arg)
            if 0 <= i < len(self.players):
                self.chosen = self.current = self.players[i]
                print("Steuere jetzt:", self.friendly(self.current))
        elif name == "shuffle" and arg in ("On", "Off"):
            self.pc("shuffle", arg)
        elif name == "loop" and arg in ("None", "Playlist", "Track"):
            self.pc("loop", arg)
        self.poke.set()

    # ---------- Spotify Web API (anderes Geraet) ----------
    def api_info(self):
        """Wiedergabe laut Spotify, aber nur wenn sie NICHT im Browser dieses PCs laeuft (das kann MPRIS besser)."""
        st = self.api.fresh_state() if self.api.ok else None
        item = (st or dict()).get("item")
        dev = (st or dict()).get("device") or dict()
        if not item or (dev.get("name") or "").startswith("Web Player"):
            return None
        playing = bool(st.get("is_playing"))
        prog = (st.get("progress_ms") or 0) / 1000 + (time.time() - self.api.state_at if playing else 0)
        if item.get("type") == "episode":
            show = item.get("show") or dict()
            artist, album, imgs = show.get("publisher") or show.get("name") or "", show.get("name") or "", item.get("images") or []
            album_artist, track_no = "", ""
        else:
            alb = item.get("album") or dict()
            artist = ", ".join(a.get("name", "") for a in item.get("artists") or [])
            album, imgs = alb.get("name") or "", alb.get("images") or []
            album_artist = ", ".join(a.get("name", "") for a in alb.get("artists") or [])
            track_no = str(item.get("track_number") or "")
        # kleinstes Bild, das noch gross genug ist (Spotify liefert 640/300/64)
        big = [i for i in imgs if (i.get("width") or 0) >= COVER]
        art = (min(big, key=lambda i: i["width"]) if big else (imgs[0] if imgs else dict())).get("url", "")
        secs = (item.get("duration_ms") or 0) / 1000
        return dict(
            status="Playing" if playing else "Paused", artist=artist, title=item.get("name") or "", album=album,
            album_artist=album_artist, track_no=track_no, art=art, secs=secs, pos=min(prog, secs or prog),
            shuffle="true" if st.get("shuffle_state") else "false",
            loop=dict(off="None", context="Playlist", track="Track").get(st.get("repeat_state"), "None"),
            vol=dev.get("volume_percent"), device=dev.get("name") or "Spotify",
        )

    def api_command(self, name, arg):
        a, st = self.api, self.api.state or dict()
        playing = bool(st.get("is_playing"))
        if name == "playpause":
            name = "stop" if playing else "play"
        if name == "play":
            a.play()
            st["is_playing"] = True  # sofort anzeigen, Spotify bestaetigt beim naechsten Abfragen
        elif name == "stop":
            a.pause()
            st["is_playing"] = False
        elif name == "next":
            a.next()
        elif name == "prev":
            a.prev()
        elif name == "seek":
            a.seek(float(arg))
            st["progress_ms"], a.state_at = int(float(arg) * 1000), time.time()
        elif name == "vol":
            a.volume(int(arg))
            if st.get("device"):
                st["device"]["volume_percent"] = int(arg)
        elif name == "shuffle":
            a.shuffle(arg == "On")
        elif name == "loop":
            a.repeat(dict(None_="off", Playlist="context", Track="track").get(arg if arg != "None" else "None_", "off"))
        else:
            return False  # bal, cover, player: wie bisher
        return True

    # ---------- Cover ----------
    @staticmethod
    def load_cover(url):
        """Cover laden, auf COVER x COVER zuschneiden, als RGB565 (big endian) zurueckgeben.
        Big endian, weil TFT_eSPI.pushImage die Bytes in Speicher-Reihenfolge ans Display schickt."""
        if url.startswith("file://"):
            data = open(urllib.parse.unquote(url[7:]), "rb").read()
        elif url.startswith("http"):
            url = url.replace("https://open.spotify.com/image/", "https://i.scdn.co/image/")
            data = urllib.request.urlopen(url, timeout=3).read()
        else:
            raise ValueError("unbekannte Cover-Adresse: " + url[:40])
        img = ImageOps.fit(Image.open(io.BytesIO(data)).convert("RGB"), (COVER, COVER), Image.LANCZOS)
        a = np.asarray(img, dtype=np.uint16)
        rgb = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
        return rgb.astype(">u2").tobytes()

    def update_cover(self, url):
        if url == self.last_art:
            return
        if not url:
            self.send(b"C 0 0 0\n")
            self.last_art = url
            return
        try:
            px = self.load_cover(url)
        except Exception as e:  # z.B. Datei noch nicht geschrieben - beim naechsten Mal nochmal
            self.art_fails += 1
            if self.art_fails >= 4:
                print("Cover-Fehler:", e, file=sys.stderr)
                self.send(b"C 0 0 0\n")
                self.last_art = url
                self.art_fails = 0
            return
        self.art_fails = 0
        self.send(b"C %d %d %d\n" % (COVER, COVER, len(px)) + px)
        self.last_art = url

    # ---------- Systemlautstaerke (PipeWire/Pulse) ----------
    def volume_watch(self):
        """Merkt Aenderungen der Systemlautstaerke (statt pactl jede halbe Sekunde zu fragen)."""
        if IS_WIN:  # Core Audio fragen ist billig: alle 1,5 s nachsehen
            while self.alive:
                self.vol_dirty = True
                time.sleep(1.5)
            return
        while self.alive:
            try:
                self.vol_proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                 text=True, env=dict(os.environ, LC_ALL="C"))  # Meldungen unuebersetzt
            except OSError as e:
                print("pactl subscribe:", e, file=sys.stderr)
                return
            for line in self.vol_proc.stdout:
                # "Event 'change' on sink #56" (Lautstaerke) bzw. "... on server #..." (andere Standard-Ausgabe)
                if " on sink #" in line or " on server #" in line:
                    self.vol_dirty = True
            self.vol_proc.wait()
            if self.alive:
                time.sleep(2)

    def sink_get(self):
        self.vol_dirty, self.vol_at = False, time.time()
        if IS_WIN:
            lr = media_win.volume_get()
            if lr:
                self.set_vol_lr(*lr)
            return
        try:
            out = subprocess.run(
                ["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=2
            ).stdout
        except subprocess.TimeoutExpired:
            return
        pct = [int(p) for p in re.findall(r"(\d+)%", out.split("\n")[0])]
        if not pct:
            return
        self.set_vol_lr(*((pct[0], pct[1]) if len(pct) >= 2 else (pct[0], pct[0])))

    def set_vol_lr(self, left, right):
        v = max(left, right)
        self.vol = min(v, 100)
        self.bal = 0 if v == 0 else round((right - left) / v * 100)

    def sink_set(self, vol, bal):
        vol = max(0, min(100, vol))
        bal = max(-100, min(100, bal))
        left = round(vol * (1 - max(0, bal) / 100))
        right = round(vol * (1 - max(0, -bal) / 100))
        if IS_WIN:
            media_win.volume_set(left, right)
        else:
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "%d%%" % left, "%d%%" % right], timeout=2)
        self.vol, self.bal = vol, bal

    # ---------- Player-Liste ----------
    @staticmethod
    def friendly(inst):
        if inst == API_PLAYER:
            return "Spotify"
        low = inst.lower()
        # Windows-App-Kennungen, z.B. "Spotify.exe", "SpotifyAB.SpotifyMusic_...!Spotify", "MSEdge",
        # Firefox meldet sich als "308046B0AF4A39CB"
        for key, name in (("spotify", "Spotify"), ("firefox", "Firefox"), ("308046b0af4a39cb", "Firefox"),
                          ("msedge", "Edge"), ("chromium", "Chromium"), ("chrome", "Chrome"), ("vlc", "VLC"),
                          ("mpv", "mpv"), ("zunemusic", "Media Player"), ("opera", "Opera"), ("brave", "Brave")):
            if key in low:
                return name
        base = inst.split("#")[0].split("!")[-1].split(".")[0]
        return base[:1].upper() + base[1:]

    def pick_current(self, infos):
        """Ausgewaehlter Player, sonst Startwunsch (z.B. spotify), sonst der spielende, sonst der erste."""
        if self.chosen in self.players:
            return self.chosen
        for want in self.player.split(","):
            if want == "%any":
                break
            for p in self.players:
                if p.split(".")[0].lower() == want or self.friendly(p).lower() == want:
                    return p
        for p in self.players:
            if infos.get(p, ("",))[0] == "Playing":
                return p
        return self.players[0] if self.players else None

    @staticmethod
    def clean(s, n=70):
        s = "".join(" " if ord(c) < 32 else c for c in s).strip()[:n]
        return to_cp437(s)

    def status_loop(self):
        last_hello = 0
        last_clock = 0
        last_print = None
        while self.alive:
            now = time.time()
            if now - last_hello > 1:
                self.send(b"H\n")
                # Uhrzeit fuer den Standby-Bildschirm: Unix-Zeit und Abstand der Ortszeit zu UTC (Sekunden)
                if now - last_clock >= 30:
                    self.send(b"Z %d %d\n" % (int(now), cydplat.utc_offset()))
                    if self.weather_line:
                        self.send(self.weather_line)  # auch nach einem Neustart des CYD bald wieder da
                    last_clock = now
                last_hello = now
            # alle Player (fuer die Liste am CYD): Zustand meldet "playerctl --follow", Liste alle paar Sekunden frisch
            if now - self.watch.list_at > PlayerWatch.LIST_S:
                self.watch.refresh(self.current)
            names, data = self.watch.snapshot()
            self.players = names
            infos = dict((p, list(data[p][0][:3]) if p in data else ["Stopped", "", ""]) for p in names)
            api = self.api_info()
            if api:
                # vorne einreihen: steuert man im Browser ein anderes Geraet, meldet Firefox nur "pausiert"
                self.players.insert(0, API_PLAYER)
                infos[API_PLAYER] = [api["status"], api["artist"], api["title"]]
            self.current = self.pick_current(infos)
            rows = []
            for p in self.players:
                st, artist, title = infos[p]
                track = " - ".join(x for x in (self.clean(artist, 40), self.clean(title, 50)) if x)
                rows += [self.friendly(p), dict(Playing="P", Paused="A").get(st, "S"), track]
            active = self.players.index(self.current) if self.current in self.players else -1
            self.send(("P\t%d\t" % active + "\t".join(rows) + "\n").encode("cp437", "replace"))
            if self.vol_dirty or now - self.vol_at > 10:  # sonst nur Sicherheitsabfrage alle 10 s
                self.sink_get()

            f = None
            if self.current == API_PLAYER and api:
                f = [api["status"], api["artist"], api["title"], str(int(api["pos"] * 1e6)),
                     str(int(api["secs"] * 1e6)), "", api["shuffle"], api["loop"], api["art"],
                     api["album"], api["album_artist"], api["track_no"], ""]
            elif self.current in data:
                f = PlayerWatch.fields_now(data[self.current], now)
            if f is None:
                fields = ["Stopped", "", "Kein Player gefunden", "0", "0", "-1", "", ""]
                info = ["Titel", "Kein Player gefunden", "Interpret", ""]
                art = ""
            else:
                status, artist, title, pos, length, vol, shuf, loop = f[:8]
                art, album, album_artist, track_no, genre = f[8:13]
                if not art.strip() and len(f) > 13:
                    art = self.icons.get(f[13].strip(), self.poke.set)  # Symbol der Webseite statt Fragezeichen
                to_s = lambda v: "%.1f" % (int(v) / 1e6) if v.strip().isdigit() else "0"
                shuf_i = "1" if shuf.lower() == "true" else "0" if shuf.lower() == "false" else ""
                fields = [status, self.clean(artist), self.clean(title), to_s(pos), to_s(length), "", shuf_i, loop]
                secs = int(length) // 1_000_000 if length.strip().isdigit() else 0
                info = ["Titel", self.clean(title, 90), "Interpret", self.clean(artist, 90)]
                info += ["Album", self.clean(album, 90)]
                if album_artist and album_artist != artist:
                    info += ["Album-Int.", self.clean(album_artist, 60)]
                info += ["Nr.", self.clean(track_no, 8), "Genre", self.clean(genre, 40)]
                info += ["Laenge", "%d:%02d" % (secs // 60, secs % 60) if secs else ""]
                pname = api["device"] if self.current == API_PLAYER and api else self.friendly(self.current)
                info += ["Player", "%s (%s)" % (pname, STATUS_DE.get(status, status))]
                pos_s = int(pos) / 1e6 if pos.strip().isdigit() else 0.0
                self.np = (artist.strip(), title.strip(), album.strip(), secs, pos_s, status, time.time())
            self.send(("I\t" + "\t".join(info) + "\n").encode("cp437", "replace"))
            self.update_cover(art)
            # Lautstaerke + Balance = System (Standard-Ausgabe), nicht der Player
            if self.current == API_PLAYER and api and api["vol"] is not None:
                fields[5] = str(api["vol"])  # Lautstaerke des Geraets (z.B. Echo), keine Balance
                fields = fields[:8] + ["0"]
            else:
                fields[5] = str(self.vol)
                fields = fields[:8] + [str(self.bal)]
            line = "T\t" + "\t".join(fields) + "\n"
            self.send(line.encode("cp437", "replace"))
            show = (fields[0], fields[1], fields[2])
            if show != last_print:
                print("Player:", " | ".join(show))
                last_print = show
            if not self.cyd_app and now - self.id_ask_at > 3:  # fragen, bis eine Antwort kommt
                self.send(b"?\n")
                self.id_ask_at = now
            if now - self.cfg_ask_at > self.cfg_poll:
                self.send(b"Q\n")
                self.cfg_ask_at = now
            self.check_command_request()
            self.check_screenshot_request()
            self.poke.wait(0.5)
            self.poke.clear()

    # ---------- Spektrum: was gerade aus dem Lautsprecher kommt ----------
    def audio_source(self):
        """Linux: parec vom Monitor der Standard-Ausgabe; Windows: WASAPI-Loopback. None, wenn nicht moeglich."""
        if IS_WIN:
            try:
                return media_win.LoopbackSource()
            except Exception as e:
                print("Kein Spektrum (WASAPI-Loopback):", e, file=sys.stderr)
                return None
        if not shutil.which("parec"):
            print("parec fehlt - kein Spektrum", file=sys.stderr)
            return None
        return ParecSource()

    def vis_loop(self):
        src = self.audio_source()
        if src is None:
            return
        rate = src.rate
        win = np.hanning(FFT_N)
        freqs = np.fft.rfftfreq(FFT_N, 1 / rate)

        def bands(edges):
            # FFT-Bins je Band als Matrix, aufgefuellt mit dem ersten Bin des Bandes: so liefert
            # mag[idx].max(axis=1) alle Bandmaxima in einem numpy-Aufruf statt in einer Python-Schleife
            ix = [np.where((freqs >= edges[i]) & (freqs < edges[i + 1]))[0] for i in range(len(edges) - 1)]
            ix = [x if len(x) else np.array([np.argmin(abs(freqs - edges[i]))]) for i, x in enumerate(ix)]
            n = max(len(x) for x in ix)
            return np.array([np.concatenate([x, np.full(n - len(x), x[0])]) for x in ix])

        idx = bands(np.geomspace(50, 16000, BARS + 1))
        ring = np.zeros(FFT_N, dtype=np.float32)
        chunk = rate // 30  # ~30 Bilder/s
        norm = FFT_N / 4 * 32768
        tilt = np.linspace(0, 12, BARS)  # Hoehen anheben, wie Winamp
        fs_idx = bands(np.geomspace(40, 16000, FS_BARS + 1))
        fs_tilt = np.linspace(0, 12, FS_BARS)
        digits = lambda a: (np.asarray(a) + 48).astype(np.uint8).tobytes()  # Werte als Zeichen '0' + Wert
        try:
            while self.alive:
                s = src.read(chunk)
                if s is None:
                    break
                ring = np.concatenate([ring[len(s):], s])
                mag = np.abs(np.fft.rfft(ring * win)) / norm
                db = 20 * np.log10(mag[idx].max(axis=1) + 1e-7) + tilt
                h = np.clip((db + 60) / 60 * VIS_H, 0, VIS_H).astype(int)
                wave = self.oscilloscope(ring)
                self.send(b"V " + digits(h) + b" " + digits(wave) + b"\n")
                if time.time() - self.fs_at < 3:
                    # Vollbild-Visualisierung: feinere Wellenform und mehr Baender (Werte 0..62)
                    w = self.oscilloscope(ring, FS_PTS, FS_STEP, FS_MAX)
                    db = 20 * np.log10(mag[fs_idx].max(axis=1) + 1e-7) + fs_tilt
                    b = np.clip((db + 60) / 60 * FS_MAX, 0, FS_MAX).astype(int)
                    self.send(b"F " + digits(w) + b" " + digits(b) + b"\n")
        finally:
            src.close()

    @staticmethod
    def oscilloscope(ring, pts=WAVE_PTS, step=WAVE_STEP, top=VIS_H - 1):
        """pts Punkte (0..top) der juengsten Wellenform, ab einem steigenden Nulldurchgang,
        damit das Bild steht statt zu wackeln."""
        span = pts * step
        seg = ring[-(span + RATE // 100):]  # 10 ms Spielraum fuer die Triggersuche
        search = seg[: len(seg) - span]
        cross = np.where((search[:-1] < 0) & (search[1:] >= 0))[0]
        start = int(cross[-1]) + 1 if len(cross) else len(search)
        w = seg[start:start + span].reshape(pts, step).mean(axis=1) / 32768
        y = top / 2 - np.clip(w * 1.6, -1, 1) * top / 2
        return np.round(y).astype(int)

    # ---------- Songtexte (lrclib.net, zeitgestempelt) ----------
    @staticmethod
    def http_json(url):
        import json

        req = urllib.request.Request(url, headers={"User-Agent": "CYDamp-Bridge/1.0 (CYD Winamp-Fernbedienung)"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.load(r)
        except Exception:
            return None

    @staticmethod
    def parse_lrc(text):
        out = []
        for line in (text or "").splitlines():
            stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", line)
            words = re.sub(r"\[[^\]]*\]", "", line).strip()
            for m, s in stamps:
                out.append((int(m) * 60 + float(s), words))
        return sorted(out)

    def fetch_lyrics(self, artist, title, album, secs):
        key = (artist.lower(), title.lower())
        if key in self.lyrics_cache:
            return self.lyrics_cache[key]
        q = dict(artist_name=artist, track_name=title)
        if album:
            q["album_name"] = album
        if secs:
            q["duration"] = str(secs)
        d = self.http_json("https://lrclib.net/api/get?" + urllib.parse.urlencode(q))
        synced = d.get("syncedLyrics") if isinstance(d, dict) else None
        if not synced:
            # ungenauer Treffer ueber die Suche (z.B. anderes Album oder abweichende Laenge)
            res = self.http_json("https://lrclib.net/api/search?" + urllib.parse.urlencode(dict(artist_name=artist, track_name=title)))
            for r in res or []:
                if r.get("syncedLyrics") and (not secs or abs((r.get("duration") or secs) - secs) < 8):
                    synced = r["syncedLyrics"]
                    break
        lines = self.parse_lrc(synced)
        self.lyrics_cache[key] = lines
        print("Songtext:", "%d Zeilen" % len(lines) if lines else "keiner gefunden", "-", artist, "-", title)
        return lines

    def lyrics_loop(self):
        """Schickt dem CYD die aktuelle Zeile samt Vor- und Nachzeile, sobald sie wechselt."""
        track, shown = None, None
        est, last = 0.0, time.time()  # eigene, gleichmaessig laufende Abspielposition
        while self.alive:
            artist, title, album, secs, pos, status, at = self.np
            t = time.time()
            if status == "Playing":
                est += t - last
            last = t
            # Firefox meldet nur ganze Sekunden: "77" heisst, die echte Position liegt in [77, 78).
            # Nur korrigieren, wenn die eigene Uhr diesen Bereich verlaesst, sonst springt der Text zurueck.
            lo = pos + (t - at if status == "Playing" else 0)
            if est < lo - 1.5 or est > lo + 2.5:
                est = lo + 0.5  # Sprung (Vorspulen, neuer Titel)
            else:
                est = min(max(est, lo), lo + 1.0)
            want = self.config["lyrics"]
            if (artist, title, want) != track:
                track, shown = (artist, title, want), None
                self.lyrics = []
                self.send(b"L\n")  # alten Text weg
                if title and want:
                    t = (artist, title, album, secs)

                    def load(t=t):
                        lines = self.fetch_lyrics(*t)
                        if (self.np[0], self.np[1]) == (t[0], t[1]):  # Titel inzwischen gewechselt?
                            self.lyrics = lines

                    threading.Thread(target=load, daemon=True).start()
            lines = self.lyrics
            if lines and track[:2] == (self.np[0], self.np[1]):
                now = est + 0.3  # knapp vorweg wirkt synchroner
                i = max((k for k, (ts, _) in enumerate(lines) if ts <= now), default=-1)
                if i != shown:
                    shown = i
                    get = lambda k: self.clean(lines[k][1], 90) if 0 <= k < len(lines) else ""
                    self.send(("L\t%s\t%s\t%s\n" % (get(i - 1), get(i), get(i + 1))).encode("cp437", "replace"))
            time.sleep(0.1)

    # ---------- Wetter (wttr.in, ohne Account; Ort per IP oder --wetter-ort) ----------
    def weather_loop(self):
        while self.alive:
            loc = urllib.parse.quote(self.weather_loc)
            d = self.http_json("https://wttr.in/%s?format=j1&lang=de" % loc)
            try:
                c = d["current_condition"][0]
                desc = (c.get("lang_de") or c["weatherDesc"])[0]["value"]
                day = d["weather"][0]
                place = d["nearest_area"][0]["areaName"][0]["value"]
                f = [c["temp_C"], c["weatherCode"], self.clean(desc, 30), day["mintempC"], day["maxtempC"], self.clean(place, 30)]
                self.weather_line = ("E\t" + "\t".join(f) + "\n").encode("cp437", "replace")
                self.send(self.weather_line)
                self.weather_text = "%s, %s °C, %s" % (place, c["temp_C"], desc)
                print("Wetter: %s, %s Grad, %s" % (place, c["temp_C"], desc))
                wait = 20 * 60
            except (TypeError, KeyError, IndexError):
                print("Wetter: keine Daten", file=sys.stderr)
                self.weather_text = "keine Daten"
                wait = 5 * 60
            self.weather_wake.wait(wait)  # neuer Ort aus der App: sofort neu holen
            self.weather_wake.clear()

    # ---------- Steam-Spiel: Vollbild am CYD ----------
    def game_loop(self):
        """Alle 3 s nachsehen, ob ein Steam-Spiel laeuft; bei Wechsel "D <n>" + JPEG bzw. "D 0" schicken."""
        while self.alive:
            try:
                aid = steamgame.running_appid() if self.config.get("steam", True) else 0
                if aid != self.game[0]:
                    jpg, name = None, ""
                    if aid:
                        name = steamgame.game_name(aid) or "App %d" % aid
                        img = steamgame.build_image(aid)
                        jpg = steamgame.to_jpeg(img) if img is not None else None
                        print("Steam-Spiel: %s (%d), Bild: %s" % (name, aid, "%d Bytes" % len(jpg) if jpg else "keins"))
                    elif self.game[0]:
                        print("Steam-Spiel beendet")
                    self.game = (aid, name, jpg)
                    self.game_resend.set()
                if self.game_resend.is_set():
                    self.game_resend.clear()
                    jpg = self.game[2]
                    self.send(b"D %d\n" % len(jpg) + jpg if jpg else b"D 0\n")
            except Exception as e:  # z.B. CDN nicht erreichbar - der Rest der Bridge laeuft weiter
                print("Steam-Fehler:", e, file=sys.stderr)
            self.game_resend.wait(3)

    # ---------- Steuer-Socket fuer die Companion-App ----------
    def apply_config(self, changes):
        """Einstellungen der Bridge aendern, speichern und sofort anwenden."""
        changes = dict((k, v) for k, v in changes.items() if k in CONFIG_DEFAULTS)
        self.config.update(changes)
        save_config(self.config)
        if "player" in changes:
            self.player, self.chosen = self.config["player"], None
        if "weather_loc" in changes:
            self.weather_loc = self.config["weather_loc"]
            self.weather_wake.set()
        if "steam" in changes:
            self.game_resend.set()
        if "spotify_api" in changes:
            self.start_api(self.config["spotify_api"])
        self.poke.set()

    def start_api(self, on):
        """Spotify Web API (neu) starten, z.B. nach einer Anmeldung aus der App, oder abschalten."""
        api = spotify_api.SpotifyAPI()
        if not on:
            api.ok = False
        self.api = api
        print("Spotify Web API:", "angemeldet" if api.ok else "aus" if not on else "nicht angemeldet")
        if api.ok:  # alte Schleife endet von selbst, weil self.api jetzt ein anderes Objekt ist
            threading.Thread(target=api.poll_loop, args=(lambda: self.alive and self.api is api,), daemon=True).start()

    def state(self):
        names, data = self.watch.snapshot()
        f = PlayerWatch.fields_now(data[self.current], time.time()) if self.current in data else None
        if self.current == API_PLAYER:
            a = self.api_info() or dict()
            track = dict(status=a.get("status", "Stopped"), artist=a.get("artist", ""), title=a.get("title", ""))
        else:
            track = dict(status=f[0], artist=f[1].strip(), title=f[2].strip()) if f else dict(status="Stopped", artist="", title="")
        return dict(
            connected=self.alive, port=self.port, player=self.friendly(self.current) if self.current else "",
            players=[self.friendly(p) for p in self.players], track=track, volume=self.vol,
            cyd=self.cyd_cfg, cyd_age=round(time.time() - self.cyd_cfg_at, 1) if self.cyd_cfg_at else None,
            config=public_config(self.config), link="wlan" if self.wlan else "usb", api_logged_in=bool(self.api.tok and self.api.tok.get("refresh_token")),
            api_active=self.api.ok, weather=self.weather_text, game=self.game[1],
        )

    def handle_ctl(self, req):
        op = req.get("op")
        if op == "state":
            return self.state()
        if op == "cyd":  # Zeile an den CYD, danach Einstellungen frisch abfragen
            line = str(req.get("line", "")).replace("\n", " ").strip()
            if line:
                self.send(line.encode("cp437", "replace") + b"\n", force=True)
                self.cfg_ask_at = time.time() - self.cfg_poll + 0.4
            return dict(ok=True)
        if op == "media":
            cmd = str(req.get("cmd", ""))
            if cmd in ("play", "playpause", "stop", "next", "prev"):
                self.command(cmd)
                return dict(ok=True)
            return dict(error="unbekannt: " + cmd)
        if op == "config":
            self.apply_config(req.get("set") or dict())
            return dict(ok=True, config=public_config(self.config))
        if op == "wlan_scan":  # WLANs in Reichweite des CYD (dauert ein paar Sekunden)
            asked = time.time()
            self.send(b"R\n", force=True)
            while time.time() - asked < 10 and self.wifi_scan[1] < asked:
                time.sleep(0.1)
            line, at = self.wifi_scan
            if at < asked:
                return dict(error="keine Antwort vom CYD (Firmware zu alt?)")
            nets = dict()
            for f in line.split("\t")[1:]:
                if f == "err=bt":
                    return dict(error="Bluetooth-Ausgabe läuft am CYD - WLAN-Suche geht dann nicht")
                rssi, enc, ssid = (f.split(",", 2) + ["", ""])[:3]
                if ssid and rssi.lstrip("-").isdigit() and (ssid not in nets or int(rssi) > nets[ssid][0]):
                    nets[ssid] = (int(rssi), enc == "1")
            return dict(ok=True, networks=sorted(([k, v[0], v[1]] for k, v in nets.items()), key=lambda n: -n[1]))
        if op == "wlan":  # WLAN des CYD einrichten (set=True: ssid, password) oder vergessen
            if self.wlan:
                return dict(error="WLAN laesst sich nur per USB einrichten")
            if not self.cyd_is_cydamp():
                return dict(error="am USB haengt kein CYDamp (%s)" % (self.cyd_app or "unbekannte Firmware"))
            if not req.get("set"):
                self.send(b"J\n", force=True)
                self.apply_config(dict(wlan_id="", wlan_key=""))
                return dict(ok=True)
            ssid, pw = str(req.get("ssid", "")), str(req.get("password", ""))
            if not ssid or any(c in ssid + pw for c in "\t\r\n"):
                return dict(error="ungueltiger WLAN-Name oder Passwort")
            key = self.config.get("wlan_key") or secrets.token_hex(16)
            self.apply_config(dict(wlan_key=key, wlan_id=""))
            self.wlan_pending = True
            self.send(("J\t%s\t%s\t%s\n" % (ssid, pw, key)).encode("utf-8"), force=True)
            self.cfg_ask_at = time.time() - self.cfg_poll + 1.5
            return dict(ok=True)
        if op == "screenshot":
            if self.scr_path:
                return dict(error="Screenshot laeuft schon")
            self.scr_path, self.scr_started = str(req.get("path")), time.time()
            self.send(b"S\n", force=True)
            return dict(ok=True)
        return dict(error="unbekannte Anfrage")

    def stop(self):
        """Von aussen beenden (App: CYD abgezogen, Port fuers Flashen freigeben, Beenden)."""
        self.alive = False
        self.poke.set()

    def run(self, ctl=True):
        """Laeuft, bis der CYD weg ist oder stop() kommt. ctl=False: den Steuer-Socket stellt die App."""
        reader = threading.Thread(target=self.reader, daemon=True)
        reader.start()
        threading.Thread(target=self.watch.follow, args=(lambda: self.alive,), daemon=True).start()
        threading.Thread(target=self.volume_watch, daemon=True).start()
        threading.Thread(target=self.vis_loop, daemon=True).start()
        threading.Thread(target=self.lyrics_loop, daemon=True).start()
        threading.Thread(target=self.weather_loop, daemon=True).start()
        threading.Thread(target=self.game_loop, daemon=True).start()
        if ctl:
            threading.Thread(target=ctl_server, args=(self.handle_ctl, lambda: self.alive), daemon=True).start()
        if self.api.ok:
            api = self.api
            threading.Thread(target=api.poll_loop, args=(lambda: self.alive and self.api is api,), daemon=True).start()
        try:
            self.status_loop()
        except KeyboardInterrupt:
            pass
        finally:  # auch bei einem Fehler alle Nebenlaeufe beenden, sonst laufen sie neben der naechsten Verbindung weiter
            self.alive = False
            self.weather_wake.set()
            self.watch.stop()
            if self.vol_proc:
                self.vol_proc.kill()
            reader.join(2)  # liest mit 0,2 s Zeitlimit: erst fertig lesen lassen, dann den Port schliessen
            with self.lock:
                self.ser.close()


def ctl_server(handle, alive):
    """Steuer-Socket: je Verbindung eine JSON-Zeile hin, eine zurueck. Nutzen Bridge (allein) und App."""
    srv, cleanup = cydplat.ctl_listen()
    srv.settimeout(1)
    while alive():
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        with conn:
            conn.settimeout(2)
            try:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                resp = handle(json.loads(data or b"{}"))
            except Exception as e:  # eine kaputte Anfrage darf die Bridge nicht stoppen
                resp = dict(error=str(e))
            try:
                conn.sendall(json.dumps(resp).encode() + b"\n")
            except OSError:
                pass
    srv.close()
    cleanup()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="COM3" if IS_WIN else "/dev/ttyUSB0")
    ap.add_argument("--player", help="playerctl -p Wert (Default aus config.json: spotify, sonst irgendeiner)")
    ap.add_argument("--wetter-ort", help="Ort fuers Wetter, z.B. Berlin (Default aus config.json, sonst per IP)")
    ap.add_argument("--spotify-login", metavar="CLIENT_ID",
                    help="einmalig bei der Spotify Web API anmelden (braucht Premium); zeigt dann auch Wiedergabe auf anderen Geraeten")
    ap.add_argument("--ohne-spotify-api", action="store_true",
                    help="Spotify Web API nicht nutzen, auch wenn eine Anmeldung gespeichert ist (nur MPRIS)")
    a = ap.parse_args()
    if a.spotify_login:
        spotify_api.login(a.spotify_login)
        return
    if not IS_WIN and not shutil.which("playerctl"):
        sys.exit("playerctl fehlt:  sudo pacman -S playerctl")
    sys.stdout.reconfigure(line_buffering=True)
    cfg = load_config()
    if a.player is not None:  # Kommandozeile gilt nur fuer diesen Lauf, config.json bleibt
        cfg["player"] = a.player
    if a.wetter_ort is not None:
        cfg["weather_loc"] = a.wetter_ort
    print("CYDamp-Bridge auf", a.port, "- Player:", cfg["player"], "(Strg+C beendet)")
    Bridge(a.port, cfg, use_api=not a.ohne_spotify_api).run()


if __name__ == "__main__":
    main()
