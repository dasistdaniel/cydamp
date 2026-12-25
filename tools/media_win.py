"""Windows-Gegenstuecke zu playerctl, pactl und parec fuer die CYDamp-Bridge.

- PlayerWatch: alle Wiedergaben aus den Windows-Media-Sessions (GlobalSystemMediaTransportControls, das, was
  Windows auch im Lautstaerke-Popup zeigt: Spotify, Browser, VLC, ...). Liefert dieselben Felder wie die
  playerctl-Variante in spotify_bridge.py, damit die Bridge sonst gleich bleibt.
- volume_get / volume_set: Lautstaerke und Balance der Standard-Ausgabe (Core Audio, pycaw).
- LoopbackSource: was gerade aus der Standard-Ausgabe kommt (WASAPI-Loopback, PyAudioWPatch), fuers Spektrum.

Pakete (zieht die App per uv selbst): winrt-runtime, winrt-Windows.Media.Control, winrt-Windows.Media,
winrt-Windows.Storage.Streams, winrt-Windows.Foundation(.Collections), pycaw, comtypes, PyAudioWPatch.
"""
import asyncio
import datetime
import hashlib
import os
import queue
import sys
import threading
import time

import numpy as np

import cydplat

# playerctl-Felder (Reihenfolge wie FIELDS in spotify_bridge.py):
# status, artist, title, position[us], length[us], volume, shuffle, loop, artUrl, album, albumArtist, trackNumber, genre
STATUS = {3: "Stopped", 4: "Playing", 5: "Paused"}  # GlobalSystemMediaTransportControlsSessionPlaybackStatus
REPEAT = {0: "None", 1: "Track", 2: "Playlist"}  # MediaPlaybackAutoRepeatMode
ART_DIR = os.path.join(cydplat.RUNTIME_DIR, "cover")


def _seconds(v):
    """TimeSpan -> Sekunden (pywinrt liefert datetime.timedelta, aeltere Fassungen 100-ns-Ticks)."""
    if v is None:
        return 0.0
    if hasattr(v, "total_seconds"):
        return v.total_seconds()
    return int(v) / 1e7


def _timestamp(v):
    """DateTime -> Unix-Zeit (datetime, sonst 100-ns-Ticks seit 1601)."""
    if v is None:
        return 0.0
    if isinstance(v, datetime.datetime):
        return v.timestamp() if v.year > 1601 else 0.0
    return int(v) / 1e7 - 11644473600


def _enum(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class PlayerWatch:
    """Gleiche Schnittstelle wie PlayerWatch in spotify_bridge.py (names, data, list_at, follow, refresh,
    snapshot, fields_now, stop) plus control() statt "playerctl -p ...". Fragt die Sessions alle POLL_S ab."""

    POLL_S = 0.5
    LIST_S = 5

    def __init__(self, on_change):
        self.on_change = on_change
        self.names = []
        self.data = dict()  # Instanz -> (Felder, Zeitpunkt)
        self.lock = threading.Lock()
        self.list_at = 0.0
        self.loop = None
        self.sessions = dict()  # Instanz -> Session-Objekt (nur im asyncio-Thread benutzen)
        self.art = dict()  # Instanz -> (Titel-Schluessel, file://-Adresse)
        self.alive = True

    # ---- Abfrage im eigenen asyncio-Thread (WinRT ist asynchron) ----
    def follow(self, alive):
        try:
            from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        except ImportError as e:
            print("Windows-Media-Sessions nicht verfuegbar (winrt-Pakete fehlen):", e, file=sys.stderr)
            return
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

        async def main():
            mgr = None
            while alive() and self.alive:
                try:
                    if mgr is None:
                        mgr = await Manager.request_async()
                    await self.poll(mgr)
                except Exception as e:  # z.B. Session verschwindet waehrend der Abfrage
                    print("Media-Sessions:", e, file=sys.stderr)
                    mgr = None
                    await asyncio.sleep(2)
                await asyncio.sleep(self.POLL_S)

        try:
            self.loop.run_until_complete(main())
        finally:
            self.loop.close()
            self.loop = None

    async def poll(self, mgr):
        now = time.time()
        found, names = dict(), []
        for s in mgr.get_sessions():
            base = s.source_app_user_model_id or "player"
            inst, n = base, 2
            while inst in found:  # zwei Sessions derselben App
                inst, n = "%s#%d" % (base, n), n + 1
            found[inst] = s
            names.append(inst)
            fields = await self.read(inst, s, now)
            with self.lock:
                old = self.data.get(inst)
                self.data[inst] = (fields, now)
            if old is None or old[0][:3] != fields[:3] or old[0][4:] != fields[4:]:
                self.on_change()
        with self.lock:
            gone = [k for k in self.data if k not in found]
            for k in gone:
                del self.data[k]
            self.names = names
        self.sessions = found
        for k in gone:
            self.art.pop(k, None)
        if gone:
            self.on_change()
        self.list_at = now

    async def read(self, inst, s, now):
        props = await s.try_get_media_properties_async()
        info = s.get_playback_info()
        tl = s.get_timeline_properties()
        status = STATUS.get(_enum(info.playback_status), "Stopped")
        title, artist = props.title or "", props.artist or ""
        length = max(0.0, _seconds(tl.end_time) - _seconds(tl.start_time))
        pos = _seconds(tl.position) - _seconds(tl.start_time)
        upd = _timestamp(tl.last_updated_time)
        if status == "Playing" and upd > 0:  # Windows meldet die Position nur ab und zu: hochrechnen
            pos += max(0.0, now - upd)
        if length > 0:
            pos = min(pos, length)
        shuf = info.is_shuffle_active
        shuffle = "" if shuf is None else ("true" if shuf else "false")
        loop = REPEAT.get(_enum(info.auto_repeat_mode), "")
        genres = ""
        try:
            genres = ", ".join(list(props.genres or []))
        except Exception:
            pass
        album = props.album_title or ""
        art = await self.cover(inst, props, (title, artist, album))
        track_no = str(props.track_number) if props.track_number else ""
        return [status, artist, title, str(int(max(0.0, pos) * 1e6)), str(int(length * 1e6)), "", shuffle, loop,
                art, album, props.album_artist or "", track_no, genres]

    async def cover(self, inst, props, key):
        """Vorschaubild der Session als Datei (die Bridge laedt Cover ueber file://); nur bei neuem Titel lesen."""
        old = self.art.get(inst)
        if old and old[0] == key:
            return old[1]
        url = ""
        ref = props.thumbnail
        if ref is not None:
            try:
                data = await self.read_stream(ref)
                if data:
                    os.makedirs(ART_DIR, exist_ok=True)
                    name = hashlib.sha1(("%s|%s|%s|%s" % ((inst,) + key)).encode("utf-8", "replace")).hexdigest()[:16]
                    path = os.path.join(ART_DIR, name + ".img")
                    with open(path, "wb") as f:
                        f.write(data)
                    for f in os.listdir(ART_DIR):  # nur die letzten paar behalten
                        p = os.path.join(ART_DIR, f)
                        if p != path and time.time() - os.path.getmtime(p) > 600:
                            os.remove(p)
                    url = "file://" + path
            except Exception as e:
                print("Cover (Windows):", e, file=sys.stderr)
        self.art[inst] = (key, url)
        return url

    @staticmethod
    async def read_stream(ref):
        from winrt.windows.storage.streams import Buffer, DataReader, InputStreamOptions
        stream = await ref.open_read_async()
        size = int(stream.size)
        if size <= 0:
            return b""
        buf = Buffer(size)
        got = await stream.read_async(buf, size, InputStreamOptions.READ_AHEAD)
        try:
            return bytes(memoryview(got))  # neuere pywinrt: IBuffer kann das Buffer-Protokoll
        except TypeError:
            reader = DataReader.from_buffer(got)
            out = bytearray(got.length)
            reader.read_bytes(out)
            return bytes(out)

    # ---- Schnittstelle wie die playerctl-Variante ----
    def refresh(self, current):
        pass  # die Abfrage laeuft ohnehin alle POLL_S Sekunden und setzt list_at

    def snapshot(self):
        with self.lock:
            return list(self.names), dict(self.data)

    @staticmethod
    def fields_now(entry, now):
        f, t = entry
        f = list(f)
        if f[0] == "Playing" and f[3].strip().isdigit():
            pos = int(f[3]) + int((now - t) * 1e6)
            if f[4].strip().isdigit() and int(f[4]) > 0:
                pos = min(pos, int(f[4]))
            f[3] = str(pos)
        return f

    def stop(self):
        self.alive = False

    def control(self, inst, verb, *args):
        """playerctl-Befehle (play, play-pause, pause, next, previous, position S, shuffle On|Off,
        loop None|Track|Playlist) an eine Session; gibt "" bei Erfolg, sonst None."""
        loop, s = self.loop, self.sessions.get(inst)
        if loop is None or s is None:
            return None

        async def run():
            if verb == "play":
                return await s.try_play_async()
            if verb == "play-pause":
                return await s.try_toggle_play_pause_async()
            if verb == "pause":
                return await s.try_pause_async()
            if verb == "next":
                return await s.try_skip_next_async()
            if verb == "previous":
                return await s.try_skip_previous_async()
            if verb == "position":
                return await s.try_change_playback_position_async(int(float(args[0]) * 1e7))
            if verb == "shuffle":
                return await s.try_change_shuffle_active_async(args[0] == "On")
            if verb == "loop":
                from winrt.windows.media import MediaPlaybackAutoRepeatMode as Mode
                mode = dict(None_=Mode.NONE, Track=Mode.TRACK, Playlist=Mode.LIST)[args[0] if args[0] != "None" else "None_"]
                return await s.try_change_auto_repeat_mode_async(mode)
            return False

        try:
            ok = asyncio.run_coroutine_threadsafe(run(), loop).result(2)
        except Exception as e:
            print("Media-Befehl %s:" % verb, e, file=sys.stderr)
            return None
        return "" if ok else None


# ---------------- Lautstaerke (Core Audio) ----------------
def _endpoint():
    import comtypes
    comtypes.CoInitialize()  # je Thread noetig; mehrfach aufrufen schadet nicht
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    dev = AudioUtilities.GetSpeakers()
    ep = getattr(dev, "EndpointVolume", None)  # neuere pycaw: fertiges Objekt
    if ep is not None:
        return ep
    from comtypes import CLSCTX_ALL
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return iface.QueryInterface(IAudioEndpointVolume)


def volume_get():
    """(links, rechts) in Prozent; Mono-Ausgaben liefern zweimal denselben Wert. None bei Fehler."""
    try:
        ep = _endpoint()
        if ep.GetMute():
            return 0, 0
        n = ep.GetChannelCount()
        if n >= 2:
            return round(ep.GetChannelVolumeLevelScalar(0) * 100), round(ep.GetChannelVolumeLevelScalar(1) * 100)
        v = round(ep.GetMasterVolumeLevelScalar() * 100)
        return v, v
    except Exception as e:
        print("Lautstaerke lesen:", e, file=sys.stderr)
        return None


def volume_set(left, right):
    try:
        ep = _endpoint()
        if ep.GetMute() and max(left, right) > 0:
            ep.SetMute(0, None)
        if ep.GetChannelCount() >= 2:
            ep.SetChannelVolumeLevelScalar(0, left / 100, None)
            ep.SetChannelVolumeLevelScalar(1, right / 100, None)
        else:
            ep.SetMasterVolumeLevelScalar(max(left, right) / 100, None)
    except Exception as e:
        print("Lautstaerke setzen:", e, file=sys.stderr)


# ---------------- Spektrum: WASAPI-Loopback ----------------
class LoopbackSource:
    """Mono-Samples (float32, Bereich wie int16) der Standard-Ausgabe. Bei Stille liefert WASAPI-Loopback gar
    keine Daten - dann gibt read() Nullen, damit die Balken am CYD fallen statt stehen zu bleiben.
    Ausgaben ohne Hardware-Lautstaerke (HDMI, viele USB-Geraete) regelt Windows in Software, und der Loopback
    liefert das schon leiser geregelte Signal. Das rechnet read() wieder heraus, damit das Spektrum wie unter
    Linux (parec vom Monitor) nicht von der Lautstaerke abhaengt."""

    GAIN_MAX = 1000.0  # hoechstens +60 dB, sonst wuerde bei fast 0 % nur Rauschen verstaerkt

    def __init__(self):
        import pyaudiowpatch as pyaudio
        self.pa = pyaudio.PyAudio()
        dev = self.pa.get_default_wasapi_loopback()
        self.rate = int(dev["defaultSampleRate"])
        self.chans = max(1, int(dev["maxInputChannels"]))
        self.q = queue.Queue(maxsize=64)

        def cb(data, frames, info, status):
            s = np.frombuffer(data, dtype="<i2").astype(np.float32)
            if self.chans > 1:
                s = s.reshape(-1, self.chans).mean(axis=1)
            try:
                self.q.put_nowait(s)
            except queue.Full:
                pass
            return (None, pyaudio.paContinue)

        self.stream = self.pa.open(format=pyaudio.paInt16, channels=self.chans, rate=self.rate, input=True,
                                   input_device_index=dev["index"], frames_per_buffer=self.rate // 100,
                                   stream_callback=cb)
        self.buf = np.zeros(0, dtype=np.float32)
        self.gain, self.gain_at = 1.0, 0.0

    def update_gain(self):
        """Verstaerkung = Kehrwert der Software-Lautstaerke; 1, wenn das Geraet selbst regelt."""
        try:
            ep = _endpoint()
            if ep.QueryHardwareSupport() & 1:  # ENDPOINT_HARDWARE_SUPPORT_VOLUME
                self.gain = 1.0
            else:
                self.gain = min(self.GAIN_MAX, 10 ** (-ep.GetMasterVolumeLevel() / 20))
        except Exception as e:
            print("Loopback-Verstaerkung:", e, file=sys.stderr)
            self.gain = 1.0

    def read(self, n):
        """n Samples; wartet hoechstens so lange, wie sie dauern wuerden."""
        deadline = time.time() + n / self.rate
        while len(self.buf) < n:
            try:
                self.buf = np.concatenate([self.buf, self.q.get(timeout=max(0.0, deadline - time.time()))])
            except queue.Empty:
                self.buf = np.concatenate([self.buf, np.zeros(n - len(self.buf), dtype=np.float32)])
        out, self.buf = self.buf[:n], self.buf[n:]
        if time.time() - self.gain_at > 0.5:  # Lautstaerke kann sich jederzeit aendern
            self.gain_at = time.time()
            self.update_gain()
        return out * self.gain if self.gain != 1.0 else out

    def close(self):
        try:
            self.stream.stop_stream()
            self.stream.close()
        finally:
            self.pa.terminate()
