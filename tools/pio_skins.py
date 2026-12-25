# PlatformIO-Hook: wandelt skins/*.wsz vor dem Build in src/skins_gen.h um (nur wenn sich etwas geaendert hat).
import glob
import os
import subprocess

Import("env")  # noqa: F821 (von PlatformIO bereitgestellt)

root = env.subst("$PROJECT_DIR")  # noqa: F821
out = os.path.join(root, "src", "skins_gen.h")
sources = glob.glob(os.path.join(root, "skins", "*.wsz")) + [os.path.join(root, "tools", "skin2c.py")]
newest = max(os.path.getmtime(p) for p in sources)
skins_now = sorted(os.path.basename(p) for p in sources if p.endswith(".wsz"))
listing = os.path.join(root, ".pio", "skins.list")
old_list = open(listing).read() if os.path.exists(listing) else ""

if not os.path.exists(out) or os.path.getmtime(out) < newest or old_list != "\n".join(skins_now):
    print("CYDamp: wandle Skins um ...")
    subprocess.run(["uv", "run", "--script", os.path.join(root, "tools", "skin2c.py")], check=True)
    os.makedirs(os.path.dirname(listing), exist_ok=True)
    with open(listing, "w") as fh:
        fh.write("\n".join(skins_now))
    os.utime(out)
