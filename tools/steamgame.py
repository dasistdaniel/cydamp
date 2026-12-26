"""Laufendes Steam-Spiel erkennen und daraus ein Vollbild (320 x 240, JPEG) fuer den CYD bauen.

Linux: Steam gibt jedem Spielprozess (auch unter Proton) die Umgebungsvariable SteamAppId mit - die Bridge sieht
in /proc/*/environ nach (nur eigene Prozesse lesbar, das reicht). Windows: Steam schreibt die laufende Spiel-ID
nach HKCU\\Software\\Valve\\Steam\\RunningAppID (0 = keins).
Bilder: zuerst Steams eigener Bibliothek-Cache (appcache/librarycache/<id>/, neue Steam-Versionen in
Hash-Unterordnern), sonst vom Steam-CDN. Bevorzugt das Bibliotheks-Hintergrundbild mit dem Logo darueber (wie in
der Steam-Bibliothek), sonst header.jpg bzw. das Hochformat-Cover auf unscharfem Hintergrund.
"""
import glob
import io
import os
import re
import sys
import urllib.request

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

IS_WIN = sys.platform == "win32"
W, H = 320, 240
JPEG_MAX = 30000  # Bytes; der CYD haelt das Bild im RAM (ohne PSRAM), Grenze dort GM_MAX_JPG
CDN = "https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/%s/%s"


def steam_root():
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                return winreg.QueryValueEx(k, "SteamPath")[0]
        except OSError:
            return None
    for p in ("~/.steam/steam", "~/.local/share/Steam", "~/.var/app/com.valvesoftware.Steam/.steam/steam"):
        p = os.path.expanduser(p)
        if os.path.isdir(os.path.join(p, "appcache")):
            return p
    return None


def running_appid():
    """ID des laufenden Steam-Spiels oder 0."""
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                return int(winreg.QueryValueEx(k, "RunningAppID")[0] or 0)
        except (OSError, ValueError):
            return 0
    found = dict()
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/environ" % pid, "rb") as f:
                env = f.read()
        except OSError:  # fremde Prozesse oder gerade beendet
            continue
        i = env.find(b"SteamAppId=")
        if i < 0 or (i > 0 and env[i - 1] != 0):
            continue
        v = env[i + 11:env.find(b"\0", i)]
        if v.isdigit() and int(v):  # 0: Nicht-Steam-Spiel aus der Bibliothek
            found[int(v)] = found.get(int(v), 0) + 1
    return max(found, key=found.get) if found else 0


def game_name(appid):
    root = steam_root()
    if not root:
        return ""
    libs = [os.path.join(root, "steamapps")]
    try:
        with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
            libs += [os.path.join(p.replace("\\\\", "\\"), "steamapps") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except OSError:
        pass
    for lib in libs:
        try:
            with open(os.path.join(lib, "appmanifest_%d.acf" % appid), encoding="utf-8", errors="replace") as f:
                m = re.search(r'"name"\s+"([^"]*)"', f.read())
                if m:
                    return m.group(1)
        except OSError:
            pass
    return ""


def _image(appid, *names):
    """Erstes vorhandene Bild aus dem lokalen Cache, sonst vom CDN; None, wenn es keins gibt."""
    root = steam_root()
    for name in names:
        if root:
            base = os.path.join(root, "appcache", "librarycache", str(appid))
            for p in [os.path.join(base, name)] + glob.glob(os.path.join(base, "*", name)):
                try:
                    return Image.open(p).convert("RGBA" if name.endswith(".png") else "RGB")
                except OSError:
                    pass
    for name in names:
        try:
            data = urllib.request.urlopen(CDN % (appid, name), timeout=5).read()
            return Image.open(io.BytesIO(data)).convert("RGBA" if name.endswith(".png") else "RGB")
        except Exception:
            pass
    return None


def _blurred(img):
    bg = ImageOps.fit(img, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(10))
    return ImageEnhance.Brightness(bg).enhance(0.5)


def build_image(appid):
    """Vollbild als Pillow-Bild (RGB, 320 x 240) oder None."""
    hero = _image(appid, "library_hero.jpg")
    logo = _image(appid, "logo.png") if hero else None
    if hero and logo:
        img = ImageOps.fit(hero, (W, H), Image.LANCZOS)
        logo = ImageOps.contain(logo, (int(W * 0.62), int(H * 0.45)), Image.LANCZOS)
        img.paste(logo, ((W - logo.width) // 2, (H - logo.height) // 2), logo)
        return img
    for names, box in ((("header.jpg", "library_header.jpg"), (W - 16, H)), (("library_600x900.jpg",), (W, H))):
        fg = _image(appid, *names)
        if fg:
            img = _blurred(hero or fg)
            fg = ImageOps.contain(fg, box, Image.LANCZOS)
            img.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
            return img
    return hero and ImageOps.fit(hero, (W, H), Image.LANCZOS)


def to_jpeg(img):
    """Baseline-JPEG (das kann TJpg_Decoder), Qualitaet so hoch, wie es unter JPEG_MAX passt."""
    for q in (88, 80, 72, 64, 56, 48, 40):
        b = io.BytesIO()
        img.save(b, "JPEG", quality=q, optimize=True, progressive=False)
        if b.tell() <= JPEG_MAX:
            break
    return b.getvalue()


if __name__ == "__main__":  # Test: uv run --with pillow tools/steamgame.py [appid] [ziel.png]
    aid = int(sys.argv[1]) if len(sys.argv) > 1 else running_appid()
    print("Spiel:", aid, game_name(aid) if aid else "(keins)")
    if aid:
        im = build_image(aid)
        print("Bild:", "keins" if im is None else "%d Bytes JPEG" % len(to_jpeg(im)))
        if im is not None and len(sys.argv) > 2:
            im.save(sys.argv[2])
