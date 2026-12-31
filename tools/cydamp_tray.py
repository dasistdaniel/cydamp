#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "PySide6", "pyserial", "numpy", "pillow", "resvg-py",
#   "winrt-runtime; sys_platform == 'win32'",
#   "winrt-Windows.Foundation; sys_platform == 'win32'",
#   "winrt-Windows.Foundation.Collections; sys_platform == 'win32'",
#   "winrt-Windows.Media; sys_platform == 'win32'",
#   "winrt-Windows.Media.Control; sys_platform == 'win32'",
#   "winrt-Windows.Storage.Streams; sys_platform == 'win32'",
#   "pycaw; sys_platform == 'win32'", "comtypes; sys_platform == 'win32'",
#   "PyAudioWPatch; sys_platform == 'win32'",
# ]
# ///
"""CYDamp Companion: Tray-Symbol, Einstellungsfenster und die Bridge zum CYD in einem Programm.

Start:  uv run --script tools/cydamp_tray.py [--show | --sim]   (--sim: Live-Bildschirm)
        Windows ohne Konsolenfenster: uvw run --script tools/cydamp_tray.py  (oder tools/cydamp_windows.cmd)
Sucht den CYD (CH340-Port, unter Windows dessen COM-Port; meldet sich dort keine CYDamp-Firmware, per WLAN), verbindet die Bridge, sobald er eingesteckt wird, und
stellt den Steuer-Socket bereit (fuer tools/screenshot.py und das Freigeben des Ports beim Flashen).
"""
import json
import os
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
                               QRadioButton, QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget)

TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS)
import cydplat  # noqa: E402  (Ordner, Steuer-Socket - Linux/Windows)
import numpy as np  # noqa: E402
import serial.tools.list_ports  # noqa: E402
import spotify_api  # noqa: E402  (nur Standardbibliothek; Anmeldung im Browser)
import spotify_bridge as bridge  # noqa: E402

AUTOSTART = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "autostart",
                         "cydamp-tray.desktop")  # Linux; Windows: Registry (autostart_on/autostart_set)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LOG_FILE = os.path.join(cydplat.CACHE_DIR, "app.log")
CH340 = (0x1A86, 0x7523)  # USB-Seriell-Chip des CYD
HOST = None  # BridgeHost dieser App; ctl() fragt ihn direkt statt ueber den Socket
INSTANCE = "cydamp-tray"  # nur eine App gleichzeitig: ein zweiter Start holt das Fenster nach vorn
VIS_MODES = ["Spektrum", "Oszilloskop", "Aus"]
VIEWS = ["Playlist", "Cover + Infos"]
PLAYER_PREFS = [("Spotify zuerst, sonst der spielende", "spotify,%any"),
                ("Immer der spielende Player", "%any"),
                ("Firefox zuerst, sonst der spielende", "firefox,%any")]
STATUS_DE = dict(Playing="spielt", Paused="pausiert", Stopped="gestoppt")


def autostart_cmd():
    """Startbefehl fuer den Autostart: uv mit vollem Pfad (Autostart kennt den PATH der Shell evtl. nicht);
    unter Windows uvw, das startet ohne Konsolenfenster."""
    script = os.path.join(TOOLS, "cydamp_tray.py")
    if cydplat.IS_WIN:
        uvw = bridge.shutil.which("uvw") or bridge.shutil.which("uv") or "uvw"
        return '"%s" run --script "%s"' % (uvw, script)
    return "%s run --script %s" % (bridge.shutil.which("uv") or "uv", script)


def autostart_on():
    if cydplat.IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, "CYDamp")
            return True
        except OSError:
            return False
    return os.path.exists(AUTOSTART)


def autostart_set(on):
    if cydplat.IS_WIN:  # HKCU\...\Run: startet beim Anmelden, nur fuer diesen Benutzer
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, "CYDamp", 0, winreg.REG_SZ, autostart_cmd())
            else:
                try:
                    winreg.DeleteValue(k, "CYDamp")
                except FileNotFoundError:
                    pass
        return
    if on:
        os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
        with open(AUTOSTART, "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=CYDamp\nComment=CYDamp Companion (Tray)\n"
                    "Exec=%s\nIcon=audio-card\nX-GNOME-Autostart-enabled=true\n" % autostart_cmd())
    elif os.path.exists(AUTOSTART):
        os.remove(AUTOSTART)


def current_ssid():
    """Name des WLANs, in dem der PC gerade ist (zum Vorbelegen), sonst ""."""
    import subprocess
    try:
        if cydplat.IS_WIN:
            out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=3,
                                 creationflags=0x08000000).stdout  # CREATE_NO_WINDOW
            for ln in out.splitlines():
                k, _, v = ln.partition(":")
                if k.strip() == "SSID":
                    return v.strip()
        else:
            out = subprocess.run(["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"], capture_output=True, text=True,
                                 timeout=3).stdout
            for ln in out.splitlines():
                if ln.startswith("yes:"):
                    return ln[4:].replace("\\:", ":")
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def dev_id(port):
    """Geraet hinter einem Port (ein Link wie /dev/serial/by-id/... zeigt auf /dev/ttyUSBn)."""
    return port if os.name == "nt" else os.path.realpath(port)


def find_port(skip=()):
    """Erster CH340-Port (unter Windows der COM-Port), der nicht in skip steht.
    skip: Geraete (dev_id), die sich nicht als CYDamp melden - z.B. ein zweiter CYD mit anderer Firmware. Eine
    udev-Regel mit festem Namen gibt es nicht mehr: alle CYDs haben denselben CH340 ohne Seriennummer, unterschieden
    werden sie an der Antwort auf "?" (BridgeHost.probe)."""
    for p in serial.tools.list_ports.comports():
        if (p.vid, p.pid) == CH340 and dev_id(p.device) not in skip:
            return p.device
    return None


class BridgeHost:
    """Haelt die Bridge am Laufen: wartet auf den CYD, verbindet, baut nach Abziehen oder Fehlern neu auf."""

    POLL_S = 2
    PROBE_S = 15  # so lange darf ein USB-Geraet fuer die erste #cfg-Antwort brauchen (fragt alle 5 s)

    def __init__(self):
        self.config = bridge.load_config()  # dasselbe Objekt nutzt jede Bridge-Verbindung
        self.bridge = None
        self.running = True
        self.released = False  # USB-Ports fuers Flashen freigegeben (WLAN bleibt erlaubt)
        self.foreign = set()  # USB-Geraete ohne CYDamp-Antwort (dev_id); vergessen beim Abziehen und nach "resume"
        self.status = "suche CYD ..."
        self.beacons = bridge.Beacons()  # CYDs im WLAN
        self.guess_at = 0.0
        threading.Thread(target=self.loop, daemon=True).start()
        threading.Thread(target=bridge.ctl_server, args=(self.handle, lambda: self.running), daemon=True).start()

    def loop(self):
        while self.running:
            if self.foreign:  # abgezogene Geraete vergessen
                self.foreign &= {dev_id(p.device) for p in serial.tools.list_ports.comports()}
            port = None if self.released else find_port(self.foreign)
            if not port and self.config.get("wlan_id") and self.config.get("wlan_key"):
                port = self.beacons.find(self.config["wlan_id"])  # nicht eingesteckt: im WLAN?
                if not port and time.time() - self.guess_at > 10:
                    self.guess_at = time.time()
                    port = self.beacons.guess(self.config["wlan_id"], self.config.get("wlan_ip", ""))
            if not port:
                wl = self.config.get("wlan_id")
                self.status = ("USB freigegeben (Flashen)" + (", CYD nicht im WLAN" if wl else "")) if self.released else (
                    "CYD nicht eingesteckt und nicht im WLAN" if wl else "CYD nicht eingesteckt")
                time.sleep(self.POLL_S)
                continue
            self.status = "verbinde mit %s ..." % port
            try:
                b = bridge.Bridge(port, self.config)
            except Exception as e:  # Port belegt, keine Rechte, gerade abgezogen ...
                self.status = "%s: %s" % (port, e)
                print("Verbindung fehlgeschlagen:", e, file=sys.stderr)
                time.sleep(3)
                continue
            self.bridge = b
            if (self.released and not b.wlan) or not self.running:
                b.stop()  # Freigabe kam waehrend des Verbindens
            self.status = "verbunden ueber " + ("WLAN (%s)" % port[5:].rsplit(":", 1)[0] if b.wlan else port)
            print("Bridge verbunden:", port)
            if not b.wlan:
                threading.Thread(target=self.probe, args=(b, dev_id(port)), daemon=True).start()
            try:
                b.run(ctl=False)
            except Exception:
                traceback.print_exc()  # nur diese Verbindung ist hin, die App laeuft weiter
            self.bridge = None
            self.status = "USB freigegeben (Flashen)" if self.released else "getrennt, suche CYD ..."
            print("Bridge getrennt")
            time.sleep(1)

    def probe(self, b, dev):
        """Meldet sich das USB-Geraet nicht als CYDamp (Antwort auf "?": "#id\tCYDamp\t<Version>"), etwa ein
        zweiter CYD mit anderer Firmware (CYDmirror, ...): merken und trennen. Die Suche geht dann mit anderen
        Ports bzw. dem WLAN weiter. Bis dahin uebernimmt die Bridge nichts von ihm (Bridge.cyd_is_cydamp)."""
        end = time.time() + self.PROBE_S
        while time.time() < end and b.alive and not b.cyd_app:
            time.sleep(0.3)
        if b.alive and b.cyd_app != "CYDamp":
            self.foreign.add(dev)
            print("Kein CYDamp an %s (%s) - wird uebersprungen"
                  % (dev, "meldet sich als " + b.cyd_app if b.cyd_app else "keine Antwort auf ?"), file=sys.stderr)
            b.stop()

    def stop_bridge(self, wait=5.0):
        b = self.bridge
        if b:
            b.stop()
        end = time.time() + wait
        while self.bridge is not None and time.time() < end:  # erst zurueck, wenn der Port zu ist
            time.sleep(0.1)

    def shutdown(self):
        self.running = False
        self.stop_bridge(3)

    def handle(self, req):
        op = req.get("op")
        b = self.bridge
        if op == "release":  # nur USB: eine WLAN-Verbindung haelt keinen Port und darf bleiben
            self.released = True
            if b and not b.wlan:
                self.stop_bridge()
            return dict(ok=self.bridge is None or self.bridge.wlan)
        if op == "resume":
            self.released = False
            self.foreign.clear()  # nach dem Flashen kann dort jetzt CYDamp laufen
            return dict(ok=True)
        if op == "simshot":  # Test/Fehlersuche: simuliertes Bild als PNG (zum Vergleich mit einem echten Screenshot)
            if not b:
                return dict(error="CYD nicht verbunden")
            from PIL import Image
            fb = sim_render(b)
            rgb = np.stack([(fb >> 11 & 31) * 255 // 31, (fb >> 5 & 63) * 255 // 63, (fb & 31) * 255 // 31], -1)
            Image.fromarray(rgb.astype(np.uint8)).save(str(req.get("path")))
            return dict(ok=True)
        if op == "restart":
            self.stop_bridge()
            return dict(ok=True)
        if op == "state":
            st = b.state() if b else dict(connected=False, cyd=dict(), config=bridge.public_config(self.config), track=dict(),
                                          api_logged_in=False, api_active=False, weather="")
            st.update(status=self.status, released=self.released, connected=b is not None and b.alive)
            return st
        if op == "config" and not b:  # ohne CYD nur speichern, gilt beim naechsten Verbinden
            self.config.update((k, v) for k, v in (req.get("set") or dict()).items() if k in bridge.CONFIG_DEFAULTS)
            bridge.save_config(self.config)
            return dict(ok=True, config=bridge.public_config(self.config))
        if not b:
            return dict(error="CYD nicht verbunden")
        return b.handle_ctl(req)


def ctl(req, timeout=1.5):
    """Eine Anfrage an die Bridge (in dieser App direkt, sonst ueber den Socket); None, wenn keine erreichbar."""
    if HOST:
        try:
            return HOST.handle(req)
        except Exception as e:
            return dict(error=str(e))
    return cydplat.ctl_request(req, timeout)


def make_icon(on):
    """Kleines Winamp-artiges Symbol: Equalizer-Balken, gruen wenn verbunden, grau wenn nicht."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(28, 28, 36))
    p.setPen(QColor(90, 90, 110))
    p.drawRoundedRect(2, 2, 60, 60, 12, 12)
    p.setPen(Qt.NoPen)
    for i, h in enumerate((26, 40, 18, 46, 32)):
        top, bottom = QColor(250, 210, 60) if on else QColor(150, 150, 150), QColor(40, 220, 80) if on else QColor(100, 100, 100)
        x = 9 + i * 10
        p.setBrush(bottom)
        p.drawRect(x, 54 - h, 7, h)
        p.setBrush(top)
        p.drawRect(x, 54 - h, 7, 5)
    p.end()
    return QIcon(pm)


_SIM = None
_SIM_LOCK = threading.Lock()


def sim_render(b):
    """Ein simuliertes CYD-Bild (RGB565) aus den Daten der Bridge b; der Renderer wird beim ersten Mal geladen."""
    global _SIM
    with _SIM_LOCK:
        if _SIM is None:
            import cydsim
            _SIM = cydsim.CydSim()
        return _SIM.render(b.cyd_cfg, b.mirror).copy()


SIM_PREFS = os.path.join(spotify_api.CONF_DIR, "sim.json")  # eigene Datei: die Bridge schreibt config.json ganz


def load_sim_prefs():
    try:
        with open(SIM_PREFS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return dict()


def save_sim_prefs(p):
    os.makedirs(os.path.dirname(SIM_PREFS), exist_ok=True)
    with open(SIM_PREFS + ".tmp", "w") as f:
        json.dump(p, f)
    os.replace(SIM_PREFS + ".tmp", SIM_PREFS)


class SimWindow(QWidget):
    """Live-Bildschirm: zeichnet nach, was der CYD zeigt (vereinfacht, ohne Vollbild-Effekte und Menues)."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("CYDamp - Bildschirm")
        self.setWindowIcon(make_icon(True))
        self.scale = 2
        self.img, self.msg, self.last = None, "", None
        self.setAttribute(Qt.WA_OpaquePaintEvent)  # malt jedes Mal die ganze Flaeche selbst
        self.setContextMenuPolicy(Qt.ActionsContextMenu)
        for s in (1, 2, 3):
            a = QAction("Größe %dx" % s, self)
            a.triggered.connect(lambda _=False, s=s: self.set_scale(s))
            self.addAction(a)
        sep = QAction(self)
        sep.setSeparator(True)
        self.addAction(sep)
        # Das CYD-Panel (TN, billige Gamma-Kurve) hellt dunkle Toene stark auf: dunkelgraue Flaechen, die im
        # Bildspeicher (und im Screenshot) deutlich zu sehen sind, verschwinden am Geraet fast. Zum Nachstellen:
        self.gamma = float(load_sim_prefs().get("gamma", 0.45))
        self.lut = None
        for g, name in ((1.0, "Farben: wie Screenshot (Bildspeicher)"), (0.6, "Farben: Display leicht"),
                        (0.45, "Farben: wie Display"), (0.35, "Farben: Display stark")):
            a = QAction(name, self)
            a.setCheckable(True)
            a.setChecked(abs(g - self.gamma) < 0.01)
            a.triggered.connect(lambda _=False, g=g: self.set_gamma(g))
            self.addAction(a)
        self.set_scale(2)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.frames, self.busy_s = 0, 0.0

    def set_gamma(self, g):
        self.gamma, self.lut, self.last = g, None, None
        for a in self.actions():
            if a.isCheckable():
                a.setChecked(a.text().startswith("Farben") and abs(g - dict(
                    [("Farben: wie Screenshot (Bildspeicher)", 1.0), ("Farben: Display leicht", 0.6),
                     ("Farben: wie Display", 0.45), ("Farben: Display stark", 0.35)]).get(a.text(), -1)) < 0.01)
        save_sim_prefs(dict(load_sim_prefs(), gamma=g))

    def to_rgb32(self, fb):
        """RGB565 -> 0xFFRRGGBB mit der gewaehlten Display-Kurve (Tabelle ueber alle 65536 Farben)."""
        if self.lut is None:
            v = np.arange(65536, dtype=np.uint32)
            r, g, b = (v >> 11 & 31) / 31.0, (v >> 5 & 63) / 63.0, (v & 31) / 31.0
            c = lambda x: np.round(255 * x ** self.gamma).astype(np.uint32)
            self.lut = 0xFF000000 | c(r) << 16 | c(g) << 8 | c(b)
        return self.lut[fb]

    def set_scale(self, s):
        self.scale = s
        self.setFixedSize(320 * s, 240 * s)

    def showEvent(self, e):
        self.timer.start(33)  # wie die Hauptschleife des CYD (~30 Bilder/s)
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        b = HOST.bridge if HOST else None
        if b:
            b.cfg_poll = bridge.CFG_POLL_S
        super().hideEvent(e)

    def tick(self):
        b = HOST.bridge if HOST else None
        if not b or not b.cyd_cfg:
            msg = (HOST.status if HOST else "") or "CYD nicht verbunden"
            if self.img is not None or msg != self.msg:
                self.img, self.msg, self.last = None, msg, None
                self.update()
            return
        b.cfg_poll = 1  # Ansicht/Standby am CYD schnell mitbekommen
        t = time.perf_counter()
        try:
            data = self.to_rgb32(sim_render(b)).tobytes()
        except Exception:
            traceback.print_exc()
            self.timer.stop()
            self.img, self.msg = None, "Simulation fehlgeschlagen (siehe Log)"
            self.update()
            return
        if data != self.last:  # unveraendertes Bild (z.B. Pause, Standby) nicht neu malen
            self.last = data
            self.img = QImage(data, 320, 240, 1280, QImage.Format_RGB32).copy()
            self.update()
        self.busy_s += time.perf_counter() - t
        self.frames += 1

    # ---- Maus = Finger: Klicks gehen als virtueller Touch an den CYD ("U x y" / "U") ----
    def touch(self, e, down):
        b = HOST.bridge if HOST else None
        if not b or self.img is None:
            return
        if down is None:  # loslassen
            b.send(b"U\n", force=True)
            b.cfg_ask_at = time.time() - b.cfg_poll + 0.3  # Ansicht kann sich geaendert haben
            return
        now = time.monotonic()
        if not down and now - self.move_at < 0.03:  # Ziehen: hoechstens ~30 Meldungen/s
            return
        self.move_at = now
        p = e.position()
        x = min(319, max(0, int(p.x() * 320 / self.width())))
        y = min(239, max(0, int(p.y() * 240 / self.height())))
        b.send(b"U %d %d\n" % (x, y), force=True)

    move_at = 0.0

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.touch(e, True)

    def mouseMoveEvent(self, e):  # kommt nur bei gedrueckter Taste (kein MouseTracking)
        if e.buttons() & Qt.LeftButton:
            self.touch(e, False)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.touch(e, None)

    def paintEvent(self, e):
        p = QPainter(self)
        if self.img is None:
            p.fillRect(self.rect(), Qt.black)
            p.setPen(QColor(0, 200, 0))
            p.drawText(self.rect(), Qt.AlignCenter, self.msg)
        else:
            p.drawImage(self.rect(), self.img)  # ohne Glaettung: scharfe Pixel wie am Display
        p.end()


class Signals(QObject):
    login_done = Signal(str)
    wifi_found = Signal(object)


class Settings(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setWindowTitle("CYDamp")
        self.setWindowIcon(make_icon(True))
        self.resize(460, 420)
        self.synced_cyd, self.synced_cfg = None, None
        self.sig = Signals()
        self.sig.login_done.connect(self.login_finished)
        self.sig.wifi_found.connect(self.wlan_scanned)
        tabs = QTabWidget()
        tabs.addTab(self.tab_display(), "Anzeige")
        tabs.addTab(self.tab_audio(), "Audio")
        tabs.addTab(self.tab_bridge(), "Bridge")
        tabs.addTab(self.tab_wlan(), "WLAN")
        tabs.addTab(self.tab_general(), "Allgemein")
        self.offline = QLabel()
        self.offline.setWordWrap(True)
        self.offline.setStyleSheet("color: #c80; font-weight: bold")
        lay = QVBoxLayout(self)
        lay.addWidget(self.offline)
        lay.addWidget(tabs)

    # ---------- Tabs ----------
    def tab_display(self):
        w = QWidget()
        f = QFormLayout(w)
        self.skin = QComboBox()
        self.skin.activated.connect(lambda i: self.cyd("K %d" % i))
        f.addRow("Skin:", self.skin)
        self.vis = QComboBox()
        self.vis.addItems(VIS_MODES)
        self.vis.activated.connect(lambda i: self.cyd("M %d" % i))
        f.addRow("Visualisierung:", self.vis)
        self.view = QComboBox()
        self.view.addItems(VIEWS)
        self.view.activated.connect(lambda i: self.cyd("W %d" % i))
        f.addRow("Unterer Bereich:", self.view)
        self.fx = QComboBox()
        self.fx.activated.connect(lambda i: self.cyd("M 3 %d" % i))
        self.fs_btn = QPushButton()
        self.fs_btn.clicked.connect(lambda: self.cyd("M 3"))
        row = QHBoxLayout()
        row.addWidget(self.fx, 1)
        row.addWidget(self.fs_btn)
        f.addRow("Vollbild-Effekt:", row)
        self.np_btn = QPushButton()
        self.np_btn.clicked.connect(lambda: self.cyd("N 0" if self.state_cyd().get("np") == "1" else "N 1"))
        f.addRow("Cover-Vollansicht:", self.np_btn)
        sb = QPushButton("Standby jetzt")
        sb.clicked.connect(lambda: self.cyd("Y 1"))
        f.addRow("Bildschirm:", sb)
        shot = QPushButton("Screenshot speichern ...")
        shot.clicked.connect(self.screenshot)
        f.addRow("", shot)
        live = QPushButton("Live-Bildschirm anzeigen")
        live.clicked.connect(lambda: self.app.show_sim())
        f.addRow("", live)
        return w

    def tab_audio(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        box = QGroupBox("Ausgabe bei lokaler Wiedergabe (ohne Bridge)")
        b = QVBoxLayout(box)
        self.out_int = QRadioButton("Eingebauter Lautsprecher")
        self.out_bt = QRadioButton("Bluetooth-Lautsprecher")
        self.out_grp = QButtonGroup(self)
        self.out_grp.addButton(self.out_int, 0)
        self.out_grp.addButton(self.out_bt, 1)
        self.out_grp.idClicked.connect(lambda i: self.cyd("B %d" % i))
        b.addWidget(self.out_int)
        b.addWidget(self.out_bt)
        self.bt_target = QLabel()
        b.addWidget(self.bt_target)
        forget = QPushButton("Anderen Lautsprecher suchen ...")
        forget.clicked.connect(self.bt_forget)
        b.addWidget(forget)
        hint = QLabel("Solange die Bridge verbunden ist, kommt der Ton vom PC. Die Einstellung gilt, sobald der CYD "
                      "allein spielt. Neue Lautsprecher koppelst du am CYD im Audio-Menü (EJECT gedrückt halten).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        b.addWidget(hint)
        lay.addWidget(box)
        lay.addStretch()
        return w

    def tab_bridge(self):
        w = QWidget()
        f = QFormLayout(w)
        self.player = QComboBox()
        self.player.setEditable(True)
        for label, val in PLAYER_PREFS:
            self.player.addItem(label, val)
        self.player.activated.connect(lambda i: self.config(player=self.player.itemData(i) or self.player.currentText()))
        self.player.lineEdit().editingFinished.connect(self.player_typed)
        f.addRow("Player:", self.player)
        self.weather = QLineEdit()
        self.weather.setPlaceholderText("leer = automatisch per IP")
        self.weather.editingFinished.connect(lambda: self.config(weather_loc=self.weather.text().strip()))
        f.addRow("Wetter-Ort:", self.weather)
        self.weather_now = QLabel()
        self.weather_now.setStyleSheet("color: gray")
        f.addRow("", self.weather_now)
        self.lyrics = QCheckBox("Songtexte anzeigen (lrclib.net)")
        self.lyrics.toggled.connect(lambda on: self.config(lyrics=on))
        f.addRow("", self.lyrics)
        self.steam = QCheckBox("Laufendes Steam-Spiel als Vollbild zeigen")
        self.steam.toggled.connect(lambda on: self.config(steam=on))
        f.addRow("", self.steam)
        box = QGroupBox("Spotify Web API")
        b = QVBoxLayout(box)
        self.api = QCheckBox("Nutzen (zeigt Wiedergabe auf anderen Geräten, z.B. Echo)")
        self.api.toggled.connect(lambda on: self.config(spotify_api=on))
        b.addWidget(self.api)
        self.api_state = QLabel()
        b.addWidget(self.api_state)
        self.login_btn = QPushButton("Bei Spotify anmelden ...")
        self.login_btn.clicked.connect(self.spotify_login)
        b.addWidget(self.login_btn)
        f.addRow(box)
        return w

    def tab_wlan(self):
        w = QWidget()
        f = QFormLayout(w)
        self.wl_state = QLabel("-")
        self.wl_state.setWordWrap(True)
        f.addRow("Zustand:", self.wl_state)
        self.wl_ssid = QComboBox()
        self.wl_ssid.setEditable(True)
        self.wl_ssid.lineEdit().setPlaceholderText("Name des WLANs (2,4 GHz)")
        self.wl_ssid.setEditText(current_ssid())
        self.wl_scan = QPushButton("Suchen")
        self.wl_scan.setToolTip("Der CYD sucht WLANs in seiner Reichweite (nur 2,4 GHz)")
        self.wl_scan.clicked.connect(self.wlan_scan)
        row = QHBoxLayout()
        row.addWidget(self.wl_ssid, 1)
        row.addWidget(self.wl_scan)
        f.addRow("WLAN:", row)
        self.wl_pass = QLineEdit()
        self.wl_pass.setEchoMode(QLineEdit.EchoMode.Password)
        f.addRow("Passwort:", self.wl_pass)
        self.wl_send = QPushButton("Auf den CYD übertragen")
        self.wl_send.clicked.connect(self.wlan_send)
        self.wl_forget = QPushButton("WLAN am CYD löschen")
        self.wl_forget.clicked.connect(self.wlan_forget)
        row = QHBoxLayout()
        row.addWidget(self.wl_send)
        row.addWidget(self.wl_forget)
        f.addRow("", row)
        hint = QLabel("Einrichten geht nur, solange der CYD per USB verbunden ist. Danach reicht ein USB-Netzteil: "
                      "die App findet den CYD im WLAN von selbst (PC und CYD im selben Netz). Das Passwort bleibt nur "
                      "auf dem CYD gespeichert. Bluetooth-Ausgabe am CYD und WLAN schließen sich aus: spielt der CYD "
                      "allein über Bluetooth, ist das WLAN bis zum nächsten Neustart aus.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        f.addRow(hint)
        return w

    def tab_general(self):
        w = QWidget()
        f = QFormLayout(w)
        self.st_conn, self.st_player, self.st_track, self.st_heap = QLabel(), QLabel(), QLabel(), QLabel()
        self.st_track.setWordWrap(True)
        f.addRow("Verbindung:", self.st_conn)
        f.addRow("Player:", self.st_player)
        f.addRow("Titel:", self.st_track)
        f.addRow("CYD-Speicher:", self.st_heap)
        restart = QPushButton("Bridge neu starten")
        restart.clicked.connect(lambda: ctl(dict(op="restart")))
        f.addRow("", restart)
        self.autostart = QCheckBox("Beim Anmelden starten")
        self.autostart.setChecked(autostart_on())
        self.autostart.toggled.connect(self.set_autostart)
        f.addRow("", self.autostart)
        return w

    # ---------- Aktionen ----------
    def state_cyd(self):
        return (self.app.state or dict()).get("cyd") or dict()

    def cyd(self, line):
        r = ctl(dict(op="cyd", line=line))
        if not r or r.get("error"):
            self.app.tray.showMessage("CYDamp", "CYD nicht verbunden - ist er eingesteckt?")
        QTimer.singleShot(700, self.app.refresh)

    def config(self, **kv):
        r = ctl(dict(op="config", set=kv))
        if not r or r.get("error"):
            QMessageBox.warning(self, "CYDamp", "Einstellung nicht gespeichert: " + (r or dict()).get("error", "?"))
        QTimer.singleShot(300, self.app.refresh)

    def player_typed(self):
        txt = self.player.currentText().strip()
        known = dict(PLAYER_PREFS)
        val = known.get(txt, txt)
        if val and val != ((self.app.state or dict()).get("config") or dict()).get("player"):
            self.config(player=val)

    def screenshot(self):
        path, _ = QFileDialog.getSaveFileName(self, "Screenshot speichern", os.path.expanduser("~/cydamp.png"), "PNG (*.png)")
        if path:
            r = ctl(dict(op="screenshot", path=path))
            if not r or r.get("error"):
                QMessageBox.warning(self, "CYDamp", (r or dict()).get("error", "Bridge läuft nicht"))

    def bt_forget(self):
        if QMessageBox.question(self, "CYDamp", "Gespeicherten Lautsprecher vergessen und neu suchen?\n"
                                "Der CYD startet dafür neu.") == QMessageBox.Yes:
            self.cyd("B -")

    def spotify_login(self):
        cid = ""
        try:
            with open(spotify_api.TOKEN_FILE) as f:
                cid = json.load(f).get("client_id", "")
        except (OSError, ValueError):
            pass
        cid, ok = QInputDialog.getText(self, "Spotify-Anmeldung", "Client-ID deiner Spotify-App\n"
                                       "(developer.spotify.com, Redirect-URI http://127.0.0.1:8888/callback):",
                                       text=cid)
        if not ok or not cid.strip():
            return
        self.login_btn.setEnabled(False)
        self.login_btn.setText("Warte auf Anmeldung im Browser ...")

        def run():
            try:
                spotify_api.login(cid.strip())
                self.sig.login_done.emit("")
            except SystemExit as e:
                self.sig.login_done.emit(str(e) or "abgebrochen")
            except Exception as e:  # Netz, Port 8888 belegt, ...
                self.sig.login_done.emit(str(e))

        threading.Thread(target=run, daemon=True).start()

    def login_finished(self, err):
        self.login_btn.setEnabled(True)
        self.login_btn.setText("Bei Spotify anmelden ...")
        if err:
            QMessageBox.warning(self, "CYDamp", "Spotify-Anmeldung fehlgeschlagen: " + err)
        else:
            self.config(spotify_api=True)  # Bridge liest die neue Anmeldung ein
            QMessageBox.information(self, "CYDamp", "Bei Spotify angemeldet.")

    def wlan_send(self):
        c = self.wl_ssid  # Listeneintrag (mit Empfangsbalken) oder selbst getippter Name
        picked = c.currentIndex() >= 0 and c.currentText() == c.itemText(c.currentIndex())
        ssid = c.currentData() if picked and c.currentData() else c.currentText().strip()
        pw = self.wl_pass.text()
        if not ssid:
            QMessageBox.warning(self, "CYDamp", "Bitte den Namen des WLANs eintragen.")
            return
        r = ctl(dict(op="wlan", set=True, ssid=ssid, password=pw), 5)
        if not r or r.get("error"):
            QMessageBox.warning(self, "CYDamp", "Nicht übertragen: " + (r or dict()).get("error", "CYD nicht verbunden"))
            return
        self.wl_pass.clear()
        self.wl_state.setText("übertragen, CYD verbindet sich ...")
        QTimer.singleShot(1500, self.app.refresh)

    def wlan_scan(self):
        self.wl_scan.setEnabled(False)
        self.wl_scan.setText("Suche ...")
        threading.Thread(target=lambda: self.sig.wifi_found.emit(ctl(dict(op="wlan_scan"), 15)), daemon=True).start()

    def wlan_scanned(self, r):
        self.wl_scan.setEnabled(True)
        self.wl_scan.setText("Suchen")
        if not r or r.get("error"):
            QMessageBox.warning(self, "CYDamp", "WLAN-Suche fehlgeschlagen: " + (r or dict()).get("error", "CYD nicht verbunden"))
            return
        nets = r.get("networks") or []
        if not nets:
            QMessageBox.information(self, "CYDamp", "Der CYD findet kein WLAN (er kann nur 2,4 GHz).")
            return
        typed = self.wl_ssid.currentText().strip()
        self.wl_ssid.clear()
        for ssid, rssi, enc in nets:  # nach Empfang sortiert, bestes zuerst
            bars = "▂▄▆█"[:max(1, min(4, (rssi + 100) // 12))]
            self.wl_ssid.addItem("%s   %s%s" % (ssid, bars, "" if enc else "  (offen)"), ssid)
        known = [n[0] for n in nets]
        self.wl_ssid.setCurrentIndex(known.index(typed) if typed in known else 0)
        self.wl_ssid.showPopup()

    def wlan_forget(self):
        r = ctl(dict(op="wlan", set=False), 5)
        if not r or r.get("error"):
            QMessageBox.warning(self, "CYDamp", "Nicht gelöscht: " + (r or dict()).get("error", "CYD nicht verbunden"))
        QTimer.singleShot(700, self.app.refresh)

    def set_autostart(self, on):
        autostart_set(on)

    # ---------- Anzeige aus dem Zustand der Bridge ----------
    def sync(self, st):
        online = bool(st and st.get("connected") and st.get("cyd"))
        if st is None:
            self.offline.setText("Bridge nicht erreichbar.")
        elif not st.get("connected"):
            self.offline.setText("CYD: " + st.get("status", "nicht verbunden"))
        elif not st.get("cyd"):
            self.offline.setText("Verbunden, warte auf Antwort vom CYD ... (ältere Firmware?)")
        self.offline.setVisible(not online)
        for wdg in (self.skin, self.vis, self.view, self.fx, self.fs_btn, self.np_btn, self.out_int, self.out_bt):
            wdg.setEnabled(online)
        st = st or dict()
        cyd, cfg = st.get("cyd") or dict(), st.get("config") or dict()
        if cyd and cyd != self.synced_cyd:
            self.synced_cyd = cyd
            self.fill(self.skin, cyd.get("skins", "").split("|"), cyd.get("skin"))
            self.fill(self.fx, cyd.get("fxs", "").split("|"), cyd.get("fx"))
            self.set_index(self.vis, cyd.get("vism"))
            self.set_index(self.view, cyd.get("view"))
            self.fs_btn.setText("Beenden" if cyd.get("fs") == "1" else "Anzeigen")
            self.np_btn.setText("Ausblenden" if cyd.get("np") == "1" else "Anzeigen")
            btn = self.out_bt if cyd.get("out") == "1" else self.out_int
            btn.setChecked(True)
            self.bt_target.setText("Lautsprecher: " + (cyd.get("bttgt") or "(noch keiner gekoppelt)"))
        if cfg and cfg != self.synced_cfg:
            self.synced_cfg = cfg
            for wdg in (self.player, self.weather, self.lyrics, self.steam, self.api):
                wdg.blockSignals(True)
            i = self.player.findData(cfg.get("player"))
            if i >= 0:
                self.player.setCurrentIndex(i)
            else:
                self.player.setEditText(cfg.get("player", ""))
            if not self.weather.hasFocus():
                self.weather.setText(cfg.get("weather_loc", ""))
            self.lyrics.setChecked(bool(cfg.get("lyrics")))
            self.steam.setChecked(cfg.get("steam", True) is not False)
            self.api.setChecked(bool(cfg.get("spotify_api")))
            for wdg in (self.player, self.weather, self.lyrics, self.steam, self.api):
                wdg.blockSignals(False)
        self.weather_now.setText(st.get("weather") or "")
        usb = online and st.get("link") == "usb"
        self.wl_send.setEnabled(usb)
        if self.wl_scan.text() == "Suchen":
            self.wl_scan.setEnabled(usb)
        self.wl_forget.setEnabled(usb)
        ws = cyd.get("wifi")
        if st.get("link") == "wlan":
            txt = "Verbunden über WLAN"
        elif ws is None:
            txt = "unbekannt (CYD nicht verbunden)" if not online else "Firmware ohne WLAN"
        else:
            txt = dict(zip("0123", ("nicht eingerichtet", "verbindet mit „%s“ ..." % cyd.get("wssid", ""),
                                    "im WLAN „%s“" % cyd.get("wssid", ""), "Bridge per WLAN"))).get(ws, ws)
        if cyd.get("ip"):
            txt += " – %s" % cyd["ip"]
        if cfg.get("wlan_id") and st.get("link") != "wlan":
            txt += "\nOhne USB verbindet sich die App per WLAN."
        self.wl_state.setText(txt)
        self.api_state.setText("Angemeldet" + (" und aktiv" if st.get("api_active") else " (abgeschaltet)")
                               if st.get("api_logged_in") else "Nicht angemeldet (braucht Spotify Premium)")
        self.st_conn.setText(st.get("status", "-").replace("ueber", "über"))
        self.st_player.setText(st.get("player") or "-")
        t = st.get("track") or dict()
        self.st_track.setText(" - ".join(x for x in (t.get("artist"), t.get("title")) if x) or "-")
        self.st_heap.setText("%d KB frei" % (int(cyd["heap"]) // 1024) if cyd.get("heap", "").isdigit() else "-")

    @staticmethod
    def fill(combo, items, cur):
        combo.blockSignals(True)
        if [combo.itemText(i) for i in range(combo.count())] != items:
            combo.clear()
            combo.addItems(items)
        Settings.set_index(combo, cur)
        combo.blockSignals(False)

    @staticmethod
    def set_index(combo, cur):
        if cur is not None and str(cur).lstrip("-").isdigit() and 0 <= int(cur) < combo.count():
            combo.blockSignals(True)
            combo.setCurrentIndex(int(cur))
            combo.blockSignals(False)


class App:
    def __init__(self, qapp):
        self.qapp = qapp
        self.state = None
        self.icons = dict((on, make_icon(on)) for on in (True, False))
        self.win = Settings(self)
        self.sim = None  # Live-Bildschirm, beim ersten Oeffnen angelegt
        self.tray = QSystemTrayIcon(self.icons[False])
        self.tray.setToolTip("CYDamp")
        menu = QMenu()
        self.head = QAction("CYDamp", menu)
        self.head.setEnabled(False)
        menu.addAction(self.head)
        menu.addSeparator()
        for label, cmd in (("Play / Pause", "playpause"), ("Nächster Titel", "next"), ("Vorheriger Titel", "prev")):
            a = menu.addAction(label)
            a.triggered.connect(lambda _=False, c=cmd: ctl(dict(op="media", cmd=c)))
        menu.addSeparator()
        menu.addAction("Vollbild-Visualisierung").triggered.connect(lambda: ctl(dict(op="cyd", line="M 3")))
        menu.addAction("Standby").triggered.connect(lambda: ctl(dict(op="cyd", line="Y 1")))
        menu.addSeparator()
        menu.addAction("Bildschirm anzeigen").triggered.connect(self.show_sim)
        menu.addAction("Einstellungen ...").triggered.connect(self.show_settings)
        menu.addAction("Beenden").triggered.connect(qapp.quit)
        self.menu = menu  # Referenz halten, sonst raeumt Python das Menue weg
        self.tray.setContextMenu(menu)
        self.click_timer = QTimer()
        self.click_timer.setSingleShot(True)
        self.click_timer.timeout.connect(self.single_click)
        self.tray.activated.connect(self.on_click)
        self.tray.show()
        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)
        self.refresh()

    def on_click(self, reason):
        # Einfachklick = Einstellungen auf/zu, Doppelklick = Live-Bildschirm. KDE meldet ueber StatusNotifierItem
        # keinen Doppelklick, nur zwei einzelne Klicks - darum selbst erkennen: Einfachklick erst nach der
        # Doppelklick-Zeit ausfuehren, ein zweiter Klick davor macht daraus einen Doppelklick.
        if reason == QSystemTrayIcon.DoubleClick:  # andere Systeme (z.B. Windows) melden ihn direkt
            self.click_timer.stop()
            self.show_sim()
        elif reason == QSystemTrayIcon.Trigger:
            if self.click_timer.isActive():
                self.click_timer.stop()
                self.show_sim()
            else:
                self.click_timer.start(QApplication.doubleClickInterval())

    def single_click(self):
        if self.win.isVisible():
            self.win.hide()
        else:
            self.show_settings()

    def show_sim(self):
        if self.sim is None:
            self.sim = SimWindow()
        self.sim.show()
        self.sim.raise_()
        self.sim.activateWindow()

    def show_settings(self):
        self.win.synced_cyd = self.win.synced_cfg = None  # beim Oeffnen alles frisch anzeigen
        self.win.show()  # erst zeigen: refresh fuellt nur ein sichtbares Fenster
        self.refresh()
        self.win.raise_()
        self.win.activateWindow()

    def refresh(self):
        st = ctl(dict(op="state"), timeout=1.0)
        self.state = st
        online = bool(st and st.get("connected") and st.get("cyd"))
        self.tray.setIcon(self.icons[online])
        if st is None:
            tip = "CYDamp: Bridge nicht erreichbar"
        elif not st.get("connected"):
            tip = "CYDamp: " + st.get("status", "nicht verbunden")
        else:
            t = st.get("track") or dict()
            song = " - ".join(x for x in (t.get("artist"), t.get("title")) if x)
            tip = "CYDamp: %s (%s)" % (song or "kein Titel", STATUS_DE.get(t.get("status"), t.get("status", "")))
        self.tray.setToolTip(tip)
        self.head.setText(tip[:70])
        if self.win.isVisible():
            self.win.sync(st)


def in_terminal():
    """Laeuft die App sichtbar in einem Terminal? Sonst (Autostart) gehen die Ausgaben ins Log.
    Windows: unter uvw haengt stdout am NUL-Geraet, und das meldet isatty() - deshalb fragen, ob es ueberhaupt
    eine Konsole gibt (im Windows Terminal gilt deren Fenster als unsichtbar, existiert aber)."""
    if not sys.stdout or not sys.stdout.isatty():
        return False
    if cydplat.IS_WIN:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    return True


def main():
    if cydplat.IS_WIN:
        # Eigene App-Kennung: sonst ordnet die Taskleiste die Fenster python.exe zu und zeigt dessen Symbol
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CYDamp.Tray")
        except (AttributeError, OSError):
            pass
    qapp = QApplication(sys.argv)
    qapp.setApplicationName("CYDamp")
    qapp.setWindowIcon(make_icon(True))
    qapp.setQuitOnLastWindowClosed(False)  # Fenster zu = weiter im Tray
    probe = QLocalSocket()
    probe.connectToServer(INSTANCE)
    if probe.waitForConnected(300):  # laeuft schon: dort das Fenster zeigen
        probe.write(b"sim" if "--sim" in sys.argv else b"show")
        probe.waitForBytesWritten(300)
        return
    QLocalServer.removeServer(INSTANCE)
    server = QLocalServer()
    server.listen(INSTANCE)
    if not in_terminal():  # Autostart: Ausgaben der Bridge in eine Logdatei
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        mode = "w" if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 1_000_000 else "a"
        sys.stdout = sys.stderr = open(LOG_FILE, mode, buffering=1, encoding="utf-8")
    else:
        sys.stdout.reconfigure(line_buffering=True)
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "CYDamp-App startet")
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("Kein System-Tray gefunden - zeige nur das Fenster.", file=sys.stderr)
    for tool in () if cydplat.IS_WIN else ("playerctl", "pactl", "parec"):
        if not bridge.shutil.which(tool):
            print("Fehlt:", tool, file=sys.stderr)
    global HOST
    HOST = BridgeHost()
    qapp.aboutToQuit.connect(HOST.shutdown)
    app = App(qapp)
    def second_start():  # zweiter Aufruf: "show" = Einstellungen, "sim" = Live-Bildschirm
        conn = server.nextPendingConnection()
        conn.waitForReadyRead(300)
        app.show_sim() if bytes(conn.readAll()) == b"sim" else app.show_settings()

    server.newConnection.connect(second_start)
    if "--show" in sys.argv:
        app.show_settings()
    if "--sim" in sys.argv:
        app.show_sim()
    sys.exit(qapp.exec())


if __name__ == "__main__":
    main()
