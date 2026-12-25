"""Plattform-Kleinkram fuer CYDamp (Linux und Windows): Ordner, Steuer-Socket, Zeitzone. Nur Standardbibliothek.

Steuer-Socket: je Verbindung eine JSON-Zeile hin, eine zurueck. Linux: Unix-Socket im Laufzeit-Ordner (nur fuer
dich lesbar). Windows: TCP nur auf 127.0.0.1, Port in ctl.port im Laufzeit-Ordner (Python kennt dort keine
Unix-Sockets).
"""
import datetime
import json
import os
import socket
import sys
import tempfile

IS_WIN = sys.platform == "win32"

if IS_WIN:
    _appdata = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
    _local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
    CONF_DIR = os.path.join(_appdata, "cydamp")
    CACHE_DIR = os.path.join(_local, "cydamp")
    RUNTIME_DIR = os.path.join(tempfile.gettempdir(), "cydamp")
else:
    CONF_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "cydamp")
    CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "cydamp")
    RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "cydamp")

CTL_SOCK = os.path.join(RUNTIME_DIR, "ctl.sock")  # Linux
CTL_PORT_FILE = os.path.join(RUNTIME_DIR, "ctl.port")  # Windows


def utc_offset():
    """Abstand der Ortszeit zu UTC in Sekunden (fuer die Uhr des CYD)."""
    return int(datetime.datetime.now().astimezone().utcoffset().total_seconds())


def ctl_request(req, timeout=3):
    """Eine Anfrage an die laufende Bridge/App; None, wenn keine erreichbar ist."""
    try:
        if IS_WIN:
            with open(CTL_PORT_FILE) as f:
                port = int(f.read().strip())
            s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        else:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(CTL_SOCK)
        with s:
            s.sendall(json.dumps(req).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        return json.loads(data)
    except (OSError, ValueError):
        return None


def ctl_listen():
    """Server-Socket fuer ctl_server; gibt (Socket, Aufraeumen) zurueck. Aufraeumen entfernt nur den eigenen
    Socket bzw. die eigene Port-Datei, nicht die eines Nachfolgers."""
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    if IS_WIN:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port = str(srv.getsockname()[1])
        with open(CTL_PORT_FILE, "w") as f:
            f.write(port)

        def cleanup():
            try:
                with open(CTL_PORT_FILE) as f:
                    mine = f.read().strip() == port
                if mine:
                    os.remove(CTL_PORT_FILE)
            except OSError:
                pass
    else:
        try:
            os.remove(CTL_SOCK)
        except FileNotFoundError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(CTL_SOCK)
        os.chmod(CTL_SOCK, 0o600)  # nur du
        ino = os.stat(CTL_SOCK).st_ino

        def cleanup():
            try:
                if os.stat(CTL_SOCK).st_ino == ino:
                    os.remove(CTL_SOCK)
            except FileNotFoundError:
                pass
    srv.listen(4)
    return srv, cleanup
