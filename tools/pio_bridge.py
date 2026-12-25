# PlatformIO-Hook: gibt den CYD-Port waehrend des Flashens frei.
# Laeuft die CYDamp-App (tools/cydamp_tray.py), bittet er sie ueber ihren Steuer-Socket, die Verbindung kurz zu
# trennen; sonst haelt er wie frueher den systemd-Dienst cydamp-bridge an (falls die Bridge allein laeuft).
import json
import os
import socket
import subprocess

Import("env")  # noqa: F821 (von PlatformIO bereitgestellt)

CTL_SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "cydamp", "ctl.sock")
was = dict(app=False, service=False)


def _ctl(op, timeout=8):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(CTL_SOCK)
            s.sendall(json.dumps(dict(op=op)).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        return json.loads(data)
    except (OSError, ValueError):
        return None


def _systemctl(*args):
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
