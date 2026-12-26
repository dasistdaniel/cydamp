"""CYDamp-Bildschirm-Simulation (vereinfacht): zeichnet nach, was der CYD im Fernsteuer-Modus zeigt.

Portierung der Zeichenfunktionen aus src/main.cpp mit denselben Koordinaten, den Schriften aus TFT_eSPI
(GLCD, Font 2, Font 7) und den Skin-Bildern aus src/skins_gen.h. Daten: was die Bridge dem CYD schickt
(Bridge.mirror) und seine Einstellungen (Antwort auf "Q"). Nicht simuliert: Vollbild-Effekte, Menues, Touch.
Nur numpy - das Fenster dazu baut die App (tools/cydamp_tray.py).
"""
import os
import re
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(ROOT, ".pio", "libdeps", "cyd", "TFT_eSPI", "Fonts")
SKINS_H = os.path.join(ROOT, "src", "skins_gen.h")
W, H = 320, 240


def RGB(r, g, b):
    return ((int(r) & 0xF8) << 8) | ((int(g) & 0xFC) << 3) | (int(b) >> 3)


BLACK, WHITE = 0x0000, 0xFFFF


def cdiv(a, b):
    """Ganzzahl-Division wie in C (schneidet ab statt abzurunden: -1 / 2 = 0)."""
    return int(a / b)

# ---- Layout (wie main.cpp) ----
PX, PY, PW, PH = 6, 16, 110, 44
VIS_X, VIS_Y, VIS_W, VIS_H, VIS_BARS = 11, 40, 100, 18, 25
TB_X, TB_Y, TB_W, TB_H = 122, 16, 192, 13
VOL_X, VOL_Y, VOL_W, BAL_X, BAL_W = 122, 50, 120, 252, 62
SEEK_X, SEEK_Y, SEEK_W, THUMB_W = 6, 66, 308, 28
PL_TOP, LIST_X, LIST_Y, LIST_W, LIST_H, ROW_H = 101, 6, 116, 294, 120, 10
ROWS = LIST_H // ROW_H
SB_X, SB_W = 302, 12
COVER_W = COVER_H = 112
WAVE_PTS = 50
B_PREV, B_PLAY, B_PAUSE, B_STOP, B_NEXT, B_EJECT, B_SHUF, B_REP = range(8)
BTNS = [(6, 78, 26, 18), (32, 78, 26, 18), (58, 78, 26, 18), (84, 78, 26, 18), (110, 78, 26, 18),
        (142, 80, 22, 14), (174, 80, 50, 14), (228, 80, 34, 14)]
SKIN_BTNS = [(7, 78, 23, 18), (33, 78, 23, 18), (59, 78, 23, 18), (85, 78, 23, 18), (112, 78, 22, 18),
             (142, 79, 22, 16), (182, 79, 47, 15), (228, 79, 28, 15)]  # Knopfbilder auf der Knopfleiste (main.cpp)
BTNROW_Y = 70
ST_STOP, ST_PLAY, ST_PAUSE = 0, 1, 2
NP_CS, NP_TX, NP_STRIP, NP_TIME_Y = 168, 186, 186, 146
LY_BOTTOM = NP_STRIP - 16
NP_BTN_Y = NP_STRIP + 10
NP_BTN_H = 240 - NP_BTN_Y - 3
NP_BTN_W = 102
SB_TIME_Y, SB_WDAY_Y, SB_DATE_Y, SB_WX_Y, WX_ICON_W = 76, 142, 164, 186, 40
WDAY = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]  # wie time.tm_wday
MONTH = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
         "November", "Dezember"]


# ---------------- Schriften aus TFT_eSPI ----------------
def _c_arrays(path):
    """Alle 'name[...] = { ... }' einer C-Datei als Liste der Zahlen bzw. Namen."""
    keep, stack = [], []  # Praeprozessor light: keine Defines gesetzt (#ifdef aus, #ifndef an), wie im CYD-Build
    for line in open(path, encoding="latin-1"):
        s = line.strip()
        if s.startswith("#ifdef"):
            stack.append(False)
        elif s.startswith("#ifndef"):
            stack.append(True)
        elif s.startswith("#else"):
            stack[-1] = not stack[-1]
        elif s.startswith("#endif"):
            stack.pop()
        elif all(stack):
            keep.append(line)
    src = re.sub(r"//[^\n]*", "", "".join(keep))
    out = dict()
    for m in re.finditer(r"(\w+)\s*\[[^\]]*\]\s*(?:PROGMEM\s*)?=\s*\{(.*?)\}", src, re.S):
        out[m.group(1)] = [t.strip() for t in m.group(2).split(",") if t.strip()]
    return out


class Fonts:
    def __init__(self):
        g = _c_arrays(os.path.join(FONT_DIR, "glcdfont.c"))
        self.glcd = [int(v, 0) for v in g["font"]]
        f2 = _c_arrays(os.path.join(FONT_DIR, "Font16.c"))
        self.w2 = [int(v, 0) for v in f2["widtbl_f16"]]
        self.c2 = [[int(v, 0) for v in f2[n]] for n in f2["chrtbl_f16"]]
        f7 = _c_arrays(os.path.join(FONT_DIR, "Font7srle.c"))
        self.w7 = [int(v, 0) for v in f7["widtbl_f7s"]]
        self.c7 = [[int(v, 0) for v in f7[n]] for n in f7["chrtbl_f7s"]]
        self.cache = dict()

    def height(self, font, size):
        return dict([(1, 8), (2, 16), (7, 48)])[font] * size

    def advance(self, font, c, size):
        if font == 1:
            return 6 * size
        if c < 32 or c > 127:
            return 0
        return (self.w2 if font == 2 else self.w7)[c - 32] * size

    def glyph(self, font, c, size):
        """Maske (Hoehe x Breite, bool) eines Zeichens in Groesse size."""
        key = (font, c, size)
        if key in self.cache:
            return self.cache[key]
        if font == 1:
            m = np.zeros((8, 6), bool)
            for i in range(5):
                col = self.glcd[c * 5 + i]
                for j in range(8):
                    m[j, i] = bool(col >> j & 1)
        elif c < 32 or c > 127:
            m = np.zeros((self.height(font, 1), 0), bool)
        elif font == 2:
            w = self.w2[c - 32]
            bpr = (w + 6) // 8
            data = self.c2[c - 32]
            m = np.zeros((16, max(w, bpr * 8)), bool)
            for r in range(16):
                for k in range(bpr):
                    b = data[r * bpr + k] if r * bpr + k < len(data) else 0
                    for bit in range(8):
                        m[r, k * 8 + bit] = bool(b >> (7 - bit) & 1)
            m = m[:, :w]
        else:  # Font 7: RLE, Bit 7 = Vordergrund, Lauflaenge (Wert & 0x7F) + 1
            w = self.w7[c - 32]
            flat = []
            for b in self.c7[c - 32]:
                flat += [bool(b & 0x80)] * ((b & 0x7F) + 1)
            flat = (flat + [False] * (48 * w))[:48 * w]
            m = np.array(flat, bool).reshape(48, w) if w else np.zeros((48, 0), bool)
        if size > 1:
            m = np.kron(m, np.ones((size, size), bool)).astype(bool)
        self.cache[key] = m
        return m


# ---------------- Skins aus src/skins_gen.h ----------------
IMG_FIELDS = (["title", "plTitle", "lcdTex"] + ["btn%d" % i for i in range(6)] + ["btnDown%d" % i for i in range(6)]
              + ["dig%d" % i for i in range(11)] + ["play", "pause", "stop", "stereoOn", "stereoOff", "monoOn",
              "monoOff", "posBg", "posThumb", "posThumbD"] + ["vol%d" % i for i in range(28)] + ["volThumb", "volThumbD"]
              + ["bal%d" % i for i in range(28)] + ["balThumb", "balThumbD"] + ["shuf%d" % i for i in range(4)]
              + ["rep%d" % i for i in range(4)] + ["sbThumb", "btnRow"])
K_FACE, K_FACE_HI, K_FACE_LO, K_LABEL, K_LCD_BG, K_LCD_TEXT, K_LCD_DIM, K_PL_TEXT, K_PL_CUR, K_PL_BG, K_PL_SEL, K_PL_LAB = range(12)


class Skin:
    pass


def load_skins():
    if not os.path.exists(SKINS_H):  # entsteht erst beim Firmware-Build (aus skins/*.wsz)
        return []
    src = open(SKINS_H, encoding="latin-1").read()
    arrays = dict()
    for m in re.finditer(r"static const uint16_t (\w+)\[\] PROGMEM = \{([^}]*)\}", src):
        # Bilder liegen byte-vertauscht vor (pushImage schickt die Bytes in Speicher-Reihenfolge ans Display)
        arrays[m.group(1)] = np.array([int(v, 16) for v in m.group(2).split(",") if v.strip()], np.uint16).byteswap()
    defs = dict()
    for m in re.finditer(r"static const Skin (\w+) = \{(.*?)\n\};", src, re.S):
        body = m.group(2)
        s = Skin()
        s.name = re.search(r'"([^"]*)"', body).group(1)
        lists = re.findall(r"\{((?:0x[0-9A-Fa-f]+,\s*)+0x[0-9A-Fa-f]+)\}", body)
        s.col = [int(v, 16) for v in lists[0].split(",")]
        s.vis = [int(v, 16) for v in lists[1].split(",")]
        imgs = re.findall(r"\{(\d+), (\d+), (\w+)\}", body)
        for field, (w, h, name) in zip(IMG_FIELDS, imgs):
            w, h = int(w), int(h)
            setattr(s, field, arrays[name].reshape(h, w) if name in arrays and w and h else None)
        defs[m.group(1)] = s
    order = re.search(r"SKINS\[\] = \{([^}]*)\}", src).group(1)
    return [defs[n.strip().lstrip("&")] for n in order.split(",") if n.strip().lstrip("&") in defs]


# ---------------- TFT-Nachbau auf einem numpy-Puffer ----------------
class Canvas:
    def __init__(self, fonts, w=W, h=H):
        self.fb = np.zeros((h, w), np.uint16)
        self.fonts = fonts
        self.font, self.size, self.fg, self.bg, self.datum, self.pad = 1, 1, WHITE, None, "TL", 0

    def fill(self, x, y, w, h, c):
        x0, y0, x1, y1 = max(0, x), max(0, y), min(self.fb.shape[1], x + w), min(self.fb.shape[0], y + h)
        if x1 > x0 and y1 > y0:
            self.fb[y0:y1, x0:x1] = c

    def hline(self, x, y, w, c):
        self.fill(x, y, w, 1, c)

    def vline(self, x, y, h, c):
        self.fill(x, y, 1, h, c)

    def pixel(self, x, y, c):
        self.fill(x, y, 1, 1, c)

    def rect(self, x, y, w, h, c):
        self.hline(x, y, w, c)
        self.hline(x, y + h - 1, w, c)
        self.vline(x, y, h, c)
        self.vline(x + w - 1, y, h, c)

    def push(self, x, y, img, mask=None):
        if img is None:
            return
        h, w = img.shape
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.fb.shape[1], x + w), min(self.fb.shape[0], y + h)
        if x1 <= x0 or y1 <= y0:
            return
        part = img[y0 - y:y1 - y, x0 - x:x1 - x]
        if mask is None:
            self.fb[y0:y1, x0:x1] = part
        else:
            mk = mask[y0 - y:y1 - y, x0 - x:x1 - x]
            self.fb[y0:y1, x0:x1][mk] = part[mk]

    def line(self, x0, y0, x1, y1, c):
        x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            self.pixel(x0, y0, c)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def tri(self, x0, y0, x1, y1, x2, y2, c):
        xs, ys = [x0, x1, x2], [y0, y1, y2]
        bx0, bx1, by0, by1 = min(xs), max(xs), min(ys), max(ys)
        yy, xx = np.mgrid[by0:by1 + 1, bx0:bx1 + 1]

        def edge(ax, ay, bx, by):
            return (bx - ax) * (yy - ay) - (by - ay) * (xx - ax)

        e0, e1, e2 = edge(x0, y0, x1, y1), edge(x1, y1, x2, y2), edge(x2, y2, x0, y0)
        inside = ((e0 >= 0) & (e1 >= 0) & (e2 >= 0)) | ((e0 <= 0) & (e1 <= 0) & (e2 <= 0))
        sub = np.zeros_like(inside, np.uint16)
        self.push(bx0, by0, sub + c, inside)

    def fcircle(self, x0, y0, r, c):  # wie TFT_eSPI::fillCircle
        x, dx, dy, p = 0, 1, r + r, -(r >> 1)
        self.hline(x0 - r, y0, dy + 1, c)
        while x < r:
            if p >= 0:
                self.hline(x0 - x, y0 + r, 2 * x + 1, c)
                self.hline(x0 - x, y0 - r, 2 * x + 1, c)
                dy -= 2
                p -= dy
                r -= 1
            dx += 2
            p += dx
            x += 1
            self.hline(x0 - r, y0 + x, 2 * r + 1, c)
            self.hline(x0 - r, y0 - x, 2 * r + 1, c)

    def circle(self, x0, y0, r, c, quad=None):
        x, y, err = r, 0, 1 - r
        while x >= y:
            for px, py in ((x, y), (y, x), (-y, x), (-x, y), (-x, -y), (-y, -x), (y, -x), (x, -y)):
                if quad is None or ((px >= 0) == quad[0] and (py >= 0) == quad[1]):
                    self.pixel(x0 + px, y0 + py, c)
            y += 1
            if err < 0:
                err += 2 * y + 1
            else:
                x -= 1
                err += 2 * (y - x) + 1

    def fround(self, x, y, w, h, r, c):
        self.fill(x + r, y, w - 2 * r, h, c)
        self.fill(x, y + r, w, h - 2 * r, c)
        for cx, cy in ((x + r, y + r), (x + w - r - 1, y + r), (x + r, y + h - r - 1), (x + w - r - 1, y + h - r - 1)):
            self.fcircle(cx, cy, r, c)

    def round(self, x, y, w, h, r, c):
        self.hline(x + r, y, w - 2 * r, c)
        self.hline(x + r, y + h - 1, w - 2 * r, c)
        self.vline(x, y + r, h - 2 * r, c)
        self.vline(x + w - 1, y + r, h - 2 * r, c)
        self.circle(x + r, y + r, r, c, (False, False))
        self.circle(x + w - r - 1, y + r, r, c, (True, False))
        self.circle(x + r, y + h - r - 1, r, c, (False, True))
        self.circle(x + w - r - 1, y + h - r - 1, r, c, (True, True))

    # ---- Text (Zeichen als CP437 wie am CYD) ----
    def color(self, fg, bg=None):
        self.fg, self.bg = fg, bg

    @staticmethod
    def codes(s):
        return s.encode("cp437", "replace") if isinstance(s, str) else bytes(s)

    def width(self, s):
        return sum(self.fonts.advance(self.font, c, self.size) for c in self.codes(s))

    def text(self, s, x, y):
        f, sz, codes = self.font, self.size, self.codes(s)
        w, h = self.width(codes), self.fonts.height(self.font, self.size)
        if self.datum[1] == "C":
            x -= w // 2
        elif self.datum[1] == "R":
            x -= w
        if self.datum[0] == "M":
            y -= h // 2
        if self.pad > w and self.bg is not None:
            extra = self.pad - w
            if self.datum[1] == "L":
                self.fill(x + w, y, extra, h, self.bg)
            elif self.datum[1] == "R":
                self.fill(x - extra, y, extra, h, self.bg)
            else:
                self.fill(x - extra // 2, y, extra // 2, h, self.bg)
                self.fill(x + w, y, extra - extra // 2, h, self.bg)
        key = (f, sz, codes, self.fg, self.bg)
        strip = self.fonts.cache.get(key)
        if strip is None:  # ganze Zeile einmal rendern; die meisten Texte bleiben von Bild zu Bild gleich
            img = np.full((h, max(w, 1)), self.bg if self.bg is not None else 0, np.uint16)
            mask = np.full(img.shape, self.bg is not None)
            cx = 0
            for c in codes:
                m = self.fonts.glyph(f, c, sz)
                gw = min(m.shape[1], img.shape[1] - cx)
                if gw > 0:
                    img[:m.shape[0], cx:cx + gw][m[:, :gw]] = self.fg
                    mask[:m.shape[0], cx:cx + gw] |= m[:, :gw]
                cx += self.fonts.advance(f, c, sz)
            strip = (img, mask)
            if len(self.fonts.cache) > 4000:
                self.fonts.cache.clear()
            self.fonts.cache[key] = strip
        if w:
            self.push(x, y, strip[0], None if self.bg is not None else strip[1])
        return w


# ---------------- Simulation ----------------
class CydSim:
    def __init__(self):
        self.fonts = Fonts()
        self.skins = load_skins()
        self.cv = Canvas(self.fonts)
        self.spr_vis = Canvas(self.fonts, VIS_W, VIS_H)
        self.spr_title = Canvas(self.fonts, TB_W - 4, 9)
        self.bars = [0.0] * VIS_BARS
        self.peaks = [0.0] * VIS_BARS
        self.hold = [0] * VIS_BARS
        self.hist, self.last_track, self.mirror_id = [], "", None
        self.scroll_src, self.scroll_text, self.scroll_off = None, "", 0
        self.scroll_top = 0
        self.S = None
        self.skin_idx = -1

    # ---- Farben wie builtinColors / selectSkin / setVisColors ----
    def select_skin(self, i):
        if i == self.skin_idx:
            return
        self.skin_idx = i
        self.S = S = self.skins[i - 1] if 1 <= i <= len(self.skins) else None
        c = self
        c.FACE, c.FACE_HI, c.FACE_LO = RGB(44, 44, 62), RGB(96, 96, 126), RGB(14, 14, 22)
        c.BTN, c.BTN_HI, c.BTN_LO, c.BTN_DN = RGB(168, 168, 188), RGB(230, 230, 242), RGB(80, 80, 100), RGB(130, 130, 150)
        c.ICON, c.TBAR, c.GOLD, c.GOLD_LT = RGB(28, 28, 38), RGB(26, 26, 44), RGB(214, 182, 90), RGB(248, 232, 168)
        c.LCD, c.LCD_DIM, c.LCD_BG, c.INFO_LAB = RGB(0, 232, 0), RGB(0, 66, 0), BLACK, RGB(0, 150, 0)
        c.PL_TXT, c.PL_CUR, c.PL_SEL, c.PL_BG = RGB(0, 255, 0), RGB(255, 255, 255), RGB(0, 0, 198), BLACK
        c.LABEL, c.TRACK = RGB(190, 190, 214), RGB(20, 20, 30)
        if S:
            k = S.col
            c.FACE, c.FACE_HI, c.FACE_LO, c.TRACK = k[K_FACE], k[K_FACE_HI], k[K_FACE_LO], k[K_FACE_LO]
            c.LABEL, c.LCD_BG, c.LCD, c.LCD_DIM = k[K_LABEL], k[K_LCD_BG], k[K_LCD_TEXT], k[K_LCD_DIM]
            c.PL_TXT, c.PL_CUR, c.PL_BG, c.PL_SEL, c.INFO_LAB = k[K_PL_TEXT], k[K_PL_CUR], k[K_PL_BG], k[K_PL_SEL], k[K_PL_LAB]
            c.OSC = S.vis[18:23]
            c.VIS_COL = [S.vis[2 + r * 16 // VIS_H] for r in range(VIS_H)]
            c.VIS_BG, c.VIS_GRID, c.VIS_PEAK = S.vis[0], S.vis[1], S.vis[23]
        else:
            c.OSC = [RGB(255, 255, 255), RGB(214, 214, 222), RGB(181, 189, 189), RGB(160, 170, 175), RGB(148, 156, 165)]
            c.VIS_COL = []
            for r in range(VIS_H):
                t = r / (VIS_H - 1)
                if t < 0.5:
                    u = t / 0.5
                    c.VIS_COL.append(RGB(239 + (214 - 239) * u, 49 + (206 - 49) * u, 16 * (1 - u)))
                else:
                    u = (t - 0.5) / 0.5
                    c.VIS_COL.append(RGB(214 + (24 - 214) * u, 206 + (148 - 206) * u, 8 * u))
            c.VIS_BG, c.VIS_GRID, c.VIS_PEAK = BLACK, RGB(20, 20, 20), RGB(150, 150, 150)

    # ---- Zustand aus den Daten der Bridge ----
    def update_state(self, cfg, mirror, now):
        if id(mirror) != self.mirror_id:  # neue Verbindung: der CYD leert seinen Verlauf auch (enterRemote)
            self.mirror_id, self.hist, self.last_track = id(mirror), [], ""
        self.cfg, self.m, self.now = cfg, mirror, now
        self.select_skin(int(cfg.get("skin", 0) or 0))
        t = mirror.get("t")
        self.pstate, self.pos, self.dur, self.volume, self.bal = ST_STOP, 0.0, 0.0, 60, 0
        self.shuffle, self.loop, self.title = False, 0, "Fernsteuerung aktiv - kein Player spielt"
        if t and len(t) >= 8:
            self.pstate = dict(Playing=ST_PLAY, Paused=ST_PAUSE).get(t[0], ST_STOP)
            num = lambda v, d=0.0: float(v) if re.fullmatch(r"-?\d+(\.\d+)?", v.strip() or "x") else d
            self.dur = num(t[4])
            self.pos = num(t[3]) + ((now - mirror["t_at"]) if self.pstate == ST_PLAY else 0)
            if self.dur > 0:
                self.pos = min(self.pos, self.dur)
            if t[5].strip().lstrip("-").isdigit() and int(t[5]) >= 0:
                self.volume = min(100, int(t[5]))
            self.bal = max(-100, min(100, int(num(t[8]))) if len(t) > 8 else 0)
            self.shuffle = t[6] == "1"
            self.loop = ["None", "Playlist", "Track"].index(t[7]) if t[7] in ("None", "Playlist", "Track") else 0
            track = (t[1] + " - " + t[2]) if t[1] and t[2] else (t[2] or t[1])
            if track and track != self.last_track:
                self.last_track = track
                self.hist = (self.hist + [track])[-100:]
                self.scroll_top = 10 ** 6  # ans Ende (wird gleich begrenzt)
            if track:
                self.title = "%d. %s" % (len(self.hist), track)
        self.repeat = self.loop != 0
        if cfg.get("sh") in ("0", "1"):  # was der CYD wirklich zeigt (meldet nicht jeder Player, dann gilt seins)
            self.shuffle, self.repeat = cfg["sh"] == "1", cfg.get("rp") == "1"
            self.loop = int(cfg.get("lp", self.loop) or 0)
        self.kv = mirror.get("i") or []
        p = mirror.get("p") or (-1, [])
        self.active, self.rows = p
        self.lyr = mirror.get("l")
        cov = mirror.get("cover")
        self.cover = np.frombuffer(cov, ">u2").astype(np.uint16).reshape(COVER_H, COVER_W) if cov else None
        self.plview = cfg.get("view") == "1"

    # ---- Zeichenhilfen wie main.cpp ----
    def bevel(self, x, y, w, h, hi, lo):
        cv = self.cv
        cv.hline(x, y, w, hi)
        cv.vline(x, y, h, hi)
        cv.hline(x, y + h - 1, w, lo)
        cv.vline(x + w - 1, y, h, lo)

    def recessed(self, x, y, w, h, fill):
        self.cv.fill(x, y, w, h, fill)
        self.bevel(x - 1, y - 1, w + 2, h + 2, self.FACE_LO, self.FACE_HI)

    def fill_lcd(self, x, y, w, h, cv=None, ox=None, oy=None):
        cv = cv or self.cv
        tex = self.S.lcdTex if self.S else None
        if tex is None:
            cv.fill(x, y, w, h, self.LCD_BG)
            return
        th, tw = tex.shape
        ox, oy = (x if ox is None else ox), (y if oy is None else oy)
        reps = np.tile(tex, (h // th + 2, w // tw + 2))
        cv.push(x, y, reps[oy % th:oy % th + h, ox % tw:ox % tw + w])

    def recessed_lcd(self, x, y, w, h):
        self.fill_lcd(x, y, w, h)
        self.bevel(x - 1, y - 1, w + 2, h + 2, self.FACE_LO, self.FACE_HI)

    def lcd_color(self, fg, cv=None):
        (cv or self.cv).color(fg, None if (self.S and self.S.lcdTex is not None) else self.LCD_BG)

    def title_bar(self, y, txt):
        cv, S = self.cv, self.S
        cv.font, cv.size, cv.datum = 1, 1, "TL"
        if S:
            if y == 0:
                cv.push(0, 0, S.title)
            else:
                cv.push(0, y, S.plTitle)
                tw = len(txt) * 6
                tx = (320 - tw) // 2
                cv.fill(tx - 4, y + 1, tw + 8, 10, self.FACE)
                cv.color(self.LABEL, self.FACE)
                cv.text(txt, tx, y + 2)
            return
        cv.fill(0, y, 320, 12, self.TBAR)
        tw = len(txt) * 6
        tx = (320 - tw) // 2
        for yy in range(y + 3, y + 9, 2):
            cv.hline(4, yy, tx - 10, self.GOLD)
            cv.hline(tx + tw + 6, yy, 300 - (tx + tw + 6), self.GOLD)
        cv.color(self.GOLD_LT, self.TBAR)
        cv.text(txt, tx, y + 2)
        for i in range(2):
            bx = 296 + i * 10
            cv.fill(bx, y + 2, 8, 8, self.BTN)
            self.bevel(bx, y + 2, 8, 8, self.BTN_HI, self.BTN_LO)
        cv.line(307, y + 4, 311, y + 8, self.ICON)
        cv.line(311, y + 4, 307, y + 8, self.ICON)
        cv.hline(298, y + 7, 4, self.ICON)

    def draw_button(self, i):
        cv, S = self.cv, self.S
        one = i == B_REP and self.loop == 2
        if S and S.btnRow is not None:  # wie echtes Winamp: Knopfbilder an ihren Original-Stellen
            x, y, w, h = SKIN_BTNS[i]
            if i < 6:
                im = getattr(S, "btn%d" % i)
            else:
                on = self.shuffle if i == B_SHUF else self.repeat
                im = getattr(S, ("shuf%d" if i == B_SHUF else "rep%d") % (2 if on else 0))
            cv.push(x, y, im)
            if one:
                cv.font, cv.size = 1, 1
                cv.color(self.LABEL)
                cv.text("1", x + w + 1, y + 4)
            return
        x, y, w, h = BTNS[i]
        if S:
            if i < 6:
                im = getattr(S, "btn%d" % i)
            else:
                on = self.shuffle if i == B_SHUF else self.repeat
                im = getattr(S, ("shuf%d" if i == B_SHUF else "rep%d") % (2 if on else 0))
            cv.fill(x - 1, y - 1, w + 2, h + 2, self.FACE)
            if im is None:
                return
            ix = x if i >= 6 else x + cdiv(w - im.shape[1], 2)
            iy = y + cdiv(h - im.shape[0], 2)
            cv.push(ix, iy, im)
            if one:
                cv.font, cv.size = 1, 1
                cv.color(self.LABEL, self.FACE)
                cv.text("1", ix + im.shape[1] + 1, iy + 4)
            return
        cv.fill(x, y, w, h, self.BTN)
        self.bevel(x, y, w, h, self.BTN_HI, self.BTN_LO)
        cv.rect(x - 1, y - 1, w + 2, h + 2, self.FACE_LO)
        cx, cy, c = x + w // 2, y + h // 2, self.ICON
        if i == B_PREV:
            cv.fill(cx - 6, cy - 4, 2, 9, c)
            cv.tri(cx - 4, cy, cx + 1, cy - 4, cx + 1, cy + 4, c)
            cv.tri(cx + 1, cy, cx + 6, cy - 4, cx + 6, cy + 4, c)
        elif i == B_PLAY:
            cv.tri(cx - 3, cy - 5, cx - 3, cy + 5, cx + 4, cy, c)
        elif i == B_PAUSE:
            cv.fill(cx - 4, cy - 4, 3, 9, c)
            cv.fill(cx + 1, cy - 4, 3, 9, c)
        elif i == B_STOP:
            cv.fill(cx - 4, cy - 4, 9, 9, c)
        elif i == B_NEXT:
            cv.tri(cx + 4, cy, cx - 1, cy - 4, cx - 1, cy + 4, c)
            cv.tri(cx - 1, cy, cx - 6, cy - 4, cx - 6, cy + 4, c)
            cv.fill(cx + 5, cy - 4, 2, 9, c)
        elif i == B_EJECT:
            cv.tri(cx - 5, cy + 1, cx + 5, cy + 1, cx, cy - 4, c)
            cv.fill(cx - 5, cy + 3, 11, 2, c)
        else:
            on = self.shuffle if i == B_SHUF else self.repeat
            cv.fill(x + 4, cy - 2, 4, 4, RGB(240, 200, 0) if one else self.LCD if on else self.LCD_DIM)
            cv.font, cv.size = 1, 1
            cv.color(c, self.BTN)
            cv.text("SHUF" if i == B_SHUF else "REP1" if one else "REP ", x + 12, cy - 3)

    def draw_skin(self):
        cv, S = self.cv, self.S
        cv.fb[:] = self.FACE
        self.bevel(0, 12, 320, PL_TOP - 12, self.FACE_HI, self.FACE_LO)
        self.title_bar(0, "WINAMP")
        self.recessed_lcd(PX, PY, PW, PH)
        self.recessed_lcd(TB_X, TB_Y, TB_W, TB_H)
        cv.font, cv.size, cv.datum = 1, 1, "TL"
        self.recessed_lcd(TB_X, 33, 20, 10)
        cv.color(self.LABEL, self.FACE)
        cv.text("kbps", TB_X + 24, 34)
        self.recessed_lcd(178, 33, 14, 10)
        cv.text("kHz", 196, 34)
        row = S is not None and S.btnRow is not None
        if row:
            cv.push(0, BTNROW_Y, S.btnRow)  # bringt das Logo des Skins mit
        for i in range(8):
            self.draw_button(i)
        if not row:
            cv.color(self.LABEL if S else self.GOLD, self.FACE)
            cv.text("CYDamp", 272, 84)
        self.title_bar(PL_TOP, "WINAMP PLAYLIST")
        cv.fill(0, PL_TOP + 12, 320, 240 - PL_TOP - 12, self.FACE)
        self.bevel(0, PL_TOP + 12, 320, 240 - PL_TOP - 12, self.FACE_HI, self.FACE_LO)
        self.recessed(LIST_X, LIST_Y, LIST_W, LIST_H, self.PL_BG)

    def draw_digit(self, x, y, d, on, off):
        segs = [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F]
        w, h, t, hh = 10, 17, 2, 8
        m = 0 if d < 0 else segs[d]
        f = self.cv.fill
        f(x + 1, y, w - 2, t, on if m & 1 else off)
        f(x + w - t, y + 1, t, hh - 1, on if m & 2 else off)
        f(x + w - t, y + hh + 1, t, hh - 1, on if m & 4 else off)
        f(x + 1, y + h - t, w - 2, t, on if m & 8 else off)
        f(x, y + hh + 1, t, hh - 1, on if m & 16 else off)
        f(x, y + 1, t, hh - 1, on if m & 32 else off)
        f(x + 1, y + hh - 1, w - 2, t, on if m & 64 else off)

    def draw_time(self, sec, blank):
        mm, ss = min(sec // 60, 99), sec % 60
        cv, S = self.cv, self.S
        if S:
            y, d = 22, [mm // 10, mm % 10, ss // 10, ss % 10]
            for i, x in enumerate((36, 48, 66, 78)):
                cv.push(x, y, getattr(S, "dig%d" % (10 if blank else d[i])))
            self.fill_lcd(59, y, 5, 13)
            if not blank:
                cv.fill(60, y + 3, 2, 2, self.LCD)
                cv.fill(60, y + 8, 2, 2, self.LCD)
            return
        on = off = RGB(0, 24, 0)
        if not blank:
            on = self.LCD
        self.draw_digit(36, 20, mm // 10, on, off)
        self.draw_digit(48, 20, mm % 10, on, off)
        cv.fill(61, 24, 2, 2, on)
        cv.fill(61, 31, 2, 2, on)
        self.draw_digit(66, 20, ss // 10, on, off)
        self.draw_digit(78, 20, ss % 10, on, off)

    def draw_state_icon(self, st):
        cv, S = self.cv, self.S
        if S:
            self.fill_lcd(10, 21, 10, 10)
            cv.push(10, 22, S.play if st == ST_PLAY else S.pause if st == ST_PAUSE else S.stop)
            return
        cv.fill(10, 21, 10, 10, BLACK)
        if st == ST_PLAY:
            cv.tri(11, 21, 11, 29, 18, 25, self.LCD)
        elif st == ST_PAUSE:
            cv.fill(11, 22, 3, 7, RGB(230, 200, 0))
            cv.fill(16, 22, 3, 7, RGB(230, 200, 0))
        else:
            cv.fill(11, 22, 7, 7, RGB(220, 40, 20))

    def draw_info(self):
        cv, S = self.cv, self.S
        self.fill_lcd(TB_X, 33, 20, 10)
        self.fill_lcd(178, 33, 14, 10)
        active = self.pstate != ST_STOP  # Fernsteuerung: keine kbps/kHz, immer "stereo"
        if S:
            cv.fill(230, 32, 60, 12, self.FACE)
            cv.push(230, 32, S.monoOff)
            cv.push(260, 32, S.stereoOn if active else S.stereoOff)
            return
        cv.font, cv.size = 1, 1
        cv.color(self.LCD_DIM, self.FACE)
        cv.text("mono", 232, 34)
        cv.color(self.LCD if active else self.LCD_DIM, self.FACE)
        cv.text("stereo", 266, 34)

    @staticmethod
    def vol_color(v):
        r, g = (v * 255 // 50, 220) if v < 50 else (255, 220 - (v - 50) * 200 // 50)
        return RGB(r, g, 0)

    def draw_slider(self, x, w, v, frac_px, img_bg, thumb, color):
        cv, S = self.cv, self.S
        if S:
            cv.push(x, VOL_Y - 4, img_bg)
            cv.push(frac_px, VOL_Y - 3, thumb)
            return
        cv.fill(x - 1, VOL_Y - 3, w + 2, 12, self.FACE)
        self.recessed(x, VOL_Y, w, 6, self.TRACK)
        cv.fill(x, VOL_Y + 1, (frac_px - x + 7) if x == VOL_X else w, 4, color)
        cv.fill(frac_px, VOL_Y - 2, 14, 10, self.BTN)
        self.bevel(frac_px, VOL_Y - 2, 14, 10, self.BTN_HI, self.BTN_LO)
        cv.vline(frac_px + 6, VOL_Y, 6, self.BTN_LO)

    def draw_volume(self, v):
        S = self.S
        self.draw_slider(VOL_X, VOL_W, v, VOL_X + v * (VOL_W - 14) // 100,
                         getattr(S, "vol%d" % max(0, min(27, v * 27 // 100))) if S else None,
                         S.volThumb if S else None, self.vol_color(v))

    def draw_balance(self, b):
        S = self.S
        self.draw_slider(BAL_X, BAL_W, b, BAL_X + (b + 100) * (BAL_W - 14) // 200,
                         getattr(S, "bal%d" % max(0, min(27, abs(b) * 27 // 100))) if S else None,
                         S.balThumb if S else None, self.vol_color(abs(b)))

    def draw_seek(self, frac, show):
        cv, S = self.cv, self.S
        frac = max(0.0, min(1.0, frac))
        if S:
            cv.push(SEEK_X, SEEK_Y - 2, S.posBg)
            if show and S.posThumb is not None:
                cv.push(SEEK_X + int(frac * (SEEK_W - S.posThumb.shape[1])), SEEK_Y - 2, S.posThumb)
            return
        cv.fill(SEEK_X - 1, SEEK_Y - 3, SEEK_W + 2, 12, self.FACE)
        self.recessed(SEEK_X, SEEK_Y, SEEK_W, 6, self.TRACK)
        if not show:
            return
        tx = SEEK_X + int(frac * (SEEK_W - THUMB_W))
        cv.fill(tx, SEEK_Y - 2, THUMB_W, 10, self.BTN)
        self.bevel(tx, SEEK_Y - 2, THUMB_W, 10, self.BTN_HI, self.BTN_LO)
        for i in range(3):
            cv.vline(tx + 11 + i * 3, SEEK_Y, 6, self.BTN_LO)

    # ---- Titel-Laufschrift ----
    def draw_title_scroll(self):
        d = int(self.dur)
        src = (self.title, d if d > 0 else 0)
        if src[0] != (self.scroll_src or ("",))[0] or (d > 0 and abs(d - self.scroll_src[1]) > 2):
            if src[0] != (self.scroll_src or ("",))[0]:
                self.scroll_off = 0
            self.scroll_src = src
            self.scroll_text = ("%s (%d:%02d)  ***  " % (self.title, d // 60, d % 60)) if d > 0 else self.title + "  ***  "
        sp = self.spr_title
        self.fill_lcd(0, 0, sp.fb.shape[1], sp.fb.shape[0], sp, TB_X + 2, TB_Y + 2)
        sp.font, sp.size, sp.datum = 1, 1, "TL"
        self.lcd_color(self.LCD, sp)
        n = len(self.scroll_text) * 6
        if n <= sp.fb.shape[1]:
            sp.text(self.scroll_text, 0, 1)
        else:
            sp.text(self.scroll_text, -self.scroll_off, 1)
            sp.text(self.scroll_text, n - self.scroll_off, 1)
            self.scroll_off = (self.scroll_off + 1) % n
        self.cv.push(TB_X + 2, TB_Y + 2, sp.fb)

    # ---- Visualisierung ----
    def vis_background(self):
        sp = self.spr_vis
        sp.fb[:] = self.VIS_BG
        sp.fb[1::2, 1::2] = self.VIS_GRID

    def update_vis(self):
        sp, mode = self.spr_vis, int(self.cfg.get("vism", 0) or 0)
        v = self.m.get("v")
        host = v is not None and self.now - v[2] < 0.5
        if mode == 2:
            sp.fb[:] = self.VIS_BG
        elif mode == 1:
            mid = (VIS_H - 1) // 2
            pts = [min(VIS_H - 1, max(0, c - 48)) for c in v[1]] if host and len(v[1]) >= WAVE_PTS else [mid] * WAVE_PTS
            self.vis_background()
            prev = pts[0]
            for p, y in enumerate(pts):
                y0, y1 = min(prev, y), max(prev, y)
                c = self.OSC[min(4, abs(y - mid) * 5 // (mid + 1))]
                sp.vline(p * 2, y0, y1 - y0 + 1, c)
                sp.pixel(p * 2 + 1, y, c)
                prev = y
        else:
            for b in range(VIS_BARS):
                target = min(max(0, v[0][b] - 48), VIS_H) if host and b < len(v[0]) else 0
                if target > self.bars[b]:
                    self.bars[b] = target
                else:
                    self.bars[b] = max(0.0, self.bars[b] - 1.3)
                if self.bars[b] >= self.peaks[b]:
                    self.peaks[b], self.hold[b] = self.bars[b], 10
                elif self.hold[b] > 0:
                    self.hold[b] -= 1
                else:
                    self.peaks[b] = max(0.0, self.peaks[b] - 0.6)
            self.vis_background()
            for b in range(VIS_BARS):
                h, x = int(self.bars[b]), b * 4
                for r in range(VIS_H - h, VIS_H):
                    sp.hline(x, r, 3, self.VIS_COL[r])
                p = int(self.peaks[b])
                if p > 0:
                    sp.hline(x, VIS_H - p, 3, self.VIS_PEAK)
        self.cv.push(VIS_X, VIS_Y, sp.fb)

    # ---- Playlist / Cover-Ansicht ----
    def wrapped(self, txt, x, y, maxc, max_lines, col, indent=0):
        cv = self.cv
        cv.color(col, self.PL_BG)
        s, lines = txt, 0
        while s and lines < max_lines:
            room = maxc - (indent if lines else 0)
            if len(s) <= room:
                part, s = s, ""
            else:
                cut = s.rfind(" ", 0, room + 1)
                if cut <= room // 2:
                    cut = room
                part, s = s[:cut], s[cut:].strip()
                if lines == max_lines - 1:
                    part = part[:room - 1] + "~"
            cv.text(part, x + (indent * 6 if lines else 0), y + lines * ROW_H)
            lines += 1
        return lines

    def cover_placeholder(self, x, y):
        cv = self.cv
        for r in range(COVER_H):
            cv.hline(x, y + r, COVER_W, RGB(20 + r // 6, 20 + r // 6, 34 + r // 4))
        c, cx, cy = self.LCD_DIM, x + COVER_W // 2, y + COVER_H // 2
        cv.fcircle(cx - 12, cy + 16, 8, c)
        cv.fcircle(cx + 14, cy + 10, 8, c)
        cv.fill(cx - 6, cy - 22, 3, 38, c)
        cv.fill(cx + 20, cy - 28, 3, 38, c)
        cv.tri(cx - 6, cy - 22, cx + 22, cy - 28, cx + 22, cy - 20, c)
        cv.tri(cx - 6, cy - 22, cx - 6, cy - 14, cx + 22, cy - 20, c)

    def draw_cover_view(self):
        cv, kv = self.cv, self.kv
        cv.fill(LIST_X, LIST_Y, LIST_W, LIST_H, self.PL_BG)
        cv.fill(SB_X, LIST_Y, SB_W, LIST_H, self.TRACK)
        self.bevel(SB_X - 1, LIST_Y - 1, SB_W + 2, LIST_H + 2, self.FACE_LO, self.FACE_HI)
        cx, cy = LIST_X + 5, LIST_Y + (LIST_H - COVER_H) // 2
        if self.cover is not None:
            cv.push(cx, cy, self.cover)
        else:
            self.cover_placeholder(cx, cy)
        cv.rect(cx - 1, cy - 1, COVER_W + 2, COVER_H + 2, self.FACE_HI)
        cv.font, cv.size, cv.datum = 1, 1, "TL"
        tx = cx + COVER_W + 8
        maxc = (LIST_X + LIST_W - 3 - tx) // 6
        y, max_lines, used = LIST_Y + 4, LIST_H // ROW_H, 0
        if len(kv) < 2:
            self.wrapped("Warte auf Titel-Infos...", tx, y, maxc, 2, self.PL_TXT)
            return
        used += self.wrapped(kv[1], tx, y, maxc, 3, self.PL_CUR)
        if len(kv) >= 4 and kv[3]:
            used += self.wrapped(kv[3], tx, y + used * ROW_H, maxc, 2, self.PL_TXT)
        y += used * ROW_H + 3
        i = 4
        while i + 1 < len(kv) and used < max_lines - 1:
            if kv[i + 1]:
                lab = kv[i] + ":"
                ind = len(lab) + 1
                if ind < maxc - 6:
                    n = self.wrapped(" " * ind + kv[i + 1], tx, y, maxc, min(2, max_lines - used), self.PL_TXT, ind)
                    cv.color(self.INFO_LAB, self.PL_BG)
                    cv.text(lab, tx, y)
                else:
                    cv.color(self.INFO_LAB, self.PL_BG)
                    cv.text(lab, tx, y)
                    n = 1 + self.wrapped(kv[i + 1], tx, y + ROW_H, maxc, 1, self.PL_TXT)
                used += n
                y += n * ROW_H
            i += 2

    def draw_playlist(self):
        if self.plview:
            self.draw_cover_view()
            return
        cv, S = self.cv, self.S
        rows = []
        for name, stc, title in self.rows:
            sym = "\x10" if stc == "P" else "\xba" if stc == "A" else "\xfe"
            rows.append(name.ljust(9).encode("cp437", "replace") + sym.encode("latin-1") + b" "
                        + (title or "-").encode("cp437", "replace"))
        if self.hist:
            rows.append(b"\xc4\xc4\xc4 Verlauf \xc4\xc4\xc4")
            rows += [("%d. %s" % (i + 1, h)).encode("cp437", "replace") for i, h in enumerate(self.hist)]
        n = len(rows)
        self.scroll_top = max(0, min(self.scroll_top, max(0, n - ROWS)))
        cv.font, cv.size, cv.datum = 1, 1, "TL"
        maxc = (LIST_W - 4) // 6
        for r in range(ROWS):
            i, y = self.scroll_top + r, LIST_Y + r * ROW_H
            bg = self.PL_SEL if i == self.active else self.PL_BG
            cv.fill(LIST_X, y, LIST_W, ROW_H, bg)
            if i < n:
                s = rows[i]
                if len(s) > maxc:
                    s = s[:maxc - 1] + b"~"
                cv.color(self.PL_CUR if i == self.active else self.PL_TXT, bg)
                cv.text(s, LIST_X + 2, y + 1)
            elif n == 0 and r == 1:
                cv.color(self.PL_TXT, bg)
                cv.text("  Fernsteuerung aktiv - kein Player gefunden.", LIST_X + 2, y + 1)
        cv.fill(SB_X, LIST_Y, SB_W, LIST_H, self.TRACK)
        self.bevel(SB_X - 1, LIST_Y - 1, SB_W + 2, LIST_H + 2, self.FACE_LO, self.FACE_HI)
        th = max(14, LIST_H * ROWS // n) if n > ROWS else LIST_H
        ty = LIST_Y + (LIST_H - th) * self.scroll_top // (n - ROWS) if n > ROWS else LIST_Y
        if S and S.sbThumb is not None:
            sh, sw = S.sbThumb.shape
            cv.push(SB_X + cdiv(SB_W - sw, 2), max(LIST_Y, min(ty + th // 2 - sh // 2, LIST_Y + LIST_H - sh)), S.sbThumb)
        else:
            cv.fill(SB_X, ty, SB_W, th, self.BTN)
            self.bevel(SB_X, ty, SB_W, th, self.BTN_HI, self.BTN_LO)

    def draw_main(self):
        self.draw_skin()
        self.title_bar(PL_TOP, "WINAMP NOW PLAYING" if self.plview else "WINAMP PLAYLIST - PLAYER")
        self.draw_volume(self.volume)
        self.draw_balance(self.bal)
        st = self.pstate
        self.draw_time(0 if st == ST_STOP else int(self.pos), st == ST_STOP)
        self.draw_state_icon(st)
        self.draw_info()
        show = st != ST_STOP and self.dur > 0
        self.draw_seek(self.pos / self.dur if show else 0, show)
        self.draw_title_scroll()
        self.update_vis()
        self.draw_playlist()

    # ---- Cover-Vollansicht ----
    def np_wrap(self, txt, x, y, max_lines, size, col, draw=True):
        cv = self.cv
        center = x < 0
        maxc = 308 // (6 * size) if center else (320 - 6 - x) // (6 * size)
        cv.font, cv.size, cv.datum = 1, size, "TC" if center else "TL"
        cv.color(col)
        s, lines = txt.strip(), 0
        while s and lines < max_lines:
            if len(s) <= maxc:
                part, s = s, ""
            else:
                cut = s.rfind(" ", 0, maxc + 1)
                if cut <= 0:
                    cut = maxc
                part, s = s[:cut], s[cut:].strip()
                if lines == max_lines - 1:
                    part = (part + " " + s)[:maxc - 2] + ".."
            if draw:
                cv.text(part, 160 if center else x, y + lines * (8 * size + 2))
            lines += 1
        cv.size, cv.datum = 1, "TL"
        return lines

    def np_player_name(self):
        kv = self.kv
        for i in range(4, len(kv) - 1, 2):
            if kv[i] == "Player":
                return kv[i + 1]
        return ""

    def np_skip(self, i):
        cv = self.cv
        bx = 4 + i * 105
        px, cy, c = bx + NP_BTN_W // 2, NP_BTN_Y + NP_BTN_H // 2, self.LCD
        cv.fround(bx, NP_BTN_Y, NP_BTN_W, NP_BTN_H, 6, RGB(24, 24, 32))
        cv.round(bx, NP_BTN_Y, NP_BTN_W, NP_BTN_H, 6, RGB(64, 64, 80))
        if i == 0:
            cv.fill(px - 18, cy - 12, 4, 25, c)
            cv.tri(px - 14, cy, px, cy - 12, px, cy + 12, c)
            cv.tri(px, cy, px + 14, cy - 12, px + 14, cy + 12, c)
        elif i == 2:
            cv.tri(px - 14, cy - 12, px - 14, cy + 12, px, cy, c)
            cv.tri(px, cy - 12, px, cy + 12, px + 14, cy, c)
            cv.fill(px + 15, cy - 12, 4, 25, c)
        elif self.pstate == ST_PLAY:
            cv.tri(px - 11, cy - 13, px - 11, cy + 13, px + 13, cy, c)
        elif self.pstate == ST_PAUSE:
            cv.fill(px - 11, cy - 12, 8, 25, c)
            cv.fill(px + 3, cy - 12, 8, 25, c)
        else:
            cv.fill(px - 11, cy - 11, 23, 23, c)

    def np_strip(self, lyr_layout):
        cv = self.cv
        bx, bw, by = 4, 312, NP_STRIP + 1
        pos = 0 if self.pstate == ST_STOP else int(self.pos)
        dur = int(self.dur)
        fill = max(0, min(bw, pos * bw // dur)) if dur > 0 else 0
        cv.fill(bx, by, fill, 5, self.LCD)
        cv.fill(bx + fill, by, bw - fill, 5, RGB(40, 40, 52))
        cv.font, cv.size, cv.datum = 1, 1, "TL"
        cv.color(self.LCD, BLACK)
        for i in range(3):
            self.np_skip(i)
        if lyr_layout:
            cv.text(("%d:%02d / %d:%02d" % (pos // 60, pos % 60, dur // 60, dur % 60)) if dur > 0
                    else "%d:%02d" % (pos // 60, pos % 60), 6, LY_BOTTOM + 4)
            cv.color(self.INFO_LAB, BLACK)
            cv.datum = "TR"
            cv.text(self.np_player_name(), 314, LY_BOTTOM + 4)
            cv.datum = "TL"
            return
        cv.size = 2
        cv.text("%d:%02d" % (pos // 60, pos % 60), NP_TX, NP_TIME_Y)
        cv.size = 1
        if dur > 0:
            cv.text("/ %d:%02d" % (dur // 60, dur % 60), NP_TX + 64, NP_TIME_Y + 8)
        cv.color(self.INFO_LAB, BLACK)
        cv.text(self.np_player_name(), NP_TX, NP_TIME_Y + 22)

    def draw_np(self):
        cv, kv = self.cv, self.kv
        cv.fb[:] = BLACK
        lyr = self.lyr
        lyr_layout = self.cfg.get("npl") == "1" and lyr is not None
        if lyr_layout:
            head = kv[1] if len(kv) >= 2 else ""
            if len(kv) >= 4 and kv[3]:
                head += " - " + kv[3]
            self.np_wrap(head, -1, 4, 1, 1, self.PL_TXT)
            cv.hline(20, 15, 280, RGB(50, 50, 62))
            self.np_wrap(lyr[0], -1, 24, 1, 2, self.INFO_LAB)
            cur = lyr[1] or "..."
            size = 3 if self.np_wrap(cur, -1, 0, 4, 3, 0, False) <= 3 else 2
            lines = self.np_wrap(cur, -1, 0, 4, size, 0, False)
            lh, top = 8 * size + 2, 52
            self.np_wrap(cur, -1, top + ((3 if size == 3 else 4) * lh - lines * lh) // 2, 4, size, self.PL_CUR)
            ny = top + (3 if size == 3 else 4) * lh + 8
            room = (LY_BOTTOM - ny) // 18
            if room > 0:
                self.np_wrap(lyr[2], -1, ny, min(2, room), 2, self.INFO_LAB)
        else:
            x0 = y0 = 9
            cv.rect(x0 - 1, y0 - 1, NP_CS + 2, NP_CS + 2, RGB(110, 110, 125))
            if self.cover is None:
                cv.fill(x0, y0, NP_CS, NP_CS, RGB(20, 20, 34))
                self.cover_placeholder(x0 + (NP_CS - COVER_W) // 2, y0 + (NP_CS - COVER_H) // 2)
            else:
                idx = np.arange(NP_CS) * 2 // 3
                cv.push(x0, y0, self.cover[idx][:, idx])
            y = 10
            if len(kv) < 2:
                self.np_wrap("Warte auf Titel-Infos...", NP_TX, y, 3, 1, self.PL_TXT)
            elif lyr is not None:
                y += self.np_wrap(kv[1], NP_TX, y, 2, 1, self.PL_CUR) * 10
                if len(kv) >= 4:
                    y += self.np_wrap(kv[3], NP_TX, y, 1, 1, self.PL_TXT) * 10
                cv.hline(NP_TX, y + 3, 320 - NP_TX - 6, RGB(50, 50, 62))
                y += 9
                y += self.np_wrap(lyr[0], NP_TX, y, 2, 1, self.INFO_LAB) * 10 + 5
                y += self.np_wrap(lyr[1] or "...", NP_TX, y, 4, 1, self.PL_CUR) * 10 + 5
                self.np_wrap(lyr[2], NP_TX, y, 2, 1, self.INFO_LAB)
            else:
                big = 2 if len(kv[1]) <= 30 else 1
                y += self.np_wrap(kv[1], NP_TX, y, 3 if big == 2 else 5, big, self.PL_CUR) * (8 * big + 2) + 4
                if len(kv) >= 4 and kv[3]:
                    y += self.np_wrap(kv[3], NP_TX, y, 2, 1, self.PL_TXT) * 10 + 6
                i = 4
                while i + 1 < len(kv) and y < NP_TIME_Y - 24:
                    if kv[i + 1] and kv[i] not in ("Player", "Laenge"):
                        self.np_wrap(kv[i], NP_TX, y, 1, 1, self.INFO_LAB)
                        y += 10
                        y += self.np_wrap(kv[i + 1], NP_TX, y, 2, 1, self.PL_TXT) * 10 + 4
                    i += 2
        self.np_strip(lyr_layout)

    # ---- Standby ----
    def wx_icon(self, x, y, code):
        cv = self.cv
        SUN, CLOUD, DARK, RAIN = RGB(255, 200, 40), RGB(200, 200, 214), RGB(130, 130, 146), RGB(80, 150, 255)

        def cloud(cx, cy, c):
            cv.fround(cx - 16, cy - 9, 33, 10, 5, c)
            cv.fcircle(cx - 7, cy - 9, 6, c)
            cv.fcircle(cx + 4, cy - 12, 9, c)

        def sun(cx, cy, r):
            import math
            for a in range(8):
                w = a * math.pi / 4
                for d in range(2):
                    cv.line(cx + math.cos(w) * (r + 3) + d, cy + math.sin(w) * (r + 3),
                            cx + math.cos(w) * (r + 7) + d, cy + math.sin(w) * (r + 7), SUN)
            cv.fcircle(cx, cy, r, SUN)

        rain = 263 <= code <= 314 or code == 176 or 353 <= code <= 359
        snow = (317 <= code <= 338 or code in (179, 182, 185, 227, 230, 392, 395)
                or (350 <= code <= 377 and code not in (353, 356, 359)))
        thunder = code in (200, 386, 389)
        fog = code in (143, 248, 260)
        precip = rain or snow or thunder
        cy = y + 19 if precip else y + 27
        if code == 113:
            sun(x + 20, y + 16, 8)
        elif code == 116:
            sun(x + 26, y + 10, 6)
            cloud(x + 18, y + 29, CLOUD)
        elif fog:
            for i in range(4):
                cv.fround(x + 4 + (i & 1) * 4, y + 6 + i * 6, 30, 3, 1, CLOUD)
        else:
            cloud(x + 20, cy, DARK if precip else CLOUD)
            if thunder:
                cv.tri(x + 22, y + 18, x + 14, y + 27, x + 20, y + 27, SUN)
                cv.tri(x + 19, y + 25, x + 26, y + 25, x + 16, y + 33, SUN)
            elif snow:
                for i in range(3):
                    sx, sy = x + 11 + i * 9, y + 25 + (i & 1) * 4
                    cv.hline(sx - 2, sy, 5, WHITE)
                    cv.vline(sx, sy - 2, 5, WHITE)
            elif rain:
                for i in range(4):
                    for d in range(2):
                        cv.line(x + 10 + i * 7 + d, y + 23, x + 7 + i * 7 + d, y + 30, RAIN)

    def draw_standby(self):
        cv = self.cv
        cv.fb[:] = BLACK
        t = time.localtime(self.now)
        colon = self.now % 2 < 1
        b = "%02d:%02d" % (t.tm_hour, t.tm_min)
        cv.font, cv.size, cv.datum = 7, 2, "MC"
        cv.color(self.LCD, BLACK)
        cv.text(b, 160, SB_TIME_Y)
        if not colon:
            h = self.fonts.height(7, 2)
            left = 160 - cv.width(b) // 2
            cv.fill(left + cv.width("00"), SB_TIME_Y - h // 2, cv.width(":"), h, BLACK)
        cv.font, cv.size = 1, 2
        cv.color(self.PL_TXT, BLACK)
        cv.text(WDAY[t.tm_wday], 160, SB_WDAY_Y)
        cv.text("%d. %s %d" % (t.tm_mday, MONTH[t.tm_mon - 1], t.tm_year), 160, SB_DATE_Y)
        cv.datum, cv.size = "TL", 1
        e = self.m.get("e")
        if not e or len(e) < 5:
            return
        num = lambda v: int(v) if v.strip().lstrip("-").isdigit() else 0
        temp, mm = str(num(e[0])), "%d\xf8 / %d\xf8" % (num(e[3]), num(e[4]))
        cv.font = 7
        tw = cv.width(temp)
        desc = e[2]
        ds = 2 if len(desc) <= 10 else 1
        if len(desc) > 24:
            desc = desc[:23] + "."
        cv.font, cv.size = 1, ds
        dw = cv.width(desc)
        cv.size = 1
        dw = max(dw, cv.width(mm.encode("latin-1")))
        x = 160 - (WX_ICON_W + 10 + tw + 16 + 12 + dw) // 2
        self.wx_icon(x, SB_WX_Y + 8, num(e[1]))
        x += WX_ICON_W + 10
        cv.font = 7
        cv.color(self.LCD, BLACK)
        cv.text(temp, x, SB_WX_Y)
        x += tw + 3
        cv.circle(x + 6, SB_WX_Y + 7, 5, self.LCD)
        cv.circle(x + 6, SB_WX_Y + 7, 4, self.LCD)
        x += 28
        cv.font, cv.size = 1, ds
        cv.color(self.PL_TXT, BLACK)
        dy = SB_WX_Y + 8 if ds == 2 else SB_WX_Y + 12
        cv.text(desc, x, dy)
        cv.size = 1
        cv.color(self.INFO_LAB, BLACK)
        cv.text(mm.encode("latin-1"), x, dy + (22 if ds == 2 else 14))

    def draw_note(self, head, lines):
        cv = self.cv
        cv.fb[:] = BLACK
        cv.font, cv.size, cv.datum = 1, 2, "TC"
        cv.color(self.PL_CUR)
        cv.text(head, 160, 80)
        cv.size = 1
        cv.color(self.INFO_LAB)
        for i, l in enumerate(lines):
            cv.text(l, 160, 110 + i * 12)
        cv.datum = "TL"

    # ---- Spielbild (gamescreen.h) ----
    def draw_game(self, jpg):
        import io
        from PIL import Image  # nur hier gebraucht (die App hat Pillow ohnehin)
        cv = self.cv
        img = np.asarray(Image.open(io.BytesIO(jpg)).convert("RGB").resize((W, H)), dtype=np.uint16)
        fb = ((img[..., 0] >> 3) << 11) | ((img[..., 1] >> 2) << 5) | (img[..., 2] >> 3)
        music = self.pstate == ST_PLAY and self.last_track
        if music:
            fb[H - 20:] = (fb[H - 20:] >> 2) & 0x39E7
        cv.fb[:] = fb
        if not music:
            return
        y = H - 20
        cv.hline(0, y, W, RGB(0, 120, 0))
        pos, dur = int(self.pos), int(self.dur)
        tm = "%d:%02d / %d:%02d" % (pos // 60, pos % 60, dur // 60, dur % 60) if dur > 0 else "%d:%02d" % (pos // 60, pos % 60)
        t = self.last_track.encode("cp437", "replace")
        f2 = all(32 <= c <= 126 for c in t)
        cv.font, cv.size, cv.datum = 2 if f2 else 1, 1, "TL"
        maxw = W - 6 - 96 - 6
        if cv.width(t) > maxw:
            while t and cv.width(t + b"..") > maxw:
                t = t[:-1]
            t += b".."
        cv.color(self.LCD)
        cv.text(t, 6, y + (3 if f2 else 7))
        cv.font, cv.datum = 2, "TR"
        cv.color(self.INFO_LAB)
        cv.text(tm, W - 6, y + 3)
        cv.datum = "TL"

    def render(self, cfg, mirror, now=None):
        """Ein Bild (240 x 320, RGB565) aus Einstellungen und gespiegelten Daten."""
        self.update_state(cfg, mirror, now or time.time())
        names = (cfg.get("fxs") or "").split("|")
        fx = int(cfg.get("fx", 0) or 0)
        if cfg.get("standby") == "1":
            self.draw_standby()
        elif cfg.get("bm") == "1":
            self.draw_note("AUDIO-AUSGABE", ["Das Audio-Menü ist am CYD offen.", "(nicht simuliert)"])
        elif cfg.get("fs") == "1":
            self.draw_note("VOLLBILD", ["Effekt: " + (names[fx] if 0 <= fx < len(names) else "?"),
                                        "(Vollbild-Effekte werden nicht simuliert)"])
        elif cfg.get("gm") == "1" and mirror.get("game"):
            self.draw_game(mirror["game"])
        elif cfg.get("np") == "1":
            self.draw_np()
        else:
            self.draw_main()
        return self.cv.fb
