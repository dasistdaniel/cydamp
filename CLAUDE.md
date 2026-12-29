# CYDamp – Hinweise für Claude

Winamp-Nachbau für das Cheap Yellow Display (ESP32-2432S028R, ohne PSRAM) plus Companion-App für Linux und
Windows. Überblick für Menschen: `README.md`. Code-Kommentare und Texte sind deutsch (ASCII-Umschreibungen wie
„ae" in Kommentaren, echte Umlaute in Oberflächentexten). Antworten an den Nutzer auf Deutsch.

## Arbeitsregeln

- Nur committen/pushen, wenn der Nutzer es sagt. Keine persönlichen Daten ins Repo (Namen, Orte, Pfade,
  Geräte-/MAC-Adressen, Tokens). Die Spotify-Anmeldung liegt in `spotify_token.json` im Konfig-Ordner – nie
  ausgeben.
- Die Wiedergabe des Nutzers nicht stören: zum Testen keine Musik starten, pausieren, spulen oder die
  Lautstärke ändern, ohne zu fragen. Anzeige-Befehle an den CYD (Ansicht, Skin, Standby) sind in Ordnung;
  danach den vorherigen Zustand wiederherstellen.
- Nur Prozesse beenden, die man selbst gestartet hat. Vor dauerhaften Systemänderungen (Dienste, udev,
  Registry außer dem App-eigenen Autostart) fragen.
- Winamp-Skins (`skins/*.wsz`) und das daraus erzeugte `src/skins_gen.h` stehen unter fremdem Urheberrecht und
  bleiben draußen (`.gitignore`). Ohne Skins baut die Firmware mit dem eingebauten Look.

## Aufbau

- `src/main.cpp` – Firmware (PlatformIO, TFT_eSPI, ESP8266Audio, ESP32-A2DP, TJpg_Decoder). `btout.h`/`btmenu.h`
  Bluetooth-Ausgabe und -Menü, `fullvis.h` Vollbild-Visualisierungen, `gamescreen.h` Steam-Spielbild (JPEG,
  nach 15 s ohne Berührung, Tippen → Player, Musik-Leiste unten), `netlink.h` WLAN-Verbindung zur Bridge
  (alle Ausgaben an die Bridge über `host.print…`, nicht `Serial.print…`: `host` antwortet dorthin, wo zuletzt
  Daten herkamen).
- `tools/skin2c.py` – wandelt `.wsz` beim Build in `src/skins_gen.h` (Hook `tools/pio_skins.py`).
- `tools/spotify_bridge.py` – Bridge PC ↔ CYD (Player, Cover, Spektrum, Liedtext, Wetter). Läuft allein oder in
  der App. Fehlt `mpris:artUrl`, holt `SiteIcons` das Symbol der Seite aus `xesam:url` (Hintergrund-Thread,
  Ergebnis je Seite gemerkt, SVG über `resvg-py`). Texte an den CYD gehen durch `clean()`/`to_cp437()`
  (Gedankenstriche, typografische Anführungszeichen, Akzente → CP437).
- `tools/steamgame.py` – laufendes Steam-Spiel (Linux: `SteamAppId` in `/proc/*/environ`, Windows:
  `HKCU\Software\Valve\Steam\RunningAppID`) und daraus das Vollbild (Bibliotheks-Hero + Logo aus
  `appcache/librarycache`, sonst Steam-CDN; JPEG ≤ 30 KB). Bridge: `game_loop`, Einstellung `steam`.
- `tools/cydamp_tray.py` – Tray-App (PySide6) mit integrierter Bridge, Einstellungen, Live-Bildschirm.
  Start: `uv run --script tools/cydamp_tray.py [--show | --sim]`; Abhängigkeiten im PEP-723-Kopf (Windows-Pakete
  mit `sys_platform`-Bedingung).
- `tools/cydsim.py` – zeichnet den CYD-Bildschirm in numpy nach (gleiche Koordinaten/Schriften wie die
  Firmware; Schriften aus `.pio/libdeps/cyd/TFT_eSPI/Fonts`, braucht also einen Build).
- `tools/cydplat.py` – Ordner und Steuer-Socket für beide Systeme. `tools/media_win.py` – Windows-Backend.
- `tools/screenshot.py` – echtes Bildschirmfoto vom CYD (über die laufende App oder direkt am Port).
- `tools/pio_bridge.py` – PlatformIO-Hook: bittet die App vor dem Flashen, den Port freizugeben.

## Linux vs. Windows (Bridge)

| | Linux | Windows (`media_win.py`) |
|---|---|---|
| Player/Titel/Steuerung | `playerctl` (`PlayerWatch`) | Media-Sessions/GSMTC über pywinrt (`PlayerWatch`, gleiche Felder) |
| Lautstärke/Balance | `pactl` | Core Audio (pycaw) |
| Spektrum | `parec` (`ParecSource`) | WASAPI-Loopback, PyAudioWPatch (`LoopbackSource`) |
| Steuer-Socket | Unix-Socket `$XDG_RUNTIME_DIR/cydamp/ctl.sock` | TCP 127.0.0.1, Port in `%TEMP%\cydamp\ctl.port` |
| Konfig / Log | `~/.config/cydamp`, `~/.cache/cydamp/app.log` | `%APPDATA%\cydamp`, `%LOCALAPPDATA%\cydamp\app.log` |
| Autostart | `~/.config/autostart/cydamp-tray.desktop` | `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` „CYDamp" |

**Stand Windows:** unter Windows 11 echt getestet (`windows-test/windows_test.py` für die Einzelteile, dann die App
mit CYD per USB): Player, Cover, Lautstärke, Spektrum, Liedtext, Wetter, Build/Flashen (`pio`), Simulation,
WLAN-Betrieb und Autostart laufen. Ausgaben ohne Hardware-Lautstärke (HDMI) regelt Windows in Software, der
Loopback ist dann leiser – `LoopbackSource` rechnet das heraus. Fehler landen im Log; der Rest der Bridge läuft
weiter, wenn ein Teil scheitert. Unter `uvw` (Autostart) hängt stdout am NUL-Gerät, das `isatty()` meldet –
`in_terminal()` fragt deshalb nach einer Konsole.

## Serielles Protokoll (460800 Baud, eine Zeile je Nachricht)

PC → CYD: `?` wer bin ich, Antwort `#id\tCYDamp\t<Version>` (`APP_VERSION`; die App nimmt ein USB-Gerät
nur, wenn es sich so meldet – ein zweiter CYD mit z. B. CYDmirror antwortet `#id\tCYDmirror\t…` und wird übersprungen, es
gibt keine udev-Regel/`/dev/cydamp` mehr) · `H` Lebenszeichen · `T\tStatus\tArtist\tTitel\tPos\tLänge\tVol\tShuffle\tLoop\tBal` · `I\tSchlüssel\tWert…`
(Infos) · `P\tAktiv\tName\tP|A|S\tTitel…` (Playerliste) · `L` bzw. `L\tvorige\taktuelle\tnächste` (Liedtext) ·
`E\tTemp\tCode\tText\tMin\tMax\tOrt` (Wetter) · `V <25 Balken> <50 Welle>` (Zeichen '0'+Wert) · `F …` (Vollbild-Daten)
· `C w h n` + n Bytes RGB565 big endian (Cover 112×112) · `D n` + n Bytes JPEG (Steam-Spielbild 320×240,
baseline), `D 0` kein Spiel · `Z unix utc-offset` (Uhr) · `S` Screenshot ·
`Q` Einstellungen abfragen (Antwort `#cfg\tschluessel=wert…`) · `W 0|1` Playlist/Cover · `K n` Skin · `M n` Vis,
`M 3 [n]` Vollbild · `N 0|1|2` Now-Playing · `Y 1` Standby · `B 0|1|-` Audio-Ausgabe · `X` Diagnose ·
`U x y` / `U` virtueller Touch (drücken/ziehen, loslassen) · `J\tSSID\tPasswort\tSchlüssel` WLAN einrichten,
`J` vergessen (samt allen Schlüsseln) · `G <Schlüssel>` App anmelden, Antwort `#paired` (beides nur über USB
angenommen).

`#cfg` enthält auch `gm`/`gmv` (Spielbild sichtbar/vorhanden), `wifi=0|1|2|3` (aus, verbindet, im WLAN, Bridge per WLAN), `wid` (Kennung), `ip`, `wssid`.

WLAN: Der CYD schickt alle 2 s per UDP-Broadcast an Port 4211 `CYDAMP <wid> 4210 <belegt>`. Die Bridge verbindet
per TCP auf 4210, erste Zeile `A <Schlüssel>`, Antwort `#ok` (sonst `#denied`); danach dasselbe Protokoll wie
über USB. Der CYD merkt sich bis zu 4 Schlüssel (NVS `wk0`…`wk3`, neuester zuerst), damit z.B. Linux und
Windows auf demselben PC beide per WLAN dürfen; die Bridge meldet ihren bei jeder USB-Verbindung mit `G` an
(`Bridge.pair`) und übernimmt dabei die `wid`. Schlüssel und `wid` stehen in der App-Konfig (`wlan_key`, `wlan_id`); `wlan_key` nie ausgeben (die
Bridge filtert ihn aus `state`). USB hat Vorrang, ohne USB sucht die App den CYD im WLAN (`Beacons`,
`NetPort` in `spotify_bridge.py`). Bluetooth-Ausgabe schaltet das WLAN ab (`netStop` vor `btStartStack`).
Fehlende NVS-Schlüssel nie mit `prefs.getString` lesen (loggt einen Fehler mitten in die Antwortzeile):
`netPref` bzw. `prefs.isKey`.

CYD → PC: `!befehl` (play, playpause, stop, next, prev, seek S, vol N, bal N, shuffle On|Off,
loop None|Playlist|Track, player I, cover, game, fs) · `#cfg\t…` · `#…` Diagnose · `SCR` + 320×240×2 Bytes Screenshot.

Steuer-Socket der App (eine JSON-Zeile hin/zurück): `state`, `cyd` (`line` an den CYD), `media`, `config`,
`screenshot`, `simshot` (simuliertes Bild als PNG), `release`/`resume` (Port fürs Flashen), `restart`,
`wlan` (`set`, `ssid`, `password` – nur bei USB-Verbindung).
Aus Python: `cydplat.ctl_request(dict(op="state"))`.

## Testen

- Claude-Desktop-App unter Windows: Prozesse aus dem Bash-Werkzeug sehen `%APPDATA%`/`%LOCALAPPDATA%` (und
  HKCU) nur als private Kopie. Eine dort gestartete App hat eigene Einstellungen und ein eigenes Log; für
  echte Tests (Autostart, Konfig) die App im Terminal-Panel starten (`run_in_terminal`).
- Firmware: `pio run` (Build), `pio run -t upload` (die laufende App gibt den Port automatisch frei).
- App-Code statisch: `uvx pyflakes tools/*.py`.
- Simulation gegen das Gerät: `ctl_request(dict(op="simshot", path=...))` und gleich danach
  `tools/screenshot.py` (friert den CYD ~3,5 s ein), dann pixelweise vergleichen. Erwartet ~1 % Abweichung
  (Lauftext/Spektrum zeitversetzt).
- Am Display wirken dunkle Töne viel heller als im Bildspeicher (TN-Panel); der Live-Bildschirm ahmt das per
  Gamma nach (Rechtsklick → Farben).
