# PlatformIO-Hook: gibt den CYD-Port waehrend des Flashens frei.
# Laeuft die CYDamp-App (tools/cydamp_tray.py), bittet er sie ueber ihren Steuer-Socket, die Verbindung kurz zu
# trennen; sonst haelt er wie frueher den systemd-Dienst cydamp-bridge an (falls die Bridge allein laeuft).
import os
import subprocess
import sys

Import("env")  # noqa: F821 (von PlatformIO bereitgestellt)

sys.path.insert(0, os.path.join(env.subst("$PROJECT_DIR"), "tools"))  # noqa: F821
import cydplat  # noqa: E402  (Steuer-Socket - Linux/Windows)

was = dict(app=False, service=False)


def _ctl(op, timeout=8):
    return cydplat.ctl_request(dict(op=op), timeout)


def _systemctl(*args):
    if cydplat.IS_WIN:  # dort gibt es nur die App
        return subprocess.CompletedProcess(args, 1, "", "")
    return subprocess.run(["systemctl", "--user", *args, "cydamp-bridge.service"], capture_output=True, text=True)


def stop_bridge(source, target, env):
    r = _ctl("release")
    if r is not None and "error" not in r:
        # die App antwortet auf "release" (die allein laufende Bridge kennt es nicht)
        was["app"] = True
        print("CYDamp: App gibt den Port fuers Flashen frei")
        return
    was["service"] = _systemctl("is-active").stdout.strip() == "active"
    if was["service"]:
        print("CYDamp: halte Bridge fuers Flashen an")
        _systemctl("stop")


def start_bridge(source, target, env):
    if was["app"]:
        print("CYDamp: App verbindet sich wieder")
        _ctl("resume")
    elif was["service"]:
        print("CYDamp: starte Bridge wieder")
        _systemctl("start")


env.AddPreAction("upload", stop_bridge)  # noqa: F821
env.AddPostAction("upload", start_bridge)  # noqa: F821
