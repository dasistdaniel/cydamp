"""Spotify Web API fuer die CYDamp-Bridge: zeigt und steuert auch Wiedergabe auf anderen Geraeten
(Echo, Handy, ...), die ueber MPRIS nicht sichtbar ist.

Einmalig anmelden (oeffnet den Browser):
    uv run tools/spotify_bridge.py --spotify-login <Client-ID>
Danach erneuert die Bridge den Zugang selbst. Daten liegen in ~/.config/cydamp/.

Anmeldung per "Authorization Code mit PKCE": kein Client-Secret noetig.
Nur Standardbibliothek.
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cydplat  # noqa: E402

CONF_DIR = cydplat.CONF_DIR
TOKEN_FILE = os.path.join(CONF_DIR, "spotify_token.json")
REDIRECT = "http://127.0.0.1:8888/callback"  # Spotify erlaubt nur 127.0.0.1, nicht "localhost"
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"
API = "https://api.spotify.com/v1"
POLL_S = 1.5


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _post_form(url, fields):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def _save_token(tok):
    os.makedirs(CONF_DIR, exist_ok=True)
    tmp = TOKEN_FILE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # nur fuer dich lesbar
        json.dump(tok, f)
    os.replace(tmp, TOKEN_FILE)


def login(client_id):
    """Einmalige Anmeldung im Browser; speichert den Zugang in ~/.config/cydamp/spotify_token.json."""
    verifier = _b64(secrets.token_bytes(64))
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(16)
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(
        dict(client_id=client_id, response_type="code", redirect_uri=REDIRECT, code_challenge_method="S256",
             code_challenge=challenge, scope=SCOPES, state=state)
    )
    result = dict()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not self.path.startswith("/callback"):
                self.send_response(404)
                self.end_headers()
                return
            ok = q.get("state", [""])[0] == state and "code" in q
            result["code"] = q.get("code", [None])[0] if ok else None
            result["error"] = q.get("error", [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Fertig - du kannst dieses Fenster schliessen." if ok else "Anmeldung fehlgeschlagen: %s" % result["error"]
            self.wfile.write(("<html><body style='font-family:sans-serif'><h2>CYDamp</h2><p>%s</p></body></html>" % msg).encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 8888), Handler)
    print("Browser oeffnet sich - bei Spotify anmelden und zustimmen.")
    print("Falls nicht, diese Adresse oeffnen:\n" + url)
    webbrowser.open(url)
    deadline = time.time() + 300
    srv.timeout = 1
    while "code" not in result and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if not result.get("code"):
        sys.exit("Keine Anmeldung erhalten (%s)" % (result.get("error") or "Zeitlimit"))
    tok = _post_form("https://accounts.spotify.com/api/token", dict(
        grant_type="authorization_code", code=result["code"], redirect_uri=REDIRECT,
        client_id=client_id, code_verifier=verifier))
    tok["client_id"] = client_id
    tok["expires_at"] = time.time() + tok.get("expires_in", 3600)
    _save_token(tok)
    api = SpotifyAPI()
    me = api.req("GET", "/me") or dict()
    print("Angemeldet als %s (Abo: %s)" % (me.get("display_name") or me.get("id"), me.get("product")))
    if me.get("product") != "premium":
        print("Achtung: Spotify meldet kein Premium - die Web API funktioniert dann nicht.")


class SpotifyAPI:
    def __init__(self):
        self.tok = None
        try:
            with open(TOKEN_FILE) as f:
                self.tok = json.load(f)
        except (OSError, ValueError):
            pass
        self.ok = bool(self.tok and self.tok.get("refresh_token") and self.tok.get("client_id"))
        self.state = None  # letzte Antwort von /me/player (None = nichts aktiv)
        self.state_at = 0.0
        self.poke = threading.Event()
        self.backoff_until = 0.0
        self.lock = threading.Lock()
        self._vol_want = None
        self._last_err = None

    # ---------- Zugang ----------
    def _refresh(self):
        tok = _post_form("https://accounts.spotify.com/api/token", dict(
            grant_type="refresh_token", refresh_token=self.tok["refresh_token"], client_id=self.tok["client_id"]))
        self.tok.update(tok)  # Spotify schickt evtl. einen neuen refresh_token mit
        self.tok["expires_at"] = time.time() + tok.get("expires_in", 3600)
        _save_token(self.tok)

    def req(self, method, path, params=None, body=None):
        """API-Aufruf; gibt JSON, {} (ohne Inhalt) oder None (Fehler/nichts aktiv) zurueck."""
        if not self.ok or time.time() < self.backoff_until:
            return None
        with self.lock:
            try:
                if time.time() > self.tok.get("expires_at", 0) - 60:
                    self._refresh()
            except urllib.error.HTTPError as e:
                if e.code in (400, 401):  # Anmeldung widerrufen oder App geloescht
                    self.disable("Anmeldung abgelehnt (neu anmelden mit --spotify-login)")
                else:
                    self._error("Zugang erneuern fehlgeschlagen: HTTP %d" % e.code)
                return None
            except Exception as e:
                self._error("Zugang erneuern fehlgeschlagen: %s" % e)
                return None
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(2):
            data = json.dumps(body).encode() if body is not None else (b"" if method in ("PUT", "POST") else None)
            r = urllib.request.Request(url, data=data, method=method)
            r.add_header("Authorization", "Bearer " + self.tok["access_token"])
            if data is not None:
                r.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(r, timeout=6) as resp:
                    raw = resp.read()
                    self._last_err = None
                    try:
                        return json.loads(raw) if raw.strip() else dict()
                    except ValueError:
                        return dict()  # Steuerbefehle antworten teils mit Text statt JSON: trotzdem Erfolg
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    with self.lock:
                        try:
                            self._refresh()
                        except Exception:
                            pass
                    continue
                if e.code == 429:
                    self.backoff_until = time.time() + int(e.headers.get("Retry-After", "5"))
                if e.code == 403 and self._premium_missing(e, method):
                    return None
                if e.code == 401:
                    self.disable("Anmeldung ungueltig (neu anmelden mit --spotify-login)")
                    return None
                self._error("Spotify %s %s: HTTP %d" % (method, path, e.code))
                return None
            except Exception as e:
                self._error("Spotify nicht erreichbar: %s" % e)
                return None
        return None

    def disable(self, why):
        """Bis zum naechsten Neustart abschalten; die Bridge nutzt dann nur noch MPRIS."""
        if self.ok:
            print("Spotify Web API abgeschaltet: %s - weiter ueber MPRIS" % why, file=sys.stderr)
        self.ok = False
        self.state = None

    def _premium_missing(self, e, method):
        """403 heisst bei Spotify meist: kein Premium (mehr) oder nicht in der Nutzerliste der App.
        Nur bei Lesezugriffen abschalten - ein einzelner abgelehnter Befehl (z.B. Lautstaerke am
        Handy) ist kein Grund."""
        try:
            body = json.loads(e.read() or b"{}")
        except ValueError:
            body = dict()
        err = body.get("error") if isinstance(body, dict) else None
        reason = (err.get("reason") or "") if isinstance(err, dict) else ""
        msg = (err.get("message") or "") if isinstance(err, dict) else ""
        if reason == "PREMIUM_REQUIRED" or "premium" in msg.lower():
            self.disable("Spotify verlangt Premium")
            return True
        if method == "GET":
            self.disable("Zugriff verweigert (%s)" % (msg or "HTTP 403"))
            return True
        return False

    def _error(self, msg):
        if msg != self._last_err:  # nicht jede Sekunde dieselbe Meldung
            print(msg, file=sys.stderr)
            self._last_err = msg

    # ---------- Status ----------
    def poll_loop(self, alive):
        while alive():
            st = self.req("GET", "/me/player", dict(additional_types="episode"))
            self.state = st if st else None  # {} = 204: nichts aktiv
            self.state_at = time.time()
            self.poke.wait(POLL_S)
            if self.poke.is_set():
                time.sleep(0.3)  # Spotify braucht nach einem Befehl einen Moment
            self.poke.clear()

    def fresh_state(self):
        return self.state if self.state and time.time() - self.state_at < 6 else None

    # ---------- Steuerung (im Hintergrund, damit die serielle Leseschleife nicht wartet) ----------
    def _bg(self, method, path, params=None):
        def run():
            self.req(method, path, params)
            self.poke.set()

        threading.Thread(target=run, daemon=True).start()

    def play(self):
        self._bg("PUT", "/me/player/play")

    def pause(self):
        self._bg("PUT", "/me/player/pause")

    def next(self):
        self._bg("POST", "/me/player/next")

    def prev(self):
        self._bg("POST", "/me/player/previous")

    def seek(self, sec):
        self._bg("PUT", "/me/player/seek", dict(position_ms=int(sec * 1000)))

    def shuffle(self, on):
        self._bg("PUT", "/me/player/shuffle", dict(state="true" if on else "false"))

    def repeat(self, mode):  # off | context | track
        self._bg("PUT", "/me/player/repeat", dict(state=mode))

    def volume(self, pct):
        """Beim Ziehen am Regler kommen viele Werte: nur den letzten schicken (max. ~3x pro Sekunde)."""
        start = self._vol_want is None
        self._vol_want = max(0, min(100, int(pct)))
        if not start:
            return

        def run():
            while self._vol_want is not None:
                v = self._vol_want
                self.req("PUT", "/me/player/volume", dict(volume_percent=v))
                time.sleep(0.3)
                if self._vol_want == v:
                    self._vol_want = None
            self.poke.set()

        threading.Thread(target=run, daemon=True).start()
