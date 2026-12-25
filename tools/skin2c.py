#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow"]
# ///
"""Wandelt klassische Winamp-Skins (skins/*.wsz) in Firmware-Daten (src/skins_gen.h).

Es werden nur die Teile uebernommen, die ins CYDamp-Layout passen: Knoepfe, Ziffern, Statussymbole,
Schieberegler, Titelleiste, Display-Textur sowie die Farben aus pledit.txt und viscolor.txt.
Wird automatisch vor jedem Build aufgerufen (tools/pio_skins.py).
"""
import io
import os
import re
import sys
import zipfile

from PIL import Image

# muss zum Layout in src/main.cpp passen
VOL_W, BAL_W, SEEK_W, TITLE_W = 120, 62, 308, 320
BTNROW_Y, BTNROW_H = 80, 31  # Knopfleiste aus main.bmp
# (Original von, bis, Breite am CYD, Spalte zum Wiederholen/Weglassen[, Quellspalte fuer eingefuegte Spalten:
# zwischen den Knoepfen Spalte 10, Flaeche links vom Block - beim Winamp3-Skin liegen die Knoepfe dicht an dicht]): Knoepfe landen bei x 7, 33, 59, 85, 112
# (Eject 142, Shuffle 182 direkt an Repeat 228 wie im Original) - so wie im eingebauten Layout (main.cpp skinBtns)
BTNROW_SEGS = [(0, 16, 7, 4), (16, 39, 26, 39, 10), (39, 62, 26, 62, 10), (62, 85, 26, 85, 10), (85, 108, 27, 108, 10),
               (108, 136, 30, 131), (136, 164, 40, 160), (164, 210, 46, 205), (210, 238, 28, 237), (238, 275, 64, 240)]


def rgb565(c):
    r, g, b = c[:3]
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def swapped(v):
    # TFT_eSPI.pushImage schickt die Bytes in Speicher-Reihenfolge -> High-Byte zuerst ablegen
    return ((v & 0xFF) << 8) | (v >> 8)


def stretch(img, new_w, at=None):
    """Breite aendern, indem eine Spalte (Default: Mitte) wiederholt bzw. entfernt wird - erhaelt die Enden."""
    w, h = img.size
    at = w // 2 if at is None else at
    if new_w == w:
        return img
    out = Image.new("RGB", (new_w, h))
    if new_w > w:
        out.paste(img.crop((0, 0, at, h)), (0, 0))
        col = img.crop((at, 0, at + 1, h))
        for i in range(new_w - w):
            out.paste(col, (at + i, 0))
        out.paste(img.crop((at, 0, w, h)), (at + new_w - w, 0))
    else:
        cut = w - new_w
        out.paste(img.crop((0, 0, at - cut // 2, h)), (0, 0))
        out.paste(img.crop((at + (cut - cut // 2), 0, w, h)), (at - cut // 2, 0))
    return out


class SkinFiles:
    def __init__(self, path):
        self.z = zipfile.ZipFile(path)
        self.names = dict((os.path.basename(n).lower(), n) for n in self.z.namelist() if not n.endswith("/"))

    def has(self, name):
        return name in self.names

    def img(self, name):
        return Image.open(io.BytesIO(self.z.read(self.names[name]))).convert("RGB")

    def text(self, name):
        if not self.has(name):
            return ""
        return self.z.read(self.names[name]).decode("latin1", "replace")


def pixels(img):
    w, h = img.size
    return [img.getpixel((x, y)) for y in range(h) for x in range(w)]


def most_common(img):
    cols = img.getcolors(img.size[0] * img.size[1])
    return max(cols)[1]


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def lum(c):
    return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def convert(path):
    f = SkinFiles(path)
    need = ["main.bmp", "cbuttons.bmp", "numbers.bmp", "playpaus.bmp", "monoster.bmp", "posbar.bmp",
            "volume.bmp", "shufrep.bmp", "titlebar.bmp", "text.bmp"]
    missing = [n for n in need if not f.has(n)]
    if missing:
        raise ValueError("fehlt: " + ", ".join(missing))
    main = f.img("main.bmp")
    imgs = dict()

    cb = f.img("cbuttons.bmp")
    xs = [(0, 23), (23, 23), (46, 23), (69, 23), (92, 22)]
    for i, (x, w) in enumerate(xs):
        imgs["btn%d" % i] = cb.crop((x, 0, x + w, 18))
        imgs["btnd%d" % i] = cb.crop((x, 18, x + w, 36))
    imgs["btn5"] = cb.crop((114, 0, 136, 16))
    imgs["btnd5"] = cb.crop((114, 16, 136, 32))

    nb = f.img("numbers.bmp")
    for i in range(11):
        imgs["dig%d" % i] = nb.crop((i * 9, 0, i * 9 + 9, 13))

    pp = f.img("playpaus.bmp")
    imgs["play"], imgs["pause"], imgs["stop"] = (pp.crop((x, 0, x + 9, 9)) for x in (0, 9, 18))

    ms = f.img("monoster.bmp")
    imgs["stereoOn"], imgs["stereoOff"] = ms.crop((0, 0, 29, 12)), ms.crop((0, 12, 29, 24))
    imgs["monoOn"], imgs["monoOff"] = ms.crop((29, 0, 56, 12)), ms.crop((29, 12, 56, 24))

    pb = f.img("posbar.bmp")
    imgs["posBg"] = stretch(pb.crop((0, 0, 248, 10)), SEEK_W)
    imgs["posThumb"], imgs["posThumbD"] = pb.crop((248, 0, 277, 10)), pb.crop((278, 0, 307, 10))

    vb = f.img("volume.bmp")
    for i in range(28):
        imgs["vol%d" % i] = stretch(vb.crop((0, i * 15, 68, i * 15 + 13)), VOL_W)
    vh = vb.size[1]
    imgs["volThumb"], imgs["volThumbD"] = vb.crop((15, vh - 11, 29, vh)), vb.crop((0, vh - 11, 14, vh))

    bb = f.img("balance.bmp") if f.has("balance.bmp") else vb
    bx = 9 if f.has("balance.bmp") else 0
    for i in range(28):
        imgs["bal%d" % i] = stretch(bb.crop((bx, i * 15, bx + 38, i * 15 + 13)), BAL_W)
    bh = bb.size[1]
    imgs["balThumb"], imgs["balThumbD"] = bb.crop((15, bh - 11, 29, bh)), bb.crop((0, bh - 11, 14, bh))

    sr = f.img("shufrep.bmp")
    for i, y in enumerate((0, 15, 30, 45)):  # aus, aus gedrueckt, an, an gedrueckt
        imgs["rep%d" % i] = sr.crop((0, y, 28, y + 15))
        imgs["shuf%d" % i] = sr.crop((28, y, 75, y + 15))

    # Knopfleiste: Hintergrund aus main.bmp (y 80..110 -> CYD y 70..100), stueckweise so gestreckt, dass die
    # Knoepfe an den Stellen des CYD-Layouts (groessere Abstaende, groessere Touch-Flaechen) liegen. Die Knopfbilder
    # enthalten ihren Original-Hintergrund und passen so nahtlos darauf - keine Kaesten.
    row = main.crop((0, BTNROW_Y, 275, BTNROW_Y + BTNROW_H))
    rh = row.size[1]
    out_row = Image.new("RGB", (320, rh))
    ox = 0
    for o0, o1, w, at, *src in BTNROW_SEGS:
        seg = row.crop((o0, 0, o1, rh))
        n = o1 - o0
        if src:  # bei 'at' Spalten einfuegen: Randspalte des Knopfs, ausser sie ist ein dunkler Rahmen
            # (Winamp3: Knoepfe dicht an dicht mit schwarzem Rand) - dann Spalte src (Hintergrund neben dem Block)
            edge, bg = row.crop((at - 1, 0, at, rh)), row.crop((src[0], 0, src[0] + 1, rh))
            mean = lambda im: sum(lum(c) for c in pixels(im)) / rh
            col = edge if mean(edge) >= 0.75 * mean(bg) else bg
            seg2 = Image.new("RGB", (w, rh))
            seg2.paste(seg.crop((0, 0, at - o0, rh)), (0, 0))
            for i in range(w - n):
                seg2.paste(col, (at - o0 + i, 0))
            seg2.paste(seg.crop((at - o0, 0, n, rh)), (at - o0 + w - n, 0))
            seg = seg2
        elif w < n:  # Spalten ab 'at' weglassen
            k = at - o0
            seg2 = Image.new("RGB", (w, rh))
            seg2.paste(seg.crop((0, 0, k, rh)), (0, 0))
            seg2.paste(seg.crop((k + n - w, 0, n, rh)), (k, 0))
            seg = seg2
        else:
            seg = stretch(seg, w, at=at - o0)
        out_row.paste(seg, (ox, 0))
        ox += w
    imgs["btnRow"] = out_row

    tb = f.img("titlebar.bmp").crop((27, 0, 302, 14))
    extra = TITLE_W - 275
    t = stretch(tb, 275 + extra // 2, at=50)
    imgs["title"] = stretch(t, TITLE_W, at=t.size[0] - 55)
    col = tb.crop((50, 1, 51, 13))
    pl = Image.new("RGB", (TITLE_W, 12))
    for x in range(TITLE_W):
        pl.paste(col, (x, 0))
    imgs["plTitle"] = pl

    imgs["lcdTex"] = main.crop((112, 27, 136, 33))

    if f.has("pledit.bmp"):
        imgs["sbThumb"] = f.img("pledit.bmp").crop((52, 53, 60, 71))

    # ---------- Farben ----------
    # Fensterflaeche ist meist ein Verlauf: Median der Flaeche zwischen Display und Knoepfen, ohne schwarze Raender
    area = [c for c in pixels(main.crop((0, 58, 275, 88))) if lum(c) > 30]
    area.sort(key=lum)
    face = area[len(area) // 2] if area else (128, 128, 140)
    tex = pixels(imgs["lcdTex"])
    lcd_bg = tuple(int(sum(c[i] for c in tex) / len(tex)) for i in range(3))
    tx = f.img("text.bmp")
    tbg = most_common(tx)
    cand = [c for n, c in tx.getcolors(tx.size[0] * tx.size[1]) if n >= 4]
    lcd_text = max(cand, key=lambda c: sum(abs(c[i] - tbg[i]) for i in range(3)))

    pled = dict()
    for k, v in re.findall(r"(?im)^\s*(\w+)\s*=\s*#?([0-9a-f]{6})", f.text("pledit.txt")):
        pled[k.lower()] = tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    pl_text = pled.get("normal", (0, 255, 0))
    pl_cur = pled.get("current", (255, 255, 255))
    pl_bg = pled.get("normalbg", (0, 0, 0))
    pl_sel = pled.get("selectedbg", (0, 0, 198))

    vis = [tuple(map(int, m)) for m in re.findall(r"(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", f.text("viscolor.txt"))]
    if len(vis) < 24:
        vis = [(0, 0, 0), (24, 33, 41)] + [mix((239, 49, 16), (24, 132, 8), i / 15) for i in range(16)]
        vis += [(255, 255, 255)] * 5 + [(150, 150, 150)]

    colors = dict(
        face=face,
        faceHi=mix(face, (255, 255, 255), 0.45),
        faceLo=mix(face, (0, 0, 0), 0.55),
        label=(0, 0, 0) if lum(face) > 128 else (230, 230, 230),
        lcdBg=lcd_bg,
        lcdText=lcd_text,
        lcdDim=mix(lcd_text, lcd_bg, 0.7),
        plText=pl_text,
        plCur=pl_cur,
        plBg=pl_bg,
        plSel=pl_sel,
        plLab=mix(pl_text, pl_bg, 0.4),
    )
    return imgs, colors, vis[:24]


def c_ident(name):
    s = re.sub(r"[^A-Za-z0-9]", "_", name)
    return "sk_" + s


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    skin_dir = os.path.join(root, "skins")
    out_path = os.path.join(root, "src", "skins_gen.h")
    files = sorted(p for p in os.listdir(skin_dir) if p.lower().endswith(".wsz")) if os.path.isdir(skin_dir) else []
    out = ["// Automatisch erzeugt von tools/skin2c.py aus skins/*.wsz - nicht von Hand aendern.", "#pragma once", ""]
    entries = []
    # Gleiche Bilder nur einmal in den Flash (z.B. 28 gleiche Lautstaerke-Hintergruende, auch ueber Skins hinweg)
    shared = dict()  # Pixeldaten -> Name des C-Arrays
    for fn in files:
        name = os.path.splitext(fn)[0]
        try:
            imgs, colors, vis = convert(os.path.join(skin_dir, fn))
        except Exception as e:
            print("skin2c: %s uebersprungen (%s)" % (fn, e), file=sys.stderr)
            continue
        ident = c_ident(name)
        arrays = dict()  # Bild -> Name des C-Arrays
        for key, img in imgs.items():
            px = tuple(swapped(rgb565(c)) for c in pixels(img))
            if px in shared:
                arrays[key] = shared[px]  # gleiches Bild schon vorhanden: nur verweisen
                continue
            arrays[key] = shared[px] = "%s_%s" % (ident, key)
            out.append("static const uint16_t %s[] PROGMEM = {" % arrays[key])
            for i in range(0, len(px), 16):
                out.append("  " + ",".join("0x%04X" % v for v in px[i:i + 16]) + ",")
            out.append("};")

        def ref(key):
            if key not in imgs:
                return "{0, 0, nullptr}"
            w, h = imgs[key].size
            return "{%d, %d, %s}" % (w, h, arrays[key])

        def arr(prefix, n):
            return "{" + ", ".join(ref("%s%d" % (prefix, i)) for i in range(n)) + "}"

        col = ", ".join("0x%04X" % rgb565(colors[k]) for k in
                        ("face", "faceHi", "faceLo", "label", "lcdBg", "lcdText", "lcdDim",
                         "plText", "plCur", "plBg", "plSel", "plLab"))
        vis_c = ", ".join("0x%04X" % rgb565(c) for c in vis)
        display = name.replace("_", " ")
        out.append("static const Skin %s = {" % ident)
        out.append('  "%s", {%s}, {%s},' % (display, col, vis_c))
        out.append("  %s, %s, %s," % (ref("title"), ref("plTitle"), ref("lcdTex")))
        out.append("  %s, %s, %s," % (arr("btn", 6), arr("btnd", 6), arr("dig", 11)))
        out.append("  %s, %s, %s," % (ref("play"), ref("pause"), ref("stop")))
        out.append("  %s, %s, %s, %s," % (ref("stereoOn"), ref("stereoOff"), ref("monoOn"), ref("monoOff")))
        out.append("  %s, %s, %s," % (ref("posBg"), ref("posThumb"), ref("posThumbD")))
        out.append("  %s, %s, %s," % (arr("vol", 28), ref("volThumb"), ref("volThumbD")))
        out.append("  %s, %s, %s," % (arr("bal", 28), ref("balThumb"), ref("balThumbD")))
        out.append("  %s, %s, %s," % (arr("shuf", 4), arr("rep", 4), ref("sbThumb")))
        out.append("  %s," % ref("btnRow"))
        out.append("};")
        out.append("")
        entries.append(ident)
        print("skin2c: %s" % display)
    out.append("static const Skin *const SKINS[] = {%s};" % ", ".join("&" + e for e in entries) if entries
               else "static const Skin *const SKINS[] = {nullptr};")
    out.append("static const int SKIN_COUNT = %d;" % len(entries))
    text = "\n".join(out) + "\n"
    old = open(out_path).read() if os.path.exists(out_path) else ""
    if text != old:
        with open(out_path, "w") as fh:
            fh.write(text)


if __name__ == "__main__":
    main()
