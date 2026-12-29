# CYDamp

Ein Winamp-Nachbau („It really whips the llama's ass") für das **Cheap Yellow Display** (ESP32-2432S028R):
MP3-Player mit Touch-Bedienung, Winamp-Skins und Visualisierung, Ausgabe über den eingebauten Lautsprecher
oder einen Bluetooth-Lautsprecher. Am PC wird der CYD zusätzlich zur Winamp-Fernbedienung für Spotify bzw.
jeden MPRIS-Player unter Linux.

| Hauptfenster mit Playlist | Cover-Ansicht |
|---|---|
| ![Hauptfenster](docs/hauptfenster.png) | ![Cover-Ansicht](docs/cover-ansicht.png) |
| **Now Playing mit Liedtext** | **Liedtext groß** |
| ![Now Playing](docs/now-playing.png) | ![Liedtext](docs/liedtext.png) |
| **Standby-Uhr mit Wetter** | **Vollbild-Visualisierungen** |
| ![Standby](docs/standby.png) | ![Vollbild-Effekte](docs/vollbild-effekte.png) |

<sub>Bildschirminhalt 1:1 aus dem Bildspeicher, mit Demo-Daten (Titel, Cover und Liedtext sind erfunden).
Am Gerät wirken die Farben heller.</sub>

## Funktionen

- **MP3-Player:** spielt MP3s von der SD-Karte (FAT32, beliebige Unterordner).
- **Winamp-Look:** Hauptfenster mit Spektrum bzw. Oszilloskop, Lauftext, Lautstärke, Balance und Playlist.
  Klassische Winamp-Skins (`.wsz`) werden beim Build eingebaut (siehe unten).
- **Vollbild-Visualisierungen**, Cover-Vollansicht mit Liedtext, Standby-Uhr mit Wetter.
- **Audio-Ausgabe:** interner Lautsprecher (DAC an GPIO26) oder Bluetooth-Lautsprecher (A2DP). Die Suche
  pausiert nach 60 s und läuft per Play oder im Menü weiter.
- **Fernsteuerung (Linux):** Titel, Cover, Spektrum, Liedtext und Wetter kommen vom PC; die Knöpfe am CYD
  steuern den Player.
- **Steam-Spiel als Vollbild:** Läuft ein Steam-Spiel, zeigt der CYD dessen Bibliotheksbild mit Logo. Spielt
  Musik, liegt unten eine Leiste mit Titel und Zeit darüber. Tippen öffnet den Player, nach 15 s ohne
  Berührung kommt das Spielbild zurück.

## Hardware

- ESP32-2432S028R („Cheap Yellow Display", ILI9341 320×240, XPT2046 Touch, SD-Slot)
- optional ein kleiner Lautsprecher (z. B. 8 Ω / 2 W) am Lautsprecher-Anschluss

Stimmen Farben oder Touch-Achsen nicht, helfen die Hinweise in `platformio.ini` bzw. die
Touch-Kalibrierung oben in `src/main.cpp`.

## Firmware bauen und flashen

Voraussetzungen: [PlatformIO](https://platformio.org/) und [uv](https://docs.astral.sh/uv/) (für die
Skin-Umwandlung beim Build).

```bash
pio run -t upload
```

### Winamp-Skins

Skins sind nicht im Repository enthalten (fremdes Urheberrecht). Eigene klassische Winamp-Skins (`.wsz`)
in den Ordner `skins/` legen; der Build wandelt sie mit `tools/skin2c.py` in `src/skins_gen.h` um.
Ohne Skins gibt es den eingebauten Look. Getestet mit „Winamp3 Classified" und „Winamp5 Classified".

## Companion-App (Linux und Windows)

`tools/cydamp_tray.py` ist eine Tray-App (PySide6), die die Bridge enthält:

```bash
uv run --script tools/cydamp_tray.py
```

- verbindet sich automatisch, sobald der CYD eingesteckt wird (CH340-Port bzw. unter Windows
  dessen COM-Port; ein zweiter CYD mit anderer Firmware wird an seiner Antwort auf `?` erkannt und übersprungen), oder per WLAN (siehe unten)
- Einstellungen für Anzeige, Audio-Ausgabe, Player, Wetter-Ort und Liedtexte
- **Live-Bildschirm:** zeichnet nach, was der CYD gerade zeigt (ohne Vollbild-Effekte); Klicks wirken
  wie Fingertipps am Gerät. Öffnen per Doppelklick aufs Tray-Icon oder mit `--sim`.
- optionale Spotify-Web-API-Anmeldung (eigene Client-ID, PKCE) für Cover und Infos
- **Ersatz-Cover:** meldet eine Webseite im Browser kein Bild (z. B. manche Webradios), zeigt der CYD das
  Symbol der Seite (Apple-Touch-Icon, großes Favicon auch als SVG, og:image oder `favicon.ico`). Gespeichert
  in `~/.cache/cydamp/siteicons` bzw. `%LOCALAPPDATA%\cydamp\siteicons`. Unter Windows nennen die
  Media-Sitzungen keine Seitenadresse, dort gibt es das Ersatz-Cover nicht.

**Linux:** braucht `playerctl`, `pactl` und `parec` (pipewire-pulse) für Player, Lautstärke und Spektrum.

**Windows (10/11):**

1. [uv](https://docs.astral.sh/uv/) installieren, z. B. `winget install --id=astral-sh.uv -e`.
2. `tools\cydamp_windows.cmd` doppelklicken. Beim ersten Start lädt uv die Pakete (eine Minute), danach
   erscheint das Symbol im Infobereich der Taskleiste.
3. Den CYD einstecken. Fehlt der Treiber für den USB-Seriell-Chip (CH340), holt Windows ihn meist selbst,
   sonst gibt es ihn beim Hersteller WCH.

Unter Windows kommen Titel, Cover und Steuerung aus den Windows-Media-Sitzungen (alles, was im
Lautstärke-Popup von Windows erscheint: Spotify, Browser, VLC, Media Player …), Lautstärke und Balance von der
Standard-Ausgabe, das Spektrum per WASAPI-Loopback. Der Autostart („Beim Anmelden starten") trägt die App für
deinen Benutzer in der Registry ein (`HKCU\…\Run`). Einstellungen liegen in `%APPDATA%\cydamp`, das Log in
`%LOCALAPPDATA%\cydamp\app.log`.

Der Live-Bildschirm nutzt die Schriften aus `.pio/libdeps`, braucht also einmal einen Firmware-Build
(auf demselben Rechner).

### Ohne Kabel: per WLAN

Der CYD kann statt am PC an einem beliebigen USB-Netzteil hängen und die Daten per WLAN bekommen:

1. CYD per USB anschließen, in der App unter **Einstellungen → WLAN** Netzname und Passwort eintragen und
   „Auf den CYD übertragen" klicken. Der CYD kann nur 2,4-GHz-Netze.
2. CYD abziehen und an ein Netzteil stecken. Die App findet ihn nach ein paar Sekunden im WLAN.

Das Passwort bleibt nur auf dem CYD gespeichert. Jede App vergibt einen zufälligen Schlüssel und meldet ihn
an, sobald der CYD per USB an diesem Rechner hängt; nur angemeldete Apps können ihn per WLAN steuern. Der CYD
merkt sich bis zu vier, z. B. Linux und Windows auf demselben PC: einmal per USB anschließen genügt, eingerichtet
wird das WLAN nur einmal. Der CYD meldet sich per UDP-Broadcast (Port 4211), die Verbindung
läuft über TCP-Port 4210 im lokalen Netz. Unter Windows fragt die Firewall beim ersten Mal, ob Python im
privaten Netz empfangen darf – das braucht die Suche.

Grenzen: Flashen geht weiter nur per USB. Bluetooth-Ausgabe am CYD und WLAN teilen sich Funk und Speicher;
spielt der CYD allein über einen Bluetooth-Lautsprecher, schaltet er das WLAN bis zum nächsten Neustart ab.

Weitere Werkzeuge in `tools/`:

- `spotify_bridge.py`: die Bridge allein, ohne Tray
- `screenshot.py`: Bildschirmfoto vom CYD über USB (geht über die laufende App, falls sie den Port hält)
- `pio_bridge.py`: gibt den Port vor dem Flashen frei

## Lizenz

GPL-3.0, siehe [LICENSE](LICENSE). Verwendete Bibliotheken: TFT_eSPI (FreeBSD), ESP8266Audio (GPL-3.0),
ESP32-A2DP (Apache-2.0).
