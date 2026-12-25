#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy"]
# ///
"""Erzeugt die eingebauten Demo-Titel (data/demo*.mp3) fuer Tests ohne SD-Karte.

Drei Chiptune-Tracks im Stil der alten Konsolen-Soundchips (2 Pulskanaele, Dreieck-Bass,
Rauschen fuers Schlagzeug, Arpeggio-Akkorde) plus ein Stereo-Test. Alles eigene Stuecke,
hier synthetisiert und frei verwendbar. 44,1 kHz Stereo, mit lame kodiert.

Start: uv run tools/make_demo.py
"""
import os
import re
import subprocess
import tempfile
import wave

import numpy as np

SR = 44100
FRAME = 1 / 60  # Huellkurven und Arpeggien in "Bildern" wie auf der Konsole
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data")
rng = np.random.default_rng(1985)

NOTE_IDX = dict(C=0, D=2, E=4, F=5, G=7, A=9, B=11)


def midi(name):
    """'C#5' -> MIDI-Nummer"""
    m = re.fullmatch(r"([A-G])([#b]?)(-?\d)", name)
    n = NOTE_IDX[m.group(1)] + (1 if m.group(2) == "#" else -1 if m.group(2) == "b" else 0)
    return n + 12 * (int(m.group(3)) + 1)


def hz(note):
    return 440.0 * 2 ** ((note - 69) / 12)


def pattern(text):
    """Tracker-Zeile: 'A4-2 C5 . E5-3 .-2' -> [(Note|None, Sechzehntel)]"""
    out = []
    for tok in text.split():
        name, _, ln = tok.partition("-") if not tok.startswith(".") else (".", "", tok[2:])
        out.append((None if name == "." else midi(name), int(ln) if ln else 1))
    return out


# ---------------- Klangerzeuger ----------------
def steps(vol, n, decay, sustain):
    """Lautstaerke in 16 Stufen, die pro Bild um 'decay' fallen - der typische Konsolen-Abfall."""
    fr = (np.arange(n) / SR / FRAME).astype(int)
    v = np.maximum(15 - fr * decay, sustain * 15)
    return np.floor(v) / 15 * vol


def pulse(freq, n, duty=0.5, vib=0.0, vib_delay=0.15):
    t = np.arange(n) / SR
    f = np.full(n, freq) if np.isscalar(freq) else freq
    if vib:
        f = f * (1 + vib * np.sin(2 * np.pi * 6 * t) * (t > vib_delay))
    ph = np.cumsum(f) / SR % 1.0
    return np.where(ph < duty, 1.0, -1.0)


def triangle(freq, n):
    """4-Bit-Treppen-Dreieck wie im NES"""
    f = np.full(n, freq) if np.isscalar(freq) else freq
    ph = np.cumsum(f) / SR % 1.0
    tri = 1 - 4 * np.abs(ph - 0.5)
    return np.round((tri + 1) * 7.5) / 7.5 - 1


def noise(n, hold=1):
    """Rauschen mit gehaltenen Werten (hold > 1 = dumpfer)"""
    v = rng.choice([-1.0, 1.0], size=n // hold + 1)
    return np.repeat(v, hold)[:n]


class Song:
    def __init__(self, bpm, bars):
        self.s16 = 60 / bpm / 4  # Sekunden pro Sechzehntel
        self.n = int(bars * 16 * self.s16 * SR) + SR
        self.L = np.zeros(self.n)
        self.R = np.zeros(self.n)

    def at(self, step):
        return int(step * self.s16 * SR)

    def put(self, sig, step, pan=0.0, gain=1.0):
        i = self.at(step)
        sig = sig[: max(0, self.n - i)] * gain
        self.L[i:i + len(sig)] += sig * (1 - max(0, pan))
        self.R[i:i + len(sig)] += sig * (1 + min(0, pan))

    # ---- Instrumente ----
    def kick(self, step, g=1.0):
        n = int(0.16 * SR)
        t = np.arange(n) / SR
        f = 55 + 240 * np.exp(-t * 40)
        self.put(triangle(f, n) * np.exp(-t * 14) + noise(n, 3) * np.exp(-t * 120) * 0.4, step, 0, 0.9 * g)

    def snare(self, step, g=1.0):
        n = int(0.14 * SR)
        t = np.arange(n) / SR
        s = noise(n, 2) * steps(1, n, 1.6, 0) + pulse(220 * np.exp(-t * 8), n) * np.exp(-t * 35) * 0.5
        self.put(s, step, 0.05, 0.42 * g)

    def hat(self, step, open_=False, g=1.0):
        n = int((0.12 if open_ else 0.03) * SR)
        self.put(noise(n) * steps(1, n, 1.2 if open_ else 4, 0), step, -0.25, 0.1 * g)

    def crash(self, step):
        n = int(1.0 * SR)
        self.put(noise(n) * steps(1, n, 0.3, 0), step, 0, 0.13)

    def lead(self, pat, step, vol=0.26, duty=0.25, pan=-0.3, echo=True, octave=0, decay=0.35, sustain=0.55, vib=0.006):
        pos = step
        for note, ln in pattern(pat) if isinstance(pat, str) else pat:
            if note is not None:
                n = int(ln * self.s16 * SR)
                sig = pulse(hz(note + octave), n, duty, vib if ln >= 3 else 0) * steps(1, n, decay, sustain)
                sig[-int(0.008 * SR):] *= np.linspace(1, 0, int(0.008 * SR))
                self.put(sig, pos, pan, vol)
                if echo:  # Echo: drei Sechzehntel spaeter, leiser, andere Seite
                    self.put(sig, pos + 3, -pan, vol * 0.32)
            pos += ln

    def bass(self, notes, step, vol=0.5, ln=2):
        """notes: Liste von MIDI-Nummern oder None, je 'ln' Sechzehntel"""
        for i, note in enumerate(notes):
            if note is None:
                continue
            n = int(ln * self.s16 * SR * 0.92)
            sig = triangle(hz(note), n)
            sig[-200:] *= np.linspace(1, 0, 200)
            self.put(sig, step + i * ln, 0, vol)

    def arp(self, chord, step, sixteenths=16, vol=0.07, pan=0.45, speed=2):
        """Akkord als schnelles Arpeggio (alle 'speed' Bilder der naechste Ton) - der Chiptune-Akkord"""
        n = int(sixteenths * self.s16 * SR)
        fr = (np.arange(n) / SR / (FRAME * speed)).astype(int)
        f = np.array([hz(k) for k in chord])[fr % len(chord)]
        sig = pulse(f, n, 0.125) * steps(1, n, 0.12, 0.45)
        self.put(sig, step, pan, vol)

    def beat(self, bar, kicks=(0, 8, 10), snares=(4, 12), hats=True, open_at=(14,)):
        b = bar * 16
        for k in kicks:
            self.kick(b + k)
        for s in snares:
            self.snare(b + s)
        if hats:
            for h in range(0, 16, 2):
                self.hat(b + h, open_=h in open_at)

    def roll(self, bar, bars=1):
        """Snare-Wirbel, der dichter und lauter wird"""
        b = bar * 16
        for i in range(bars * 16):
            frac = i / (bars * 16)
            if frac < 0.5 and i % 2:
                continue
            self.snare(b + i, 0.4 + 0.6 * frac)
        for k in range(bars * 4):
            self.kick(b + k * 4, 0.7)

    def stereo(self):
        x = np.stack([self.L, self.R], axis=1)
        x = np.tanh(x * 1.1)  # leicht andruecken, damit es knallt
        return x / np.abs(x).max() * 0.92


def chord_notes(root, minor, octave=4):
    r = root % 12 + 12 * (octave + 1)
    return [r, r + (3 if minor else 4), r + 7]


# ---------------- Track 1: Pixel Rush (160 BPM, a-Moll) ----------------
def pixel_rush():
    s = Song(160, 21)
    prog = [("A", True), ("F", False), ("C", False), ("G", False)]
    lead_a = ["A4-2 C5-2 E5-2 A5-2 G5-3 E5 . E5-2 D5",
              "C5-2 A4-2 F5-4 E5-2 C5-2 A4-2 C5-2",
              "E5-2 G5-2 C6-3 B5 A5-2 G5-2 E5-2 G5-2",
              "D5-2 G5-2 B5-2 D6-2 B5-4 A5-2 G5-2"]
    lead_b = ["A5 . A5 G5 A5-2 C6-2 B5 A5 G5-2 E5-2 G5-2",
              "F5 . F5 E5 F5-2 A5-2 G5-2 F5-2 E5-2 C5-2",
              "E5 . E5 D5 E5-2 G5-2 C6-2 B5-2 C6-2 D6-2",
              "B5-4 G5-2 D6-6 .-4"]
    # Aufbau in Takten: Intro 2, A 4, B 4, Break 2, A 4, B 4 (doppelt), Schluss 1
    sections = ["I", "I"] + ["A"] * 4 + ["B"] * 4 + ["K", "K"] + ["A"] * 4 + ["B2"] * 4 + ["E"]
    for bar, sec in enumerate(sections):
        root, minor = prog[bar % 4] if sec != "E" else ("A", True)
        r = midi(root + "2")
        b = bar * 16
        i = (bar - (2 if sec in "AB" else 12)) % 4
        if sec == "E":
            s.kick(b), s.crash(b)
            s.bass([r, None, None, None], b, ln=4)
            s.lead("A5-8", b, duty=0.5, echo=True)
            continue
        if sec == "K":  # Break: nur Arpeggio, Bass liegt, dann Wirbel
            s.arp(chord_notes(midi(root + "4"), minor, 5), b, vol=0.1)
            s.bass([r, None, None, None], b, ln=4)
            if bar == 11:
                s.roll(bar)
            continue
        s.arp(chord_notes(midi(root + "4"), minor), b)
        s.bass([r, r + 12] * 3 + [r + 12, r + 7], b)
        s.beat(bar, hats=True)
        if sec in ("A", "B", "B2") and i == 0:
            s.crash(b)
        if sec == "A":
            s.lead(lead_a[i], b)
        elif sec == "B":
            s.lead(lead_b[i], b)
        elif sec == "B2":
            s.lead(lead_b[i], b, vol=0.22)
            s.lead(lead_b[i], b, vol=0.12, duty=0.5, pan=0.35, octave=-12, echo=False)
    return s.stereo()


# ---------------- Track 2: Llama Overdrive (150 BPM, e-Moll) ----------------
def llama_overdrive():
    s = Song(150, 19)
    prog = [("E", True), ("C", False), ("G", False), ("D", False)]
    lead_a = ["E5-4 G5-2 B5-2 E6-6 D6-2",
              "C6-4 B5-2 G5-2 E5-6 G5-2",
              "D6-4 B5-2 G5-2 D5-4 G5-2 B5-2",
              "A5-6 F#5-2 D5-4 F#5-2 A5-2"]
    lead_b = ["B5 A5 G5 F#5 E5-2 G5-2 B5-2 E6-2 D6-2 B5-2",
              "C6 B5 A5 G5 E5-2 G5-2 C6-2 E6-2 D6-2 C6-2",
              "B5 A5 G5 D5 G5-2 B5-2 D6-2 G6-2 F#6-2 D6-2",
              "E6-4 D6-2 C#6-2 D6-8"]
    sections = ["I", "I"] + ["A"] * 4 + ["B"] * 4 + ["A2"] * 4 + ["B2"] * 4 + ["E"]
    gallop = [0, 2, 3, 4, 6, 7, 8, 10, 11, 12, 14, 15]
    for bar, sec in enumerate(sections):
        root, minor = prog[bar % 4] if sec != "E" else ("E", True)
        r = midi(root + "2")
        b = bar * 16
        i = (bar - 2) % 4
        if sec == "E":
            s.kick(b), s.crash(b)
            s.bass([r], b, ln=8)
            s.lead("E6-8", b, duty=0.5)
            continue
        # Galopp-Bass in Sechzehnteln
        for k in gallop:
            s.bass([r + (12 if k == 8 else 0)], b + k, vol=0.48, ln=1)
        if sec == "I":
            s.beat(bar, kicks=(0, 8), snares=(4, 12) if bar == 0 else (4, 12, 13, 14, 15))
            continue
        s.arp(chord_notes(midi(root + "4"), minor), b, vol=0.06)
        s.beat(bar, kicks=(0, 3, 8, 11), open_at=(6, 14))
        if i == 0:
            s.crash(b)
        if sec == "A":
            s.lead(lead_a[i], b, duty=0.25, vib=0.008)
        elif sec == "B":
            s.lead(lead_b[i], b, duty=0.125)
        elif sec == "A2":  # zweistimmig: Terz darunter auf dem zweiten Kanal
            s.lead(lead_a[i], b, duty=0.25, vib=0.008, vol=0.22)
            s.lead(lead_a[i], b, duty=0.5, pan=0.35, octave=-5, echo=False, vol=0.1)
        else:
            s.lead(lead_b[i], b, duty=0.125, vol=0.22)
            s.lead(lead_b[i], b, duty=0.25, pan=0.35, octave=12, echo=False, vol=0.09)
    return s.stereo()


# ---------------- Track 3: Boss Fight (172 BPM, d-Moll harmonisch) ----------------
def boss_fight():
    s = Song(172, 21)
    prog = [("D2", True), ("A#1", False), ("G1", True), ("A1", False)]
    riff = [0, 0, 12, 0, 11, 0, 10, 0, 8, 0, 7, 0, 6, 0, 7, 10]
    lead_a = ["D5-2 F5-2 A5-2 D6-2 C#6-2 D6-2 E6-2 F6-2",
              "D6-3 C6 A#5-2 F5-2 D5-4 F5-2 A#5-2",
              "G5-2 A#5-2 D6-2 G6-2 F6-2 D6-2 A#5-2 G5-2",
              "A5-2 C#6-2 E6-2 A6-4 G6-2 F6-2 E6-2"]
    lead_b = ["D6 A5 F5 A5 D6 A5 F5 A5 E6 A5 F5 A5 F6 A5 F5 A5",
              "D6 A#5 F5 A#5 D6 A#5 F5 A#5 F6 A#5 F5 A#5 D6 A#5 F5 A#5",
              "D6 A#5 G5 A#5 D6 A#5 G5 A#5 G6 A#5 G5 A#5 D6 A#5 G5 A#5",
              "C#6 A5 E5 A5 C#6 A5 E5 A5 E6-4 A6-4"]
    sections = ["I", "I"] + ["A"] * 4 + ["B"] * 4 + ["K", "K"] + ["A"] * 4 + ["B2"] * 4 + ["E"]
    for bar, sec in enumerate(sections):
        root, minor = prog[bar % 4] if sec != "E" else ("D2", True)
        r = midi(root)
        b = bar * 16
        i = (bar - (2 if bar < 12 else 12)) % 4
        if sec == "E":
            s.kick(b), s.crash(b)
            s.bass([r, None, r + 12, None], b, ln=2)
            s.lead("D6-2 A5-2 D5-4", b, duty=0.5)
            continue
        s.bass([r + k for k in riff], b, vol=0.5, ln=1)
        if sec == "I":
            for h in range(0, 16, 2):
                s.hat(b + h)
            if bar == 1:
                s.roll(bar)
            continue
        if sec == "K":
            s.arp(chord_notes(r, minor, 5), b, vol=0.09, speed=1)
            for h in range(0, 16, 4):
                s.hat(b + h, open_=True)
            if bar == 11:
                s.roll(bar)
            continue
        s.arp(chord_notes(r, minor), b, vol=0.06, speed=1)
        s.beat(bar, kicks=(0, 2, 8, 10), snares=(4, 12), open_at=())
        for h in range(1, 16, 2):
            s.hat(b + h, g=0.6)
        if i == 0:
            s.crash(b)
        if sec == "A":
            s.lead(lead_a[i], b, duty=0.5, vol=0.22)
        elif sec == "B":
            s.lead(lead_b[i], b, duty=0.25, decay=0.8, sustain=0.4, vol=0.24)
        else:
            s.lead(lead_b[i], b, duty=0.25, decay=0.8, sustain=0.4, vol=0.22)
            s.lead(lead_a[i], b, duty=0.5, pan=0.35, echo=False, vol=0.12, octave=-12)
    return s.stereo()


def stereo_test():
    """Ton links, dann rechts, dann beide - zum Pruefen von Kanaelen und Balance"""
    parts = []
    for pan, note in ((-1, 69), (1, 76), (0, 72)):
        for _ in range(3):
            n = int(0.5 * SR)
            sig = pulse(hz(note), n, 0.5) * steps(0.5, n, 0.2, 0.5)
            sig = np.concatenate([sig, np.zeros(int(0.25 * SR))])
            parts.append(np.stack([sig * (pan <= 0), sig * (pan >= 0)], axis=1))
        parts.append(np.zeros((int(0.6 * SR), 2)))
    return np.concatenate(parts)


TRACKS = [
    ("demo1", "Pixel Rush", pixel_rush),
    ("demo2", "Llama Overdrive", llama_overdrive),
    ("demo3", "Boss Fight", boss_fight),
    ("demo4", "Stereo-Test (links, rechts, Mitte)", stereo_test),
]


def main():
    os.makedirs(OUT, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, title, fn) in enumerate(TRACKS, 1):
            x = fn()
            pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
            wav = os.path.join(tmp, name + ".wav")
            with wave.open(wav, "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(SR)
                w.writeframes(pcm.tobytes())
            if os.environ.get("KEEP_WAV"):
                import shutil

                shutil.copy(wav, os.path.join(os.environ["KEEP_WAV"], name + ".wav"))
            mp3 = os.path.join(OUT, name + ".mp3")
            subprocess.run(["lame", "--quiet", "-b", "96", "-m", "j", "--id3v2-only",
                            "--tt", title, "--ta", "CYDamp Demo", "--tl", "CYDamp Chiptunes", "--tn", str(i),
                            wav, mp3], check=True)
            print("%s: %.1f s, %d KB" % (mp3, len(x) / SR, os.path.getsize(mp3) // 1024))


if __name__ == "__main__":
    main()
