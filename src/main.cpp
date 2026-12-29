// CYDamp - "It really whips the llama's ass" auf dem Cheap Yellow Display
// Hardware: ESP32-2432S028R (ILI9341 320x240, XPT2046 Touch, SD-Slot, Lautsprecher an GPIO26)
// MP3s auf die SD-Karte (FAT32) kopieren, beliebige Unterordner.

#include <Arduino.h>
#include <SPI.h>
#include <SD.h>
#include <Preferences.h>
#include <TFT_eSPI.h>
#include <driver/i2s.h>
#include <driver/dac.h>
#include <vector>
#include <algorithm>
#include "AudioFileSourceSD.h"
#include "AudioFileSourceID3.h"
#include "AudioGeneratorMP3.h"
#include "AudioOutputI2S.h"

// ---------------- Pins ----------------
#define SD_SCK 18
#define SD_MISO 19
#define SD_MOSI 23
#define SD_CS 5

// Name und Version fuer die Abfrage "?" (Antwort "#id\tCYDamp\t<Version>"); bei Protokollaenderungen hochzaehlen
#define APP_VERSION "1.0"

#define T_CLK 25
#define T_MOSI 32
#define T_MISO 39
#define T_CS 33
#define T_IRQ 36

// Touch-Kalibrierung (Rohwerte -> Bildschirm). Bei falscher Achse: Werte tauschen.
#define TS_MINX 200
#define TS_MAXX 3700
#define TS_MINY 240
#define TS_MAXY 3800
#define TOUCH_Z_MIN 300

// ---------------- Farben (eingebauter Skin "CYDamp"; Winamp-Skins ueberschreiben sie) ----------------
#define RGB(r, g, b) ((uint16_t)((((r) & 0xF8) << 8) | (((g) & 0xFC) << 3) | ((b) >> 3)))
uint16_t C_FACE, C_FACE_HI, C_FACE_LO, C_BTN, C_BTN_HI, C_BTN_LO, C_BTN_DN, C_ICON, C_TBAR, C_GOLD, C_GOLD_LT;
uint16_t C_LCD, C_LCD_DIM, C_LCD_BG, C_INFO_LAB, C_PL_TXT, C_PL_CUR, C_PL_SEL, C_PL_BG, C_LABEL, C_TRACK;
uint16_t C_VIS_BG, C_VIS_GRID, C_VIS_PEAK, C_OSC[5];

void builtinColors() {
  C_FACE = RGB(44, 44, 62);
  C_FACE_HI = RGB(96, 96, 126);
  C_FACE_LO = RGB(14, 14, 22);
  C_BTN = RGB(168, 168, 188);
  C_BTN_HI = RGB(230, 230, 242);
  C_BTN_LO = RGB(80, 80, 100);
  C_BTN_DN = RGB(130, 130, 150);
  C_ICON = RGB(28, 28, 38);
  C_TBAR = RGB(26, 26, 44);
  C_GOLD = RGB(214, 182, 90);
  C_GOLD_LT = RGB(248, 232, 168);
  C_LCD = RGB(0, 232, 0);
  C_LCD_DIM = RGB(0, 66, 0);
  C_LCD_BG = TFT_BLACK;
  C_INFO_LAB = RGB(0, 150, 0);
  C_PL_TXT = RGB(0, 255, 0);
  C_PL_CUR = RGB(255, 255, 255);
  C_PL_SEL = RGB(0, 0, 198);
  C_PL_BG = TFT_BLACK;
  C_LABEL = RGB(190, 190, 214);
  C_TRACK = RGB(20, 20, 30);
  C_VIS_BG = TFT_BLACK;
  C_VIS_GRID = RGB(20, 20, 20);
  C_VIS_PEAK = RGB(150, 150, 150);
}

// ---------------- Winamp-Skins (aus skins/*.wsz, erzeugt von tools/skin2c.py) ----------------
struct SkinImg {
  uint16_t w, h;
  const uint16_t *px;
};
enum { K_FACE, K_FACE_HI, K_FACE_LO, K_LABEL, K_LCD_BG, K_LCD_TEXT, K_LCD_DIM, K_PL_TEXT, K_PL_CUR, K_PL_BG, K_PL_SEL, K_PL_LAB };
struct Skin {
  const char *name;
  uint16_t col[12];
  uint16_t vis[24];  // viscolor.txt: 0 Hintergrund, 1 Raster, 2..17 Balken oben->unten, 23 Spitzen
  SkinImg title, plTitle, lcdTex;
  SkinImg btn[6], btnDown[6], dig[11];
  SkinImg play, pause, stop;
  SkinImg stereoOn, stereoOff, monoOn, monoOff;
  SkinImg posBg, posThumb, posThumbD;
  SkinImg vol[28], volThumb, volThumbD;
  SkinImg bal[28], balThumb, balThumbD;
  SkinImg shuf[4], rep[4], sbThumb;  // shuf/rep: aus, aus gedrueckt, an, an gedrueckt
  SkinImg btnRow;                    // Knopfleiste aus main.bmp (320 breit, ab y = BTNROW_Y)
};
#define BTNROW_Y 70
#include "skins_gen.h"
const Skin *S = nullptr;  // aktiver Winamp-Skin, nullptr = eingebauter Look
int skinIdx = 0;          // 0 = eingebaut, 1..SKIN_COUNT = SKINS[i-1]

// ---------------- Layout ----------------
#define PX 6
#define PY 16
#define PW 110
#define PH 44
#define VIS_X 11
#define VIS_Y 40
#define VIS_W 100
#define VIS_H 18
#define VIS_BARS 25
#define TB_X 122
#define TB_Y 16
#define TB_W 192
#define TB_H 13
#define VOL_X 122
#define VOL_Y 50
#define VOL_W 120
#define BAL_X 252
#define BAL_W 62
#define SEEK_X 6
#define SEEK_Y 66
#define SEEK_W 308
#define THUMB_W 28
#define PL_TOP 101
#define LIST_X 6
#define LIST_Y 116
#define LIST_W 294
#define LIST_H 120
#define ROW_H 10
#define ROWS (LIST_H / ROW_H)
#define SB_X 302
#define SB_W 12

TFT_eSPI tft;
TFT_eSprite sprVis(&tft);
TFT_eSprite sprTitle(&tft);
SPIClass sdSPI(VSPI);
Preferences prefs;

// ---------------- Gemeinsamer Zustand ----------------
enum { ST_STOP = 0, ST_PLAY = 1, ST_PAUSE = 2 };
enum { C_PLAY_IDX, C_PAUSE, C_STOP, C_SEEK, C_NEXT, C_PREV, C_RESCAN, C_RESTART, C_JINGLE };
struct Msg {
  uint8_t cmd;
  int32_t arg;
};
QueueHandle_t cmdQ;
SemaphoreHandle_t plMutex;
portMUX_TYPE titleMux = portMUX_INITIALIZER_UNLOCKED;

std::vector<String> playlist;
volatile uint32_t playlistVer = 1;
volatile bool sdOk = false;

volatile int curIdx = -1;
volatile uint8_t pstate = ST_STOP;
volatile float posSec = 0, durSec = 0;
volatile int kbps = 0, khz = 0;
volatile bool stereo = false;
char trackTitle[160] = "CYDamp";
volatile uint32_t titleVer = 1;

volatile int volume = 60;
volatile bool shuffleOn = false, repeatOn = true;

// ---------------- Fernsteuer-Modus (Spotify & Co. ueber USB-Bridge) ----------------
// PC -> CYD:  "H" | "T\tStatus\tArtist\tTitel\tPos\tLaenge\tVol\tShuffle\tLoop" | "V <25 Zeichen>" | "S"
// CYD -> PC:  "!play" "!playpause" "!stop" "!next" "!prev" "!seek <s>" "!vol <0-100>" "!shuffle On|Off" "!loop None|Playlist|Track"
volatile bool remoteMode = false;
uint32_t lastHostMsg = 0;
uint32_t remotePosAt = 0;
float remotePos = 0;
int remoteLoop = 0;  // 0 None, 1 Playlist, 2 Track
// Playlist-Fenster im Remote-Modus = Liste der laufenden Player (antippen = steuern)
std::vector<String> remoteRows;
uint32_t remoteRowsVer = 0;
String remoteRowsRaw;
int remoteActive = -1;
int remoteBal = 0;  // -100 links .. 100 rechts
uint32_t userBalAt = 0, userPlayerAt = 0;
std::vector<String> remoteHist;  // gespielte Titel, neuester zuletzt
String remoteLastTrack;

// Playlist-Fenster: Liste oder "Now Playing" (Cover + Infos). Umschalten per Tipp auf die Titelleiste.
#define COVER_W 112
#define COVER_H 112
int plView = 0;  // 0 Liste, 1 Cover + Infos
uint16_t *coverBuf = nullptr;
bool coverValid = false;
uint32_t coverVer = 0;
size_t coverExpect = 0, coverGot = 0;  // laufender Binaer-Empfang
uint32_t coverStartAt = 0;
std::vector<String> infoKV;  // Label, Wert, Label, Wert ... (Paar 0 = Titel, Paar 1 = Interpret)
uint32_t infoVer = 0;
String infoRaw;
uint8_t hostBars[VIS_BARS];
uint32_t hostBarsAt = 0;
#define WAVE_PTS 50  // Oszilloskop-Punkte von der Bridge (je 2 px)
uint8_t hostWave[WAVE_PTS];
bool hostWaveOk = false;
enum { VM_SPECTRUM, VM_SCOPE, VM_OFF, VM_COUNT };
int visMode = VM_SPECTRUM;
uint32_t visGen = 1;  // erhoeht bei Modus-/Skinwechsel -> Vis-Feld neu zeichnen
uint32_t userVolAt = 0, userToggleAt = 0;
int localVolume = 60;
bool localShuffle = false, localRepeat = true;
const char *LOOP_NAMES[3] = {"None", "Playlist", "Track"};

#include "netlink.h"

void hostSend(const char *fmt, ...) {
  char b[64];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(b, sizeof(b), fmt, ap);
  va_end(ap);
  host.print('!');
  host.println(b);
}

#define VIS_N 512
#define FFT_N 256
int16_t visBuf[VIS_N];
volatile uint32_t visPos = 0;

#include "btout.h"

// ---------------- Touch (Bitbang, eigener Bus) ----------------
void touchPinsInit() {
  pinMode(T_CLK, OUTPUT);
  pinMode(T_MOSI, OUTPUT);
  pinMode(T_CS, OUTPUT);
  pinMode(T_MISO, INPUT);
  pinMode(T_IRQ, INPUT);
  digitalWrite(T_CS, HIGH);
  digitalWrite(T_CLK, LOW);
}

static uint16_t xpt(uint8_t cmd) {
  digitalWrite(T_CS, LOW);
  for (int i = 7; i >= 0; i--) {
    digitalWrite(T_MOSI, (cmd >> i) & 1);
    digitalWrite(T_CLK, HIGH);
    delayMicroseconds(1);
    digitalWrite(T_CLK, LOW);
    delayMicroseconds(1);
  }
  uint16_t v = 0;
  for (int i = 0; i < 16; i++) {
    digitalWrite(T_CLK, HIGH);
    delayMicroseconds(1);
    v = (v << 1) | digitalRead(T_MISO);
    digitalWrite(T_CLK, LOW);
    delayMicroseconds(1);
  }
  digitalWrite(T_CS, HIGH);
  return (v >> 3) & 0x0FFF;
}

int lastRawX = 0, lastRawY = 0;
// Virtueller Touch von der Companion-App ("U x y" = druecken/ziehen, "U" = loslassen). Losgelassen wird erst,
// nachdem handleTouch den Druck einmal gesehen hat - sonst ginge ein kurzer Klick zwischen zwei Abfragen verloren.
volatile bool vtActive = false, vtRelease = false, vtSeen = false;
volatile int vtX = 0, vtY = 0;
bool readTouch(int &x, int &y) {
  if (vtActive) {
    if (vtRelease && vtSeen) {
      vtActive = false;
      return false;
    }
    vtSeen = true;
    x = vtX;
    y = vtY;
    return true;
  }
  int z = (int)xpt(0xB0) + 4095 - (int)xpt(0xC0);
  if (z < TOUCH_Z_MIN) return false;
  int32_t sx = 0, sy = 0;
  for (int i = 0; i < 4; i++) {
    sx += xpt(0x90);
    sy += xpt(0xD0);
  }
  int rx = sx / 4, ry = sy / 4;
  // nochmal Druck pruefen, sonst Muell beim Loslassen
  z = (int)xpt(0xB0) + 4095 - (int)xpt(0xC0);
  if (z < TOUCH_Z_MIN) return false;
  lastRawX = rx;
  lastRawY = ry;
  x = constrain(map(rx, TS_MINX, TS_MAXX, 0, 320), 0, 319);
  y = constrain(map(ry, TS_MINY, TS_MAXY, 0, 240), 0, 239);
  return true;
}

// ---------------- Audio-Ausgabe ----------------
class CydOut : public AudioOutputI2S {
 public:
  CydOut() : AudioOutputI2S(0, AudioOutputI2S::INTERNAL_DAC) {}
  volatile uint32_t samples = 0;
  int rate() { return hertz; }
  int chans() { return channels; }
  bool begin() override {
    bool ok = AudioOutputI2S::begin(true);
    // Nur DAC2 (GPIO26 -> Verstaerker). GPIO25 brauchen wir fuer den Touch.
    i2s_set_dac_mode(I2S_DAC_CHANNEL_LEFT_EN);
    dac_output_disable(DAC_CHANNEL_1);
    touchPinsInit();
    return ok;
  }
  // Bluetooth: auf 44,1 kHz umrechnen (linear), Stereo, Lautstaerke per Software
  bool btActive = false;
  float rsPhase = 0;
  int16_t rsL = 0, rsR = 0;
  int32_t volGainQ16 = 65536;  // Lautstaerke als Faktor x/65536 (siehe setVolume)
  void setVolume(int v);
  bool ConsumeSample(int16_t s[2]) override {
    if (btConnected()) {
      if (!btActive) {
        i2s_zero_dma_buffer(I2S_NUM_0);  // interner Lautsprecher still
        btActive = true;
        rsPhase = 0;
      }
      if (btFree() < 8) return false;  // Puffer voll: Decoder versucht es gleich nochmal
      int16_t ms[2] = {s[0], s[1]};
      MakeSampleStereo16(ms);
      int16_t l = (int16_t)((ms[0] * volGainQ16) >> 16), r = (int16_t)((ms[1] * volGainQ16) >> 16);
      if (hertz == 44100 || hertz == 0) {
        btPush(l, r);
      } else {
        float step = hertz / 44100.0f;
        while (rsPhase < 1.0f) {
          btPush(rsL + (int16_t)((l - rsL) * rsPhase), rsR + (int16_t)((r - rsR) * rsPhase));
          rsPhase += step;
        }
        rsPhase -= 1.0f;
      }
      rsL = l;
      rsR = r;
      samples++;
      return true;
    }
    btActive = false;
    // Lautstaerke hier fein aufgeloest anwenden; die Bibliothek laeuft mit Verstaerkung 1 (64/64 = unveraendert)
    int16_t g[2] = {(int16_t)((s[0] * volGainQ16) >> 16), (int16_t)((s[1] * volGainQ16) >> 16)};
    if (!AudioOutputI2S::ConsumeSample(g)) return false;
    int16_t m = (channels == 2) ? (int16_t)(((int32_t)s[0] + s[1]) / 2) : s[0];
    visBuf[visPos & (VIS_N - 1)] = m;
    visPos++;
    samples++;
    return true;
  }
};

CydOut *out;
AudioGeneratorMP3 *mp3;
AudioFileSource *fsrc = nullptr;  // SD-Datei

AudioFileSourceID3 *id3 = nullptr;
uint32_t fileSize = 0, startPos = 0;
char tagArtist[64], tagTitle[64];

// Lautstaerke gleichmaessig in dB, 0,6 dB je Prozent (100 % = 0 dB, nie lauter als das Original, 1 % = -59 dB),
// fein aufgeloest fuer Bluetooth und eingebauten Lautsprecher. Amplify() der Bibliothek kennt nur 1/64-Stufen
// (die leiseste ist schon -36 dB) - sie bleibt auf 1, die Lautstaerke rechnet ConsumeSample selbst.
void CydOut::setVolume(int v) {
  SetGain(1.0f);
  volGainQ16 = v <= 0 ? 0 : (int32_t)(powf(10.0f, -0.03f * (100 - v)) * 65536.0f);
}

String baseName(const String &p) {
  int s = p.lastIndexOf('/');
  String n = p.substring(s + 1);
  int d = n.lastIndexOf('.');
  if (d > 0) n = n.substring(0, d);
  return n;
}

void setTitle(const char *t) {
  portENTER_CRITICAL(&titleMux);
  strlcpy(trackTitle, t, sizeof(trackTitle));
  titleVer++;
  portEXIT_CRITICAL(&titleMux);
}

void composeTitle() {
  char buf[160];
  String name;
  xSemaphoreTake(plMutex, portMAX_DELAY);
  if (curIdx >= 0 && curIdx < (int)playlist.size()) name = baseName(playlist[curIdx]);
  xSemaphoreGive(plMutex);
  if (tagTitle[0] && tagArtist[0])
    snprintf(buf, sizeof(buf), "%d. %s - %s", curIdx + 1, tagArtist, tagTitle);
  else if (tagTitle[0])
    snprintf(buf, sizeof(buf), "%d. %s", curIdx + 1, tagTitle);
  else
    snprintf(buf, sizeof(buf), "%d. %s", curIdx + 1, name.c_str());
  setTitle(buf);
}

// ID3-Texte in ASCII wandeln (UTF-16 mit BOM wird grob entpackt)
void tagToAscii(char *dst, size_t n, bool uni, const char *s) {
  size_t o = 0;
  if (uni) {
    const uint8_t *b = (const uint8_t *)s;
    int i = 0;
    bool be = false;
    if (b[0] == 0xFE && b[1] == 0xFF) { be = true; i = 2; }
    else if (b[0] == 0xFF && b[1] == 0xFE) { i = 2; }
    for (; i + 1 < 63 && o < n - 1; i += 2) {
      uint8_t lo = be ? b[i + 1] : b[i], hi = be ? b[i] : b[i + 1];
      if (lo == 0 && hi == 0) break;
      if (hi != 0) { dst[o++] = '?'; continue; }
      if (lo < 32) break;
      dst[o++] = lo < 127 ? lo : '?';
    }
  } else {
    for (; *s && o < n - 1; s++) {
      uint8_t c = *s;
      if (c >= 32 && c < 127) dst[o++] = c;
      else if (c >= 0xC0) dst[o++] = '?';
    }
  }
  dst[o] = 0;
  while (o > 0 && dst[o - 1] == ' ') dst[--o] = 0;
}

void metaCB(void *, const char *type, bool uni, const char *str) {
  if (!strcmp(type, "Title")) tagToAscii(tagTitle, sizeof(tagTitle), uni, str);
  else if (!strcmp(type, "Performer")) tagToAscii(tagArtist, sizeof(tagArtist), uni, str);
  else return;
  composeTitle();
}

void stopTrack() {
  if (mp3->isRunning()) mp3->stop();
  btFlush();
  delete id3;
  id3 = nullptr;
  delete fsrc;
  fsrc = nullptr;
  pstate = ST_STOP;
  posSec = 0;
}

int plSize() {
  xSemaphoreTake(plMutex, portMAX_DELAY);
  int n = playlist.size();
  xSemaphoreGive(plMutex);
  return n;
}

void startTrack(int idx) {
  stopTrack();
  int n = plSize();
  if (idx < 0 || idx >= n) return;
  String path;
  xSemaphoreTake(plMutex, portMAX_DELAY);
  path = playlist[idx];
  xSemaphoreGive(plMutex);

  curIdx = idx;
  tagArtist[0] = tagTitle[0] = 0;
  durSec = 0;
  kbps = 0;
  composeTitle();

  fsrc = new AudioFileSourceSD(path.c_str());
  if (!fsrc->isOpen()) {
    host.printf("Kann %s nicht oeffnen\n", path.c_str());
    stopTrack();
    return;
  }
  fileSize = fsrc->getSize();
  id3 = new AudioFileSourceID3(fsrc);
  id3->RegisterMetadataCB(metaCB, nullptr);
  out->samples = 0;
  out->setVolume(volume);
  if (!mp3->begin(id3, out)) {
    host.println("MP3 begin fehlgeschlagen");
    stopTrack();
    return;
  }
  startPos = fsrc->getPos();
  if (startPos > 4096) startPos -= 2048;  // grob: Decoder-Puffer abziehen
  else startPos = 0;
  pstate = ST_PLAY;
  host.printf("Spiele %d: %s\n", idx + 1, path.c_str());
}

void nextTrack(bool userPressed) {
  int n = plSize();
  if (n == 0) return;
  int i;
  if (shuffleOn && n > 1) {
    do i = random(n); while (i == curIdx);
  } else {
    i = curIdx + 1;
    if (i >= n) {
      if (!userPressed && !repeatOn) {
        stopTrack();
        return;
      }
      i = 0;
    }
  }
  startTrack(i);
}

void prevTrack() {
  int n = plSize();
  if (n == 0) return;
  if (posSec > 3 && curIdx >= 0) {
    startTrack(curIdx);
    return;
  }
  startTrack(curIdx <= 0 ? n - 1 : curIdx - 1);
}

void scanDir(File dir, int depth, std::vector<String> &list) {
  while (list.size() < 1000) {
    File f = dir.openNextFile();
    if (!f) break;
    String name = f.name();
    String path = f.path();
    if (name.startsWith(".")) { f.close(); continue; }
    if (f.isDirectory()) {
      if (depth < 5) scanDir(f, depth + 1, list);
    } else {
      String l = name;
      l.toLowerCase();
      if (l.endsWith(".mp3")) list.push_back(path);
    }
    f.close();
  }
}

void rescan() {
  stopTrack();
  curIdx = -1;
  std::vector<String> list;
  SD.end();
  sdOk = SD.begin(SD_CS, sdSPI, 25000000);
  if (sdOk) {
    File root = SD.open("/");
    if (root) scanDir(root, 0, list);
    root.close();
    std::sort(list.begin(), list.end(), [](const String &a, const String &b) {
      String x = a, y = b;
      x.toLowerCase();
      y.toLowerCase();
      return x < y;
    });
  }
  xSemaphoreTake(plMutex, portMAX_DELAY);
  playlist.swap(list);
  playlistVer++;
  xSemaphoreGive(plMutex);
  host.printf("SD %s, %d MP3s\n", sdOk ? "ok" : "FEHLT", (int)playlist.size());
  if (!sdOk) setTitle("Keine SD-Karte - MP3s auf eine FAT32-Karte kopieren");
  else if (playlist.empty()) setTitle("Keine MP3s auf der SD-Karte");
  else setTitle("CYDamp - PLAY druecken oder Titel antippen");
}

void updateStats() {
  int r = out->rate();
  if (r <= 0) return;
  float s = out->samples / (float)r;
  posSec = s;
  khz = (r + 500) / 1000;
  stereo = out->chans() == 2;
  if (s > 1.5f && fsrc) {
    uint32_t pos = fsrc->getPos();
    if (pos > startPos) {
      float br = (pos - startPos) * 8.0f / s;
      kbps = (int)(br / 1000 + 0.5f);
      if (br > 0) durSec = (fileSize - startPos) * 8.0f / br;
    }
  }
}

// Easter Egg: kurzer Lama-Jingle (eigene Melodie, Pulswelle wie beim SID), nur wenn lokal nichts spielt
void playJingle() {
  if (pstate != ST_STOP) return;
  // Frequenz Hz (0 = Pause), Dauer ms; zum Schluss ein "Peitschen"-Glissando
  static const int16_t NOTES[][2] = {{523, 100}, {659, 100}, {784, 100}, {1047, 200}, {0, 70},
                                     {784, 100}, {1047, 300}, {0, 90}};
  const int rate = 22050;
  out->begin();
  out->SetRate(rate);
  out->SetBitsPerSample(16);
  out->SetChannels(2);
  auto put = [](int16_t v) {
    int16_t smp[2] = {v, v};
    while (!out->ConsumeSample(smp)) vTaskDelay(1);
  };
  uint32_t ph = 0;  // Phase 16.16
  for (auto &n : NOTES) {
    int len = rate * n[1] / 1000;
    for (int i = 0; i < len; i++) {
      int16_t v = 0;
      if (n[0]) {
        ph += (uint32_t)n[0] * 65536u / rate;
        int env = 5000 - 3500 * i / len;  // leicht abklingend
        v = (ph & 0xFFFF) < 0x4000 ? env : -env;  // 25 % Tastgrad
      }
      put(v);
    }
  }
  int len = rate / 4;
  for (int i = 0; i < len; i++) {
    int f = 300 + 1700 * i / len;
    ph += (uint32_t)f * 65536u / rate;
    put((ph & 0xFFFF) < 0x8000 ? 3500 : -3500);
  }
  for (int i = 0; i < rate / 10; i++) put(0);
  vTaskDelay(150);  // DMA-Puffer ausspielen lassen
  out->stop();
}

void audioTask(void *) {
  rescan();
  uint32_t lastStat = 0;
  for (;;) {
    Msg m;
    while (xQueueReceive(cmdQ, &m, 0) == pdTRUE) {
      switch (m.cmd) {
        case C_PLAY_IDX: startTrack(m.arg); break;
        case C_RESTART: startTrack(curIdx >= 0 ? curIdx : 0); break;
        case C_PAUSE:
          if (pstate == ST_PLAY) {
            pstate = ST_PAUSE;
            i2s_zero_dma_buffer(I2S_NUM_0);
          } else if (pstate == ST_PAUSE) {
            pstate = ST_PLAY;
          }
          break;
        case C_STOP: stopTrack(); break;
        case C_NEXT: nextTrack(true); break;
        case C_PREV: prevTrack(); break;
        case C_RESCAN: rescan(); break;
        case C_JINGLE: playJingle(); break;
        case C_SEEK:
          if (pstate != ST_STOP && id3 && durSec > 0) {
            float f = m.arg / 1000.0f;
            uint32_t target = startPos + (uint32_t)((fileSize - startPos) * f);
            id3->seek(target, SEEK_SET);
            out->samples = (uint32_t)(f * durSec * out->rate());
            posSec = f * durSec;
            btFlush();
          }
          break;
      }
    }
    if (pstate == ST_PLAY && mp3->isRunning()) {
      if (!mp3->loop()) {
        stopTrack();
        nextTrack(false);
      }
      if (millis() - lastStat > 200) {
        lastStat = millis();
        updateStats();
      }
      vTaskDelay(1);
    } else {
      vTaskDelay(10);
    }
  }
}

void send(uint8_t c, int32_t a = 0) {
  Msg m = {c, a};
  xQueueSend(cmdQ, &m, 0);
}

// ---------------- Zeichnen ----------------
void bevel(int x, int y, int w, int h, uint16_t hi, uint16_t lo) {
  tft.drawFastHLine(x, y, w, hi);
  tft.drawFastVLine(x, y, h, hi);
  tft.drawFastHLine(x, y + h - 1, w, lo);
  tft.drawFastVLine(x + w - 1, y, h, lo);
}

void titleBar(int y, const char *txt) {
  if (S) {
    if (y == 0) {
      // Original-Titelleiste des Skins (auf 320 px gestreckt), 14 px hoch
      tft.pushImage(0, 0, S->title.w, S->title.h, S->title.px);
    } else {
      // Playlist: Streifenmuster der Titelleiste, Text in Fensterfarbe
      tft.pushImage(0, y, S->plTitle.w, S->plTitle.h, S->plTitle.px);
      int tw = strlen(txt) * 6;
      int tx = (320 - tw) / 2;
      tft.fillRect(tx - 4, y + 1, tw + 8, 10, C_FACE);
      tft.setTextFont(1);
      tft.setTextColor(C_LABEL, C_FACE);
      tft.drawString(txt, tx, y + 2);
    }
    return;
  }
  tft.fillRect(0, y, 320, 12, C_TBAR);
  int tw = strlen(txt) * 6;
  int tx = (320 - tw) / 2;
  for (int yy = y + 3; yy <= y + 8; yy += 2) {
    tft.drawFastHLine(4, yy, tx - 10, C_GOLD);
    tft.drawFastHLine(tx + tw + 6, yy, 300 - (tx + tw + 6), C_GOLD);
  }
  tft.setTextFont(1);
  tft.setTextColor(C_GOLD_LT, C_TBAR);
  tft.drawString(txt, tx, y + 2);
  // Fenster-Knoepfe
  for (int i = 0; i < 2; i++) {
    int bx = 296 + i * 10;
    tft.fillRect(bx, y + 2, 8, 8, C_BTN);
    bevel(bx, y + 2, 8, 8, C_BTN_HI, C_BTN_LO);
  }
  tft.drawLine(307, y + 4, 311, y + 8, C_ICON);
  tft.drawLine(311, y + 4, 307, y + 8, C_ICON);
  tft.drawFastHLine(298, y + 7, 4, C_ICON);
}

void recessed(int x, int y, int w, int h, uint16_t fill) {
  tft.fillRect(x, y, w, h, fill);
  bevel(x - 1, y - 1, w + 2, h + 2, C_FACE_LO, C_FACE_HI);
}

void blit(const SkinImg &im, int x, int y) {
  if (im.px) tft.pushImage(x, y, im.w, im.h, im.px);
}

// Display-Hintergrund: beim Skin die Textur aus main.bmp (am Bildschirmraster ausgerichtet), sonst Farbe
bool lcdTextured() { return S && S->lcdTex.px; }

void fillLcd(int x, int y, int w, int h) {
  if (!lcdTextured()) {
    tft.fillRect(x, y, w, h, C_LCD_BG);
    return;
  }
  const SkinImg &t = S->lcdTex;
  tft.setViewport(x, y, w, h, true);
  for (int ty = -(y % t.h); ty < h; ty += t.h)
    for (int tx = -(x % t.w); tx < w; tx += t.w) tft.pushImage(tx, ty, t.w, t.h, t.px);
  tft.resetViewport();
}

void fillSpriteLcd(TFT_eSprite &spr, int sx, int sy) {
  if (!lcdTextured()) {
    spr.fillSprite(C_LCD_BG);
    return;
  }
  const SkinImg &t = S->lcdTex;
  for (int ty = -(sy % t.h); ty < spr.height(); ty += t.h)
    for (int tx = -(sx % t.w); tx < spr.width(); tx += t.w) spr.pushImage(tx, ty, t.w, t.h, (uint16_t *)t.px);
}

void recessedLcd(int x, int y, int w, int h) {
  fillLcd(x, y, w, h);
  bevel(x - 1, y - 1, w + 2, h + 2, C_FACE_LO, C_FACE_HI);
}

// LCD-Text: auf Textur ohne Hintergrund zeichnen, sonst mit (flackerfrei)
void lcdTextColor(uint16_t fg) {
  if (lcdTextured()) tft.setTextColor(fg);
  else tft.setTextColor(fg, C_LCD_BG);
}

enum { B_PREV, B_PLAY, B_PAUSE, B_STOP, B_NEXT, B_EJECT, B_SHUF, B_REP, B_COUNT };
struct Btn {
  int16_t x, y, w, h;
};
const Btn btns[B_COUNT] = {{6, 78, 26, 18},  {32, 78, 26, 18},  {58, 78, 26, 18},   {84, 78, 26, 18},
                           {110, 78, 26, 18}, {142, 80, 22, 14}, {174, 80, 50, 14}, {228, 80, 34, 14}};
// Mit Skin: wo die Knopfbilder auf der Knopfleiste btnRow liegen (skin2c.py streckt sie passend dazu).
// Getippt wird weiter auf den btns-Flaechen.
const Btn skinBtns[B_COUNT] = {{7, 78, 23, 18},   {33, 78, 23, 18},  {59, 78, 23, 18},  {85, 78, 23, 18},
                               {112, 78, 22, 18}, {142, 79, 22, 16}, {182, 79, 47, 15}, {228, 79, 28, 15}};
bool skinRow() { return S && S->btnRow.px; }

// Ausschnitt der Knopfleiste zuruecksetzen (Zeile fuer Zeile, pushImage kennt keinen Zeilenabstand)
void btnRowRestore(int x, int y, int w, int h) {
  const SkinImg &r = S->btnRow;
  for (int yy = y; yy < y + h; yy++) {
    int ry = yy - BTNROW_Y;
    if (ry >= 0 && ry < r.h) tft.pushImage(x, yy, w, 1, (uint16_t *)r.px + ry * r.w + x);
  }
}

void drawButton(int i, bool down) {
  const Btn &b = skinRow() ? skinBtns[i] : btns[i];
  if (skinRow()) {
    const SkinImg *im;
    if (i < 6) im = down ? &S->btnDown[i] : &S->btn[i];
    else {
      bool on = (i == B_SHUF) ? shuffleOn : repeatOn;
      int k = (on ? 2 : 0) + (down ? 1 : 0);
      im = (i == B_SHUF) ? &S->shuf[k] : &S->rep[k];
    }
    blit(*im, b.x, b.y);
    if (i == B_REP) {  // Titel wiederholen: kleine "1" neben Repeat
      btnRowRestore(b.x + b.w + 1, b.y + 4, 6, 8);
      if (remoteMode && remoteLoop == 2) {
        tft.setTextFont(1);
        tft.setTextColor(C_LABEL);
        tft.drawString("1", b.x + b.w + 1, b.y + 4);
      }
    }
    return;
  }
  if (S) {
    const SkinImg *im;
    bool one = (i == B_REP) && remoteMode && remoteLoop == 2;
    if (i < 6) im = down ? &S->btnDown[i] : &S->btn[i];
    else {
      bool on = (i == B_SHUF) ? shuffleOn : repeatOn;
      int k = (on ? 2 : 0) + (down ? 1 : 0);
      im = (i == B_SHUF) ? &S->shuf[k] : &S->rep[k];
    }
    tft.fillRect(b.x - 1, b.y - 1, b.w + 2, b.h + 2, C_FACE);
    int ix = (i >= 6) ? b.x : b.x + (b.w - im->w) / 2;
    int iy = b.y + (b.h - im->h) / 2;
    blit(*im, ix, iy);
    if (one) {  // Titel wiederholen: kleine "1" neben Repeat
      tft.setTextFont(1);
      tft.setTextColor(C_LABEL, C_FACE);
      tft.drawString("1", ix + im->w + 1, iy + 4);
    }
    return;
  }
  uint16_t face = down ? C_BTN_DN : C_BTN;
  tft.fillRect(b.x, b.y, b.w, b.h, face);
  if (down) bevel(b.x, b.y, b.w, b.h, C_BTN_LO, C_BTN_HI);
  else bevel(b.x, b.y, b.w, b.h, C_BTN_HI, C_BTN_LO);
  tft.drawRect(b.x - 1, b.y - 1, b.w + 2, b.h + 2, C_FACE_LO);
  int o = down ? 1 : 0;
  int cx = b.x + b.w / 2 + o, cy = b.y + b.h / 2 + o;
  switch (i) {
    case B_PREV:
      tft.fillRect(cx - 6, cy - 4, 2, 9, C_ICON);
      tft.fillTriangle(cx - 4, cy, cx + 1, cy - 4, cx + 1, cy + 4, C_ICON);
      tft.fillTriangle(cx + 1, cy, cx + 6, cy - 4, cx + 6, cy + 4, C_ICON);
      break;
    case B_PLAY: tft.fillTriangle(cx - 3, cy - 5, cx - 3, cy + 5, cx + 4, cy, C_ICON); break;
    case B_PAUSE:
      tft.fillRect(cx - 4, cy - 4, 3, 9, C_ICON);
      tft.fillRect(cx + 1, cy - 4, 3, 9, C_ICON);
      break;
    case B_STOP: tft.fillRect(cx - 4, cy - 4, 9, 9, C_ICON); break;
    case B_NEXT:
      tft.fillTriangle(cx + 4, cy, cx - 1, cy - 4, cx - 1, cy + 4, C_ICON);
      tft.fillTriangle(cx - 1, cy, cx - 6, cy - 4, cx - 6, cy + 4, C_ICON);
      tft.fillRect(cx + 5, cy - 4, 2, 9, C_ICON);
      break;
    case B_EJECT:
      tft.fillTriangle(cx - 5, cy + 1, cx + 5, cy + 1, cx, cy - 4, C_ICON);
      tft.fillRect(cx - 5, cy + 3, 11, 2, C_ICON);
      break;
    case B_SHUF:
    case B_REP: {
      bool on = (i == B_SHUF) ? shuffleOn : repeatOn;
      bool one = (i == B_REP) && remoteMode && remoteLoop == 2;  // Titel wiederholen
      tft.fillRect(b.x + 4 + o, cy - 2, 4, 4, one ? RGB(240, 200, 0) : on ? C_LCD : C_LCD_DIM);
      tft.setTextFont(1);
      tft.setTextColor(C_ICON, face);
      tft.drawString(i == B_SHUF ? "SHUF" : one ? "REP1" : "REP ", b.x + 12 + o, cy - 3);
      break;
    }
  }
}

void drawSkin() {
  tft.fillScreen(C_FACE);
  bevel(0, 12, 320, PL_TOP - 12, C_FACE_HI, C_FACE_LO);
  titleBar(0, "WINAMP");

  recessedLcd(PX, PY, PW, PH);
  recessedLcd(TB_X, TB_Y, TB_W, TB_H);

  // Info-Zeile
  tft.setTextFont(1);
  recessedLcd(TB_X, 33, 20, 10);
  tft.setTextColor(C_LABEL, C_FACE);
  tft.drawString("kbps", TB_X + 24, 34);
  recessedLcd(178, 33, 14, 10);
  tft.drawString("kHz", 196, 34);

  if (skinRow()) blit(S->btnRow, 0, BTNROW_Y);  // bringt das Logo des Skins mit
  for (int i = 0; i < B_COUNT; i++) drawButton(i, false);

  // kleines Logo
  if (!skinRow()) {
    tft.setTextColor(S ? C_LABEL : C_GOLD, C_FACE);
    tft.drawString("CYDamp", 272, 84);
  }

  titleBar(PL_TOP, "WINAMP PLAYLIST");
  tft.fillRect(0, PL_TOP + 12, 320, 240 - PL_TOP - 12, C_FACE);
  bevel(0, PL_TOP + 12, 320, 240 - PL_TOP - 12, C_FACE_HI, C_FACE_LO);
  recessed(LIST_X, LIST_Y, LIST_W, LIST_H, C_PL_BG);
}

const uint8_t SEG[10] = {0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F};
void drawDigit(int x, int y, int d, uint16_t on, uint16_t off) {
  const int w = 10, h = 17, t = 2, hh = h / 2;
  uint8_t m = (d < 0) ? 0 : SEG[d];
  tft.fillRect(x + 1, y, w - 2, t, (m & 0x01) ? on : off);
  tft.fillRect(x + w - t, y + 1, t, hh - 1, (m & 0x02) ? on : off);
  tft.fillRect(x + w - t, y + hh + 1, t, hh - 1, (m & 0x04) ? on : off);
  tft.fillRect(x + 1, y + h - t, w - 2, t, (m & 0x08) ? on : off);
  tft.fillRect(x, y + hh + 1, t, hh - 1, (m & 0x10) ? on : off);
  tft.fillRect(x, y + 1, t, hh - 1, (m & 0x20) ? on : off);
  tft.fillRect(x + 1, y + hh - 1, w - 2, t, (m & 0x40) ? on : off);
}

void drawTime(int sec, bool blank) {
  int mm = min(sec / 60, 99), ss = sec % 60;
  if (S) {
    // Ziffern aus numbers.bmp (9x13), Index 10 = leer
    const int y = 22;
    int d[4] = {mm / 10, mm % 10, ss / 10, ss % 10};
    const int xs[4] = {36, 48, 66, 78};
    for (int i = 0; i < 4; i++) blit(S->dig[blank ? 10 : d[i]], xs[i], y);
    fillLcd(59, y, 5, 13);
    if (!blank) {
      tft.fillRect(60, y + 3, 2, 2, C_LCD);
      tft.fillRect(60, y + 8, 2, 2, C_LCD);
    }
    return;
  }
  uint16_t on = C_LCD, off = RGB(0, 24, 0);
  if (blank) on = off;
  drawDigit(36, 20, mm / 10, on, off);
  drawDigit(48, 20, mm % 10, on, off);
  tft.fillRect(61, 24, 2, 2, on);
  tft.fillRect(61, 31, 2, 2, on);
  drawDigit(66, 20, ss / 10, on, off);
  drawDigit(78, 20, ss % 10, on, off);
}

void drawStateIcon(uint8_t st) {
  if (S) {
    fillLcd(10, 21, 10, 10);
    blit(st == ST_PLAY ? S->play : st == ST_PAUSE ? S->pause : S->stop, 10, 22);
    return;
  }
  tft.fillRect(10, 21, 10, 10, TFT_BLACK);
  if (st == ST_PLAY) tft.fillTriangle(11, 21, 11, 29, 18, 25, C_LCD);
  else if (st == ST_PAUSE) {
    tft.fillRect(11, 22, 3, 7, RGB(230, 200, 0));
    tft.fillRect(16, 22, 3, 7, RGB(230, 200, 0));
  } else tft.fillRect(11, 22, 7, 7, RGB(220, 40, 20));
}

void drawInfo() {
  tft.setTextFont(1);
  char b[8];
  fillLcd(TB_X, 33, 20, 10);
  fillLcd(178, 33, 14, 10);
  lcdTextColor(C_LCD);
  if (pstate != ST_STOP && kbps > 0) {
    snprintf(b, sizeof(b), "%3d", min((int)kbps, 999));
    tft.drawString(b, TB_X + 1, 34);
  }
  if (pstate != ST_STOP && khz > 0) {
    snprintf(b, sizeof(b), "%2d", min((int)khz, 99));
    tft.drawString(b, 179, 34);
  }
  bool active = pstate != ST_STOP;
  if (S) {
    tft.fillRect(230, 32, 60, 12, C_FACE);
    blit(active && !stereo ? S->monoOn : S->monoOff, 230, 32);
    blit(active && stereo ? S->stereoOn : S->stereoOff, 260, 32);
    return;
  }
  tft.setTextColor(active && !stereo ? C_LCD : C_LCD_DIM, C_FACE);
  tft.drawString("mono", 232, 34);
  tft.setTextColor(active && stereo ? C_LCD : C_LCD_DIM, C_FACE);
  tft.drawString("stereo", 266, 34);
}

uint16_t volColor(int v) {
  // gruen -> gelb -> rot wie im Original
  int r, g;
  if (v < 50) { r = v * 255 / 50; g = 220; }
  else { r = 255; g = 220 - (v - 50) * 200 / 50; }
  return RGB(r, g, 0);
}

void drawVolume(int v) {
  if (S) {
    // volume.bmp: 28 Hintergrundbilder je nach Stufe (gruen -> rot), darueber der Knopf
    int tx = VOL_X + v * (VOL_W - 14) / 100;
    blit(S->vol[constrain(v * 27 / 100, 0, 27)], VOL_X, VOL_Y - 4);
    blit(S->volThumb, tx, VOL_Y - 3);
    return;
  }
  tft.fillRect(VOL_X - 1, VOL_Y - 3, VOL_W + 2, 12, C_FACE);
  recessed(VOL_X, VOL_Y, VOL_W, 6, C_TRACK);
  int tx = VOL_X + v * (VOL_W - 14) / 100;
  tft.fillRect(VOL_X, VOL_Y + 1, tx - VOL_X + 7, 4, volColor(v));
  tft.fillRect(tx, VOL_Y - 2, 14, 10, C_BTN);
  bevel(tx, VOL_Y - 2, 14, 10, C_BTN_HI, C_BTN_LO);
  tft.drawFastVLine(tx + 6, VOL_Y, 6, C_BTN_LO);
}

// Balance: im Remote-Modus links/rechts der PC-Lautsprecher, lokal (mono) nur Optik
void drawBalance(int b) {
  if (S) {
    int tx = BAL_X + (b + 100) * (BAL_W - 14) / 200;
    blit(S->bal[constrain(abs(b) * 27 / 100, 0, 27)], BAL_X, VOL_Y - 4);
    blit(S->balThumb, tx, VOL_Y - 3);
    return;
  }
  tft.fillRect(BAL_X - 1, VOL_Y - 3, BAL_W + 2, 12, C_FACE);
  recessed(BAL_X, VOL_Y, BAL_W, 6, C_TRACK);
  tft.fillRect(BAL_X, VOL_Y + 1, BAL_W, 4, volColor(abs(b)));
  int tx = BAL_X + (b + 100) * (BAL_W - 14) / 200;
  tft.fillRect(tx, VOL_Y - 2, 14, 10, C_BTN);
  bevel(tx, VOL_Y - 2, 14, 10, C_BTN_HI, C_BTN_LO);
  tft.drawFastVLine(tx + 6, VOL_Y, 6, C_BTN_LO);
}

void drawSeek(float frac, bool show) {
  if (S) {
    blit(S->posBg, SEEK_X, SEEK_Y - 2);
    if (show) {
      int tw = S->posThumb.w;
      blit(S->posThumb, SEEK_X + (int)(constrain(frac, 0.0f, 1.0f) * (SEEK_W - tw)), SEEK_Y - 2);
    }
    return;
  }
  tft.fillRect(SEEK_X - 1, SEEK_Y - 3, SEEK_W + 2, 12, C_FACE);
  recessed(SEEK_X, SEEK_Y, SEEK_W, 6, C_TRACK);
  if (!show) return;
  int tx = SEEK_X + (int)(constrain(frac, 0.0f, 1.0f) * (SEEK_W - THUMB_W));
  tft.fillRect(tx, SEEK_Y - 2, THUMB_W, 10, C_BTN);
  bevel(tx, SEEK_Y - 2, THUMB_W, 10, C_BTN_HI, C_BTN_LO);
  for (int i = 0; i < 3; i++) tft.drawFastVLine(tx + 11 + i * 3, SEEK_Y, 6, C_BTN_LO);
}

int scrollTop = 0, selIdx = -1;

// ---------------- Now-Playing-Ansicht ----------------
// Text umbrechen (an Leerzeichen), max. Zeilen; gibt benutzte Zeilen zurueck
int drawWrapped(const String &txt, int x, int y, int maxc, int maxLines, uint16_t col, int indent = 0) {
  tft.setTextColor(col, C_PL_BG);
  String s = txt;
  int lines = 0;
  while (s.length() && lines < maxLines) {
    int room = maxc - (lines ? indent : 0);
    String part;
    if ((int)s.length() <= room) {
      part = s;
      s = "";
    } else {
      int cut = s.lastIndexOf(' ', room);
      if (cut <= room / 2) cut = room;
      part = s.substring(0, cut);
      s = s.substring(cut);
      s.trim();
      if (lines == maxLines - 1) part = part.substring(0, room - 1) + "~";
    }
    tft.drawString(part, x + (lines ? indent * 6 : 0), y + lines * ROW_H);
    lines++;
  }
  return lines;
}

void drawCoverPlaceholder(int x, int y) {
  for (int r = 0; r < COVER_H; r++) tft.drawFastHLine(x, y + r, COVER_W, RGB(20 + r / 6, 20 + r / 6, 34 + r / 4));
  // Notensymbol
  uint16_t c = C_LCD_DIM;
  int cx = x + COVER_W / 2, cy = y + COVER_H / 2;
  tft.fillCircle(cx - 12, cy + 16, 8, c);
  tft.fillCircle(cx + 14, cy + 10, 8, c);
  tft.fillRect(cx - 6, cy - 22, 3, 38, c);
  tft.fillRect(cx + 20, cy - 28, 3, 38, c);
  tft.fillTriangle(cx - 6, cy - 22, cx + 22, cy - 28, cx + 22, cy - 20, c);
  tft.fillTriangle(cx - 6, cy - 22, cx - 6, cy - 14, cx + 22, cy - 20, c);
}

// Titel-Infos als Paare Label/Wert: [0..1] Titel, [2..3] Interpret, danach weitere (Album, Laenge, ...)
std::vector<String> currentInfoKV() {
  std::vector<String> kv;
  if (remoteMode) {
    kv = infoKV;
  } else if (curIdx >= 0) {
    String file;
    xSemaphoreTake(plMutex, portMAX_DELAY);
    if (curIdx < (int)playlist.size()) file = baseName(playlist[curIdx]);
    int n = playlist.size();
    xSemaphoreGive(plMutex);
    kv.push_back("Titel");
    kv.push_back(tagTitle[0] ? String(tagTitle) : file);
    kv.push_back("Interpret");
    kv.push_back(tagArtist);
    if (tagTitle[0]) {
      kv.push_back("Datei");
      kv.push_back(file);
    }
    kv.push_back("Nr.");
    kv.push_back(String(curIdx + 1) + " / " + String(n));
    int d = (int)durSec;
    if (d > 0) {
      char b[12];
      snprintf(b, sizeof(b), "%d:%02d", d / 60, d % 60);
      kv.push_back("Laenge");
      kv.push_back(b);
    }
    if (kbps > 0) {
      kv.push_back("Format");
      kv.push_back(String(kbps) + " kbps, " + String(khz) + " kHz");
    }
  }
  return kv;
}

void drawCoverView() {
  tft.fillRect(LIST_X, LIST_Y, LIST_W, LIST_H, C_PL_BG);
  tft.fillRect(SB_X, LIST_Y, SB_W, LIST_H, C_TRACK);
  bevel(SB_X - 1, LIST_Y - 1, SB_W + 2, LIST_H + 2, C_FACE_LO, C_FACE_HI);
  int cx = LIST_X + 5, cy = LIST_Y + (LIST_H - COVER_H) / 2;
  if (remoteMode && coverValid && coverBuf) tft.pushImage(cx, cy, COVER_W, COVER_H, coverBuf);
  else drawCoverPlaceholder(cx, cy);
  tft.drawRect(cx - 1, cy - 1, COVER_W + 2, COVER_H + 2, C_FACE_HI);

  std::vector<String> kv = currentInfoKV();
  tft.setTextFont(1);
  int tx = cx + COVER_W + 8;
  int maxc = (LIST_X + LIST_W - 3 - tx) / 6;
  int y = LIST_Y + 4;
  int maxLines = LIST_H / ROW_H;
  int used = 0;
  if (kv.size() < 2) {
    drawWrapped(remoteMode ? "Warte auf Titel-Infos..." : "Kein Titel geladen.", tx, y, maxc, 2, C_PL_TXT);
    return;
  }
  // Titel weiss, Interpret gruen
  used += drawWrapped(kv[1], tx, y, maxc, 3, C_PL_CUR);
  if (kv.size() >= 4 && kv[3].length()) used += drawWrapped(kv[3], tx, y + used * ROW_H, maxc, 2, C_PL_TXT);
  y += used * ROW_H + 3;
  for (size_t i = 4; i + 1 < kv.size() && used < maxLines - 1; i += 2) {
    if (!kv[i + 1].length()) continue;
    String lab = kv[i] + ":";
    tft.setTextColor(C_INFO_LAB, C_PL_BG);
    tft.drawString(lab, tx, y);
    int ind = lab.length() + 1;
    int n;
    if (ind < maxc - 6) {
      // Wert neben dem Label, Folgezeilen eingerueckt
      String pad;
      for (int k = 0; k < ind; k++) pad += ' ';
      n = drawWrapped(pad + kv[i + 1], tx, y, maxc, min(2, maxLines - used), C_PL_TXT, ind);
      // Leerzeichen-Prefix hat das Label ueberschrieben -> Label erneut drauf
      tft.setTextColor(C_INFO_LAB, C_PL_BG);
      tft.drawString(lab, tx, y);
    } else {
      n = 1 + drawWrapped(kv[i + 1], tx, y + ROW_H, maxc, 1, C_PL_TXT);
    }
    used += n;
    y += n * ROW_H;
  }
}

// Remote: oben die Player (antippbar), darunter der Verlauf (neuester unten)
int listSize() {
  if (!remoteMode) return plSize();
  return remoteRows.size() + (remoteHist.empty() ? 0 : 1 + remoteHist.size());
}

void drawPlaylist() {
  if (plView == 1) {
    drawCoverView();
    return;
  }
  bool rem = remoteMode;
  xSemaphoreTake(plMutex, portMAX_DELAY);
  std::vector<String> remoteList;
  if (rem) {
    remoteList = remoteRows;
    if (!remoteHist.empty()) {
      remoteList.push_back("\xC4\xC4\xC4 Verlauf \xC4\xC4\xC4");
      for (size_t i = 0; i < remoteHist.size(); i++) remoteList.push_back(String(i + 1) + ". " + remoteHist[i]);
    }
  }
  std::vector<String> &L = rem ? remoteList : playlist;
  int n = L.size();
  int cur = rem ? remoteActive : (int)curIdx;
  int sel = rem ? remoteActive : selIdx;
  scrollTop = constrain(scrollTop, 0, max(0, n - ROWS));
  tft.setTextFont(1);
  for (int r = 0; r < ROWS; r++) {
    int i = scrollTop + r;
    int y = LIST_Y + r * ROW_H;
    uint16_t bg = (i == sel) ? C_PL_SEL : C_PL_BG;
    tft.fillRect(LIST_X, y, LIST_W, ROW_H, bg);
    if (i < n) {
      String s = rem ? L[i] : String(i + 1) + ". " + baseName(L[i]);
      int maxc = (LIST_W - 4) / 6;
      if ((int)s.length() > maxc) s = s.substring(0, maxc - 1) + "~";
      tft.setTextColor(i == cur ? C_PL_CUR : C_PL_TXT, bg);
      tft.drawString(s, LIST_X + 2, y + 1);
    } else if (rem && n == 0 && r == 1) {
      tft.setTextColor(C_PL_TXT, bg);
      tft.drawString("  Fernsteuerung aktiv - kein Player gefunden.", LIST_X + 2, y + 1);
    } else if (rem) {
      // nichts
    } else if (n == 0 && r == 1) {
      tft.setTextColor(C_PL_TXT, bg);
      tft.drawString(sdOk ? "  Keine MP3s gefunden." : "  Keine SD-Karte.", LIST_X + 2, y + 1);
    } else if (n == 0 && r == 2) {
      tft.setTextColor(C_PL_TXT, bg);
      tft.drawString("  MP3s auf FAT32-Karte, dann EJECT.", LIST_X + 2, y + 1);
    }
  }
  // Scrollbar
  tft.fillRect(SB_X, LIST_Y, SB_W, LIST_H, C_TRACK);
  bevel(SB_X - 1, LIST_Y - 1, SB_W + 2, LIST_H + 2, C_FACE_LO, C_FACE_HI);
  int th = n > ROWS ? max(14, LIST_H * ROWS / n) : LIST_H;
  int ty = n > ROWS ? LIST_Y + (LIST_H - th) * scrollTop / (n - ROWS) : LIST_Y;
  if (S && S->sbThumb.px) {
    // Rollbalken-Knopf aus pledit.bmp (feste Hoehe), mittig in der Position
    int sy = constrain(ty + th / 2 - S->sbThumb.h / 2, LIST_Y, LIST_Y + LIST_H - S->sbThumb.h);
    blit(S->sbThumb, SB_X + (SB_W - S->sbThumb.w) / 2, sy);
  } else {
    tft.fillRect(SB_X, ty, SB_W, th, C_BTN);
    bevel(SB_X, ty, SB_W, th, C_BTN_HI, C_BTN_LO);
  }
  xSemaphoreGive(plMutex);
}

// ---------------- Spektrum ----------------
float fre[FFT_N], fim[FFT_N], hann[FFT_N];
int bandEdge[VIS_BARS + 1];
static float bars[VIS_BARS], peaks[VIS_BARS];
static int peakHold[VIS_BARS];
uint16_t visCol[VIS_H];

void fft(float *re, float *im, int n) {
  for (int i = 1, j = 0; i < n; i++) {
    int bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) {
      std::swap(re[i], re[j]);
      std::swap(im[i], im[j]);
    }
  }
  for (int len = 2; len <= n; len <<= 1) {
    float ang = -2 * PI / len, wr = cosf(ang), wi = sinf(ang);
    for (int i = 0; i < n; i += len) {
      float cr = 1, ci = 0;
      for (int k = 0; k < len / 2; k++) {
        int a = i + k, b = a + len / 2;
        float tr = re[b] * cr - im[b] * ci, ti = re[b] * ci + im[b] * cr;
        re[b] = re[a] - tr;
        im[b] = im[a] - ti;
        re[a] += tr;
        im[a] += ti;
        float ncr = cr * wr - ci * wi;
        ci = cr * wi + ci * wr;
        cr = ncr;
      }
    }
  }
}

void visInit() {
  for (int i = 0; i < FFT_N; i++) hann[i] = 0.5f - 0.5f * cosf(2 * PI * i / (FFT_N - 1));
  int prev = 0;
  for (int i = 0; i <= VIS_BARS; i++) {
    int e = (int)roundf(powf(FFT_N / 2, i / (float)VIS_BARS));
    if (e <= prev) e = prev + 1;
    bandEdge[i] = e;
    prev = e;
  }
  sprVis.createSprite(VIS_W, VIS_H);
  sprTitle.createSprite(TB_W - 4, 9);
  sprTitle.setAttribute(UTF8_SWITCH, 0);
  sprTitle.setAttribute(CP437_SWITCH, 1);
}

// Spektrum-Farben: eingebaut ein Winamp-Verlauf, beim Skin aus viscolor.txt
void setVisColors() {
  visGen++;
  if (S) {
    for (int i = 0; i < 5; i++) C_OSC[i] = S->vis[18 + i];
  } else {
    // Winamp-Standard (viscolor 18..22): hell in der Mitte, zum Rand dunkler
    C_OSC[0] = RGB(255, 255, 255);
    C_OSC[1] = RGB(214, 214, 222);
    C_OSC[2] = RGB(181, 189, 189);
    C_OSC[3] = RGB(160, 170, 175);
    C_OSC[4] = RGB(148, 156, 165);
  }
  if (S) {
    for (int r = 0; r < VIS_H; r++) visCol[r] = S->vis[2 + r * 16 / VIS_H];
    C_VIS_BG = S->vis[0];
    C_VIS_GRID = S->vis[1];
    C_VIS_PEAK = S->vis[23];
    return;
  }
  // Winamp-Farbverlauf: oben rot, Mitte gelb, unten gruen
  for (int r = 0; r < VIS_H; r++) {
    float t = r / (float)(VIS_H - 1);
    int R, G, B;
    if (t < 0.5f) {
      float u = t / 0.5f;
      R = 239 + (214 - 239) * u; G = 49 + (206 - 49) * u; B = 16 * (1 - u);
    } else {
      float u = (t - 0.5f) / 0.5f;
      R = 214 + (24 - 214) * u; G = 206 + (148 - 206) * u; B = 8 * u;
    }
    visCol[r] = RGB(R, G, B);
  }
  C_VIS_BG = TFT_BLACK;
  C_VIS_GRID = RGB(20, 20, 20);
  C_VIS_PEAK = RGB(150, 150, 150);
}

void drawVisBackground() {
  sprVis.fillSprite(C_VIS_BG);
  // dezentes Raster wie beim Original
  for (int y = 1; y < VIS_H; y += 2)
    for (int x = 1; x < VIS_W; x += 2) sprVis.drawPixel(x, y, C_VIS_GRID);
}

// Oszilloskop: Wellenform als zusammenhaengende Linie, Farbe nach Ausschlag (viscolor 18..22)
void drawScope(bool playing, bool hostVis) {
  uint8_t pts[WAVE_PTS];
  const int mid = (VIS_H - 1) / 2;
  if (hostVis && hostWaveOk) {
    memcpy(pts, hostWave, WAVE_PTS);
  } else if (playing && !remoteMode) {
    // lokal: juengste 400 Samples aus dem Audio-Puffer, ab steigendem Nulldurchgang
    const int step = 8, span = WAVE_PTS * step;
    uint32_t end = visPos;
    uint32_t base = end - VIS_N;
    int start = VIS_N - span;
    for (int i = VIS_N - span - 1; i > 0; i--) {
      if (visBuf[(base + i - 1) & (VIS_N - 1)] < 0 && visBuf[(base + i) & (VIS_N - 1)] >= 0) {
        start = i;
        break;
      }
    }
    for (int p = 0; p < WAVE_PTS; p++) {
      int32_t s = 0;
      for (int k = 0; k < step; k++) s += visBuf[(base + start + p * step + k) & (VIS_N - 1)];
      float v = constrain(s / (float)step / 32768.0f * 1.6f, -1.0f, 1.0f);
      pts[p] = (uint8_t)lroundf(mid - v * mid);
    }
  } else {
    memset(pts, mid, WAVE_PTS);
  }
  drawVisBackground();
  int prev = pts[0];
  for (int p = 0; p < WAVE_PTS; p++) {
    int y = pts[p];
    int y0 = min(prev, y), y1 = max(prev, y);
    int dist = min(4, abs(y - mid) * 5 / (mid + 1));
    uint16_t c = C_OSC[dist];
    sprVis.drawFastVLine(p * 2, y0, y1 - y0 + 1, c);
    sprVis.drawPixel(p * 2 + 1, y, c);
    prev = y;
  }
  sprVis.pushSprite(VIS_X, VIS_Y);
}

void updateVis() {
  bool playing = pstate == ST_PLAY;
  bool hostVis = remoteMode && millis() - hostBarsAt < 500;
  if (visMode == VM_OFF) {
    static uint32_t shownOffGen = 0;  // nur einmal leeren, nicht 30x pro Sekunde
    if (shownOffGen != visGen) {
      sprVis.fillSprite(C_VIS_BG);
      sprVis.pushSprite(VIS_X, VIS_Y);
      shownOffGen = visGen;
    }
    return;
  }
  if (visMode == VM_SCOPE) {
    drawScope(playing, hostVis);
    return;
  }
  if (playing && !remoteMode) {
    uint32_t end = visPos;
    for (int i = 0; i < FFT_N; i++) {
      fre[i] = visBuf[(end - FFT_N + i) & (VIS_N - 1)] * hann[i];
      fim[i] = 0;
    }
    fft(fre, fim, FFT_N);
  }
  for (int b = 0; b < VIS_BARS; b++) {
    float target = 0;
    if (hostVis) {
      target = min((int)hostBars[b], VIS_H);
    } else if (playing && !remoteMode) {
      float mx = 0;
      for (int k = bandEdge[b]; k < bandEdge[b + 1] && k < FFT_N / 2; k++) {
        float m = fre[k] * fre[k] + fim[k] * fim[k];
        if (m > mx) mx = m;
      }
      float norm = sqrtf(mx) / (FFT_N / 4.0f * 32768.0f);
      float db = 20 * log10f(norm + 1e-7f) + b * 0.45f;
      target = (db + 50) / 50 * VIS_H;
      target = constrain(target, 0, VIS_H);
    }
    if (target > bars[b]) bars[b] = target;
    else bars[b] = max(0.0f, bars[b] - 1.3f);
    if (bars[b] >= peaks[b]) {
      peaks[b] = bars[b];
      peakHold[b] = 10;
    } else if (peakHold[b] > 0) peakHold[b]--;
    else peaks[b] = max(0.0f, peaks[b] - 0.6f);
  }
  drawVisBackground();
  for (int b = 0; b < VIS_BARS; b++) {
    int h = (int)bars[b];
    int x = b * 4;
    for (int r = VIS_H - h; r < VIS_H; r++) sprVis.drawFastHLine(x, r, 3, visCol[r]);
    int p = (int)peaks[b];
    if (p > 0) sprVis.drawFastHLine(x, VIS_H - p, 3, C_VIS_PEAK);
  }
  sprVis.pushSprite(VIS_X, VIS_Y);
}

bool gmRelease();  // gamescreen.h: Speicher des Spielbilds fuer die Vollbild-Visualisierung freigeben
void gmRefetch();
#include "fullvis.h"

// ---------------- Songtexte und Wetter (von der Bridge) ----------------
String lyrPrev, lyrCur, lyrNext;  // vorige / aktuelle / naechste Zeile
bool lyrOn = false;               // zum aktuellen Titel gibt es einen zeitgestempelten Text
uint32_t lyrVer = 0;
bool wxValid = false;
int wxTemp = 0, wxMin = 0, wxMax = 0, wxCode = 0;
String wxDesc, wxPlace;
uint32_t wxVer = 0;

// Feld n (0-basiert) einer Tab-getrennten Zeile
static String tabField(const char *s, int n) {
  for (; n > 0 && s; n--) {
    s = strchr(s, '\t');
    if (s) s++;
  }
  if (!s) return "";
  const char *e = strchr(s, '\t');
  return e ? String(s).substring(0, e - s) : String(s);
}

// Wettersymbol (WWO-Wettercodes von wttr.in) in einem Feld 40x32 ab (x, y)
#define WX_ICON_W 40
void drawWxIcon(int x, int y, int code) {
  const uint16_t SUN = RGB(255, 200, 40), CLOUD = RGB(200, 200, 214), DARK = RGB(130, 130, 146);
  const uint16_t RAIN = RGB(80, 150, 255), SNOW = TFT_WHITE;
  // Wolke: flacher Boden, kleine Beule links, grosse Beule rechts; (cx, cy) = Mitte des Bodens
  auto cloud = [&](int cx, int cy, uint16_t c) {
    tft.fillRoundRect(cx - 16, cy - 9, 33, 10, 5, c);
    tft.fillCircle(cx - 7, cy - 9, 6, c);
    tft.fillCircle(cx + 4, cy - 12, 9, c);
  };
  auto sun = [&](int cx, int cy, int r) {
    for (int a = 0; a < 8; a++) {
      float w = a * PI / 4;
      for (int d = 0; d < 2; d++)  // Strahlen 2 px breit
        tft.drawLine(cx + cosf(w) * (r + 3) + d, cy + sinf(w) * (r + 3), cx + cosf(w) * (r + 7) + d, cy + sinf(w) * (r + 7), SUN);
    }
    tft.fillCircle(cx, cy, r, SUN);
  };
  bool rain = (code >= 263 && code <= 314) || code == 176 || (code >= 353 && code <= 359);
  bool snow = (code >= 317 && code <= 338) || code == 179 || code == 182 || code == 185 || code == 227 || code == 230 ||
              (code >= 350 && code <= 377 && code != 353 && code != 356 && code != 359) || code == 392 || code == 395;
  bool thunder = code == 200 || code == 386 || code == 389;
  bool fog = code == 143 || code == 248 || code == 260;
  bool precip = rain || snow || thunder;
  int cy = precip ? y + 19 : y + 27;  // bei Niederschlag Wolke hoeher, darunter Tropfen/Flocken
  if (code == 113) sun(x + 20, y + 16, 8);
  else if (code == 116) {
    sun(x + 26, y + 10, 6);
    cloud(x + 18, y + 29, CLOUD);
  } else if (fog) {
    for (int i = 0; i < 4; i++) tft.fillRoundRect(x + 4 + (i & 1) * 4, y + 6 + i * 6, 30, 3, 1, CLOUD);
  } else {
    cloud(x + 20, cy, precip ? DARK : CLOUD);
    if (thunder) {
      tft.fillTriangle(x + 22, y + 18, x + 14, y + 27, x + 20, y + 27, SUN);
      tft.fillTriangle(x + 19, y + 25, x + 26, y + 25, x + 16, y + 33, SUN);
    } else if (snow) {
      for (int i = 0; i < 3; i++) {
        int sx = x + 11 + i * 9, sy = y + 25 + (i & 1) * 4;
        tft.drawFastHLine(sx - 2, sy, 5, SNOW);
        tft.drawFastVLine(sx, sy - 2, 5, SNOW);
      }
    } else if (rain) {
      for (int i = 0; i < 4; i++)
        for (int d = 0; d < 2; d++) tft.drawLine(x + 10 + i * 7 + d, y + 23, x + 7 + i * 7 + d, y + 30, RAIN);
    }
  }
}

// ---------------- Standby: Uhr und Datum, wenn nichts spielt ----------------
#define STANDBY_MS 60000  // so lange ohne Musik und ohne Beruehrung, dann Standby
#define BL_CH 7           // LEDC-Kanal fuer die Hintergrundbeleuchtung
#define BL_STANDBY 25     // Helligkeit im Standby (0..255)
bool standby = false;
bool clockSet = false;
int64_t clockBase = 0;  // Ortszeit in Sekunden seit 1970 zum Zeitpunkt clockBaseMs (von der Bridge)
uint32_t clockBaseMs = 0, lastActive = 0;

void setBacklight(uint8_t v) { ledcWrite(BL_CH, v); }

bool localNow(struct tm &t) {
  if (!clockSet) return false;
  time_t s = clockBase + (millis() - clockBaseMs) / 1000;
  gmtime_r(&s, &t);
  return true;
}

// Umlaute als CP437 (eingebaute GLCD-Schrift): \x84 = ae
const char *const WDAY[7] = {"Sonntag", "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag"};
const char *const MONTH[12] = {"Januar", "Februar", "M\x84rz",     "April",   "Mai",      "Juni",
                               "Juli",   "August",  "September", "Oktober", "November", "Dezember"};

#define SB_TIME_Y 76
#define SB_WDAY_Y 142
#define SB_DATE_Y 164
#define SB_WX_Y 186

// Wetter unter dem Datum: Symbol, Temperatur gross, daneben Beschreibung und Tiefst/Hoechst
void drawStandbyWeather() {
  tft.fillRect(0, SB_WX_Y - 4, 320, 240 - SB_WX_Y + 4, TFT_BLACK);
  if (!wxValid) return;
  // Temperatur in der 7-Segment-Schrift der Uhr (48 px hoch), Gradzeichen als Ring selbst gezeichnet
  char temp[8], mm[24];
  snprintf(temp, sizeof(temp), "%d", wxTemp);
  snprintf(mm, sizeof(mm), "%d\xF8 / %d\xF8", wxMin, wxMax);  // \xF8 = Gradzeichen (CP437), klein ok
  tft.setTextDatum(TL_DATUM);
  tft.setTextFont(7);
  tft.setTextSize(1);
  int tw = tft.textWidth(temp);
  // Beschreibung gross, wenn sie kurz ist
  String desc = wxDesc;
  int ds = desc.length() <= 10 ? 2 : 1;
  if (desc.length() > 24) desc = desc.substring(0, 23) + ".";
  tft.setTextFont(1);
  tft.setTextSize(ds);
  int dw = tft.textWidth(desc);
  tft.setTextSize(1);
  dw = max(dw, (int)tft.textWidth(mm));
  int x = 160 - (WX_ICON_W + 10 + tw + 16 + 12 + dw) / 2;
  drawWxIcon(x, SB_WX_Y + 8, wxCode);
  x += WX_ICON_W + 10;
  tft.setTextFont(7);
  tft.setTextColor(C_LCD, TFT_BLACK);
  tft.drawString(temp, x, SB_WX_Y);
  x += tw + 3;
  tft.drawCircle(x + 6, SB_WX_Y + 7, 5, C_LCD);
  tft.drawCircle(x + 6, SB_WX_Y + 7, 4, C_LCD);
  x += 16 + 12;
  tft.setTextFont(1);
  tft.setTextSize(ds);
  tft.setTextColor(C_PL_TXT, TFT_BLACK);
  int dy = ds == 2 ? SB_WX_Y + 8 : SB_WX_Y + 12;
  tft.drawString(desc, x, dy);
  tft.setTextSize(1);
  tft.setTextColor(C_INFO_LAB, TFT_BLACK);
  tft.drawString(mm, x, dy + (ds == 2 ? 22 : 14));
}

void drawStandby(bool full) {
  static int shownMin = -1, shownDay = -1, shownColon = -1;
  static uint32_t shownWx = 0;
  if (full) {
    tft.fillScreen(TFT_BLACK);
    shownWx = wxVer - 1;
    shownMin = shownDay = -1;
    shownColon = -1;
  }
  struct tm t;
  if (!localNow(t)) {
    if (full) {
      tft.setTextFont(2);
      tft.setTextColor(C_LCD, TFT_BLACK);
      tft.setTextDatum(MC_DATUM);
      tft.drawString("Standby", 160, 110);
      tft.setTextColor(C_LCD_DIM, TFT_BLACK);
      tft.drawString("(Uhrzeit kommt von der PC-Bridge)", 160, 132);
      tft.setTextDatum(TL_DATUM);
    }
    return;
  }
  // Doppelpunkt schaltet jede Sekunde um: 1 s an, 1 s aus
  bool colon = (millis() - clockBaseMs) % 2000 < 1000;
  if (t.tm_min != shownMin || colon != shownColon) {
    char b[8];
    snprintf(b, sizeof(b), "%02d:%02d", t.tm_hour, t.tm_min);
    tft.setTextFont(7);
    tft.setTextSize(2);
    if (colon || t.tm_min != shownMin) {
      tft.setTextColor(C_LCD, TFT_BLACK);
      tft.setTextDatum(MC_DATUM);
      tft.setTextPadding(310);
      tft.drawString(b, 160, SB_TIME_Y);
      shownMin = t.tm_min;
    }
    if (!colon) {
      // nur die Flaeche des Doppelpunkts schwarz uebermalen
      int left = 160 - tft.textWidth(b) / 2, h = tft.fontHeight();
      tft.fillRect(left + tft.textWidth("00"), SB_TIME_Y - h / 2, tft.textWidth(":"), h, TFT_BLACK);
    }
    shownColon = colon;
  }
  if (t.tm_yday != shownDay) {
    char b[40];
    tft.setTextFont(1);
    tft.setTextSize(2);
    tft.setTextColor(C_PL_TXT, TFT_BLACK);
    tft.setTextDatum(MC_DATUM);
    tft.setTextPadding(320);
    tft.drawString(WDAY[t.tm_wday], 160, SB_WDAY_Y);
    snprintf(b, sizeof(b), "%d. %s %d", t.tm_mday, MONTH[t.tm_mon], t.tm_year + 1900);
    tft.drawString(b, 160, SB_DATE_Y);
    shownDay = t.tm_yday;
  }
  if (wxVer != shownWx) {
    drawStandbyWeather();
    shownWx = wxVer;
  }
  tft.setTextSize(1);
  tft.setTextPadding(0);
  tft.setTextDatum(TL_DATUM);
}

extern bool npFull;
void enterStandby() {
  if (fsActive) fsExit();
  npFull = false;  // Vollbild-Infos schliessen (Standby zeichnet alles neu)
  standby = true;
  setBacklight(BL_STANDBY);
  drawStandby(true);
  host.println("Standby");
}

void leaveStandby() {
  standby = false;
  lastActive = millis();
  setBacklight(255);
  fullRedraw();
}

// ---------------- Vollbild Cover + Infos (Halten auf das Cover) ----------------
#define NP_CS 168  // Cover in 1,5-facher Groesse
#define NP_TX 186  // Textspalte rechts vom Cover
#define NP_STRIP 186
#define NP_TIME_Y 146  // Zeiten und Player rechts unter den Infos
bool npFull = false;
#define LY_BOTTOM (NP_STRIP - 16)  // Songtext-Vollbild: darunter Zeiten und Player
bool npLyrFull = false;            // Songtext-Vollbild gewaehlt (bleibt fuer die naechsten Titel)
static bool npLyrLayout() { return npLyrFull && lyrOn; }
static uint32_t npShownCov = 0, npShownInf = 0, npShownTV = 0;
static int npShownSec = -1, npShownState = -1;

static bool npHaveCover() { return remoteMode && coverValid && coverBuf; }

// Text ohne Hintergrund umbrechen (an Leerzeichen), Groesse 1 oder 2; gibt Zeilen zurueck
// x < 0: zentriert ueber die ganze Breite; draw = false: nur Zeilen zaehlen
static int npWrap(const String &txt, int x, int y, int maxLines, int size, uint16_t col, bool draw = true) {
  bool center = x < 0;
  int maxc = center ? 308 / (6 * size) : (320 - 6 - x) / (6 * size);
  tft.setTextFont(1);
  tft.setTextSize(size);
  tft.setTextColor(col);
  tft.setTextDatum(center ? TC_DATUM : TL_DATUM);
  String s = txt;
  s.trim();
  int lines = 0;
  while (s.length() && lines < maxLines) {
    String part;
    if ((int)s.length() <= maxc) {
      part = s;
      s = "";
    } else {
      int cut = s.lastIndexOf(' ', maxc);  // lieber am Leerzeichen umbrechen, auch wenn die Zeile kurz wird
      if (cut <= 0) cut = maxc;
      part = s.substring(0, cut);
      s = s.substring(cut);
      s.trim();
      if (lines == maxLines - 1) part = (part + " " + s).substring(0, maxc - 2) + "..";
    }
    if (draw) tft.drawString(part, center ? 160 : x, y + lines * (8 * size + 2));
    lines++;
  }
  tft.setTextSize(1);
  tft.setTextDatum(TL_DATUM);
  return lines;
}

static void npDrawBackground() { tft.fillScreen(TFT_BLACK); }

static void npDrawCover() {
  static uint16_t line[NP_CS];
  const int x0 = 9, y0 = 9;
  tft.drawRect(x0 - 1, y0 - 1, NP_CS + 2, NP_CS + 2, RGB(110, 110, 125));
  if (!npHaveCover()) {
    tft.fillRect(x0, y0, NP_CS, NP_CS, RGB(20, 20, 34));
    drawCoverPlaceholder(x0 + (NP_CS - COVER_W) / 2, y0 + (NP_CS - COVER_H) / 2);
    return;
  }
  for (int dy = 0; dy < NP_CS; dy++) {
    const uint16_t *src = coverBuf + (dy * 2 / 3) * COVER_W;
    for (int dx = 0; dx < NP_CS; dx++) line[dx] = src[dx * 2 / 3];
    tft.pushImage(x0, y0 + dy, NP_CS, 1, line);
  }
}

// Songtext rechts: vorige Zeile gedimmt, aktuelle hell, naechste gedimmt
static int npLyrTop = 0;
static uint32_t npShownLyrVer = 0;
static bool npShownLyrOn = false;

static void npDrawLyrics() {
  npShownLyrVer = lyrVer;
  tft.fillRect(NP_TX - 2, npLyrTop, 320 - NP_TX + 2, NP_TIME_Y - 4 - npLyrTop, TFT_BLACK);
  int y = npLyrTop;
  y += npWrap(lyrPrev, NP_TX, y, 2, 1, C_INFO_LAB) * 10 + 5;
  y += npWrap(lyrCur.length() ? lyrCur : String("..."), NP_TX, y, 4, 1, C_PL_CUR) * 10 + 5;
  npWrap(lyrNext, NP_TX, y, 2, 1, C_INFO_LAB);
}

static void npDrawText() {
  std::vector<String> kv = currentInfoKV();
  int y = 10;
  npShownLyrOn = lyrOn;
  if (kv.size() < 2) {
    npWrap(remoteMode ? "Warte auf Titel-Infos..." : "Kein Titel geladen.", NP_TX, y, 3, 1, C_PL_TXT);
    return;
  }
  if (lyrOn) {
    // mit Songtext: Titel und Interpret klein, darunter der Text
    y += npWrap(kv[1], NP_TX, y, 2, 1, C_PL_CUR) * 10;
    if (kv.size() >= 4) y += npWrap(kv[3], NP_TX, y, 1, 1, C_PL_TXT) * 10;
    tft.drawFastHLine(NP_TX, y + 3, 320 - NP_TX - 6, RGB(50, 50, 62));
    npLyrTop = y + 9;
    npDrawLyrics();
    return;
  }
  // Titel gross, wenn er in 3 Zeilen passt
  int big = kv[1].length() <= 30 ? 2 : 1;
  y += npWrap(kv[1], NP_TX, y, big == 2 ? 3 : 5, big, C_PL_CUR) * (8 * big + 2) + 4;
  if (kv.size() >= 4 && kv[3].length()) y += npWrap(kv[3], NP_TX, y, 2, 1, C_PL_TXT) * 10 + 6;
  for (size_t i = 4; i + 1 < kv.size() && y < NP_TIME_Y - 24; i += 2) {
    if (!kv[i + 1].length() || kv[i] == "Player" || kv[i] == "Laenge") continue;  // stehen unten
    npWrap(kv[i], NP_TX, y, 1, 1, C_INFO_LAB);
    y += 10;
    y += npWrap(kv[i + 1], NP_TX, y, 2, 1, C_PL_TXT) * 10 + 4;
  }
}

static String npPlayerName() {
  std::vector<String> kv = currentInfoKV();
  for (size_t i = 4; i + 1 < kv.size(); i += 2)
    if (kv[i] == "Player") return kv[i + 1];
  return remoteMode ? "" : "SD-Karte";
}

// Knoepfe im unteren Streifen: drei breite Felder zurueck | play/pause | vor (je ein Drittel der Breite)
#define NP_BTN_Y (NP_STRIP + 10)
#define NP_BTN_H (240 - NP_BTN_Y - 3)
#define NP_BTN_W 102
static int npPressed = -1;  // gedrueckter Knopf (hell gezeichnet)

static void npDrawSkip(int i) {
  int bx = 4 + i * 105, px = bx + NP_BTN_W / 2, cy = NP_BTN_Y + NP_BTN_H / 2;
  bool dn = npPressed == i;
  uint16_t c = dn ? TFT_BLACK : C_LCD;
  tft.fillRoundRect(bx, NP_BTN_Y, NP_BTN_W, NP_BTN_H, 6, dn ? C_LCD : RGB(24, 24, 32));
  tft.drawRoundRect(bx, NP_BTN_Y, NP_BTN_W, NP_BTN_H, 6, RGB(64, 64, 80));
  if (i == 0) {
    tft.fillRect(px - 18, cy - 12, 4, 25, c);
    tft.fillTriangle(px - 14, cy, px, cy - 12, px, cy + 12, c);
    tft.fillTriangle(px, cy, px + 14, cy - 12, px + 14, cy + 12, c);
  } else if (i == 2) {
    tft.fillTriangle(px - 14, cy - 12, px - 14, cy + 12, px, cy, c);
    tft.fillTriangle(px, cy - 12, px, cy + 12, px + 14, cy, c);
    tft.fillRect(px + 15, cy - 12, 4, 25, c);
  } else {
    // Mitte: Status als Play/Pause-Knopf
    uint8_t st = pstate;
    if (st == ST_PLAY) tft.fillTriangle(px - 11, cy - 13, px - 11, cy + 13, px + 13, cy, c);
    else if (st == ST_PAUSE) tft.fillRect(px - 11, cy - 12, 8, 25, c), tft.fillRect(px + 3, cy - 12, 8, 25, c);
    else tft.fillRect(px - 11, cy - 11, 23, 23, c);
  }
}

void buttonAction(int i);
// Tipp in den unteren Streifen: Feld 0..2 nach Drittel der Breite, sonst -1
static int npButtonAt(int x, int y) {
  if (y < NP_STRIP - 4) return -1;
  return constrain(x / 107, 0, 2);
}

static void npButtonPress(int i) {
  npPressed = i;
  npDrawSkip(i);
  if (i == 0) buttonAction(B_PREV);
  else if (i == 2) buttonAction(B_NEXT);
  else buttonAction(pstate == ST_PLAY ? B_PAUSE : B_PLAY);
}

static void npButtonRelease() {
  int i = npPressed;
  npPressed = -1;
  if (i >= 0) npDrawSkip(i);
}

// unterer Streifen: Fortschritt, Zeiten, Status und Player (aendert sich jede Sekunde)
// Fortschrittsbalken ueber den Knoepfen, Zeiten und Player rechts unter den Infos
static void npDrawStrip(bool full) {
  const int bx = 4, bw = 312, by = NP_STRIP + 1;
  uint8_t st = pstate;
  int pos = st == ST_STOP ? 0 : (int)posSec, dur = (int)durSec;
  int fill = dur > 0 ? constrain(pos * bw / dur, 0, bw) : 0;
  tft.fillRect(bx, by, fill, 5, C_LCD);
  tft.fillRect(bx + fill, by, bw - fill, 5, RGB(40, 40, 52));
  char b[16];
  tft.setTextFont(1);
  tft.setTextDatum(TL_DATUM);
  tft.setTextColor(C_LCD, TFT_BLACK);
  if (npLyrLayout()) {
    // Songtext-Vollbild: Zeiten links, Player rechts, klein ueber dem Balken
    if (dur > 0) snprintf(b, sizeof(b), "%d:%02d / %d:%02d", pos / 60, pos % 60, dur / 60, dur % 60);
    else snprintf(b, sizeof(b), "%d:%02d", pos / 60, pos % 60);
    tft.setTextPadding(90);
    tft.drawString(b, 6, LY_BOTTOM + 4);
    if (full || st != npShownState) {
      for (int i = 0; i < 3; i++) npDrawSkip(i);
      tft.setTextColor(C_INFO_LAB, TFT_BLACK);
      tft.setTextDatum(TR_DATUM);
      tft.setTextPadding(200);
      tft.drawString(npPlayerName(), 314, LY_BOTTOM + 4);
      tft.setTextDatum(TL_DATUM);
      npShownState = st;
    }
    tft.setTextPadding(0);
    npShownSec = pos;
    return;
  }
  tft.setTextSize(2);
  tft.setTextPadding(62);
  snprintf(b, sizeof(b), "%d:%02d", pos / 60, pos % 60);
  tft.drawString(b, NP_TX, NP_TIME_Y);
  tft.setTextSize(1);
  if (dur > 0) snprintf(b, sizeof(b), "/ %d:%02d", dur / 60, dur % 60);
  else b[0] = 0;
  tft.setTextPadding(320 - NP_TX - 64);
  tft.drawString(b, NP_TX + 64, NP_TIME_Y + 8);
  tft.setTextPadding(0);
  if (full || st != npShownState) {
    for (int i = 0; i < 3; i++) npDrawSkip(i);
    tft.setTextColor(C_INFO_LAB, TFT_BLACK);
    tft.setTextPadding(320 - NP_TX);
    tft.drawString(npPlayerName(), NP_TX, NP_TIME_Y + 22);
    tft.setTextPadding(0);
    npShownState = st;
  }
  npShownSec = pos;
}

// ---- Songtext im Vollbild: ohne Cover, aktuelle Zeile gross in der Mitte ----
static bool npShownLyrLayout = false;

static void npDrawLyricsFull() {
  npShownLyrVer = lyrVer;
  tft.fillRect(0, 18, 320, LY_BOTTOM - 18, TFT_BLACK);
  // vorige Zeile gedimmt oben
  npWrap(lyrPrev, -1, 24, 1, 2, C_INFO_LAB);
  // aktuelle Zeile: gross (3x), wenn sie in 3 Zeilen passt, sonst 2x
  String cur = lyrCur.length() ? lyrCur : String("...");
  int size = npWrap(cur, -1, 0, 4, 3, 0, false) <= 3 ? 3 : 2;
  int lines = npWrap(cur, -1, 0, 4, size, 0, false);
  int lh = 8 * size + 2, top = 52;
  int y = top + ((size == 3 ? 3 : 4) * lh - lines * lh) / 2;  // im Block senkrecht mittig
  npWrap(cur, -1, y, 4, size, C_PL_CUR);
  // naechste Zeile gedimmt darunter, so viel wie Platz ist
  int ny = top + (size == 3 ? 3 : 4) * lh + 8;
  int room = (LY_BOTTOM - ny) / 18;
  if (room > 0) npWrap(lyrNext, -1, ny, min(2, room), 2, C_INFO_LAB);
}

static void npDrawLyricsScreen() {
  std::vector<String> kv = currentInfoKV();
  String head = kv.size() >= 2 ? kv[1] : String("");
  if (kv.size() >= 4 && kv[3].length()) head += " - " + kv[3];
  npWrap(head, -1, 4, 1, 1, C_PL_TXT);
  tft.drawFastHLine(20, 15, 280, RGB(50, 50, 62));
  npDrawLyricsFull();
}

void npDraw() {
  npShownCov = coverVer;
  npShownInf = infoVer;
  npShownTV = titleVer;
  npShownLyrLayout = npLyrLayout();
  npShownLyrOn = lyrOn;
  npDrawBackground();
  if (npShownLyrLayout) npDrawLyricsScreen();
  else {
    npDrawCover();
    npDrawText();
  }
  npDrawStrip(true);
}

void npEnter() {
  if (fsActive) fsExit();
  npFull = true;
  if (remoteMode && !coverValid) hostSend("cover");
  npDraw();
}

void npExit() {
  npFull = false;
  fullRedraw();
}

void npUpdate() {
  bool chg = coverVer != npShownCov || infoVer != npShownInf || titleVer != npShownTV;
  if ((chg && !coverExpect) || lyrOn != npShownLyrOn || npLyrLayout() != npShownLyrLayout) npDraw();
  else {
    if (lyrOn && lyrVer != npShownLyrVer) {
      if (npShownLyrLayout) npDrawLyricsFull();
      else npDrawLyrics();
    }
    if ((int)posSec != npShownSec || pstate != npShownState) npDrawStrip(false);
  }
}

#include "btmenu.h"
#include "gamescreen.h"

// ---------------- Titel-Laufschrift ----------------
char scrollText[200];
int scrollLen = 0, scrollOff = 0;
uint32_t shownTitleVer = 0;
int shownDur = -1;

void rebuildScroll() {
  char t[160];
  portENTER_CRITICAL(&titleMux);
  strlcpy(t, trackTitle, sizeof(t));
  shownTitleVer = titleVer;
  portEXIT_CRITICAL(&titleMux);
  int d = (int)durSec;
  shownDur = d;
  if (d > 0) snprintf(scrollText, sizeof(scrollText), "%s (%d:%02d)  ***  ", t, d / 60, d % 60);
  else snprintf(scrollText, sizeof(scrollText), "%s  ***  ", t);
  scrollLen = strlen(scrollText) * 6;
}

void drawTitleScroll() {
  int d = (int)durSec;
  if (shownTitleVer != titleVer || (d > 0 && abs(d - shownDur) > 2)) {
    bool newTitle = shownTitleVer != titleVer;
    rebuildScroll();
    if (newTitle) scrollOff = 0;
  }
  fillSpriteLcd(sprTitle, TB_X + 2, TB_Y + 2);
  sprTitle.setTextFont(1);
  if (lcdTextured()) sprTitle.setTextColor(C_LCD);
  else sprTitle.setTextColor(C_LCD, C_LCD_BG);
  if (scrollLen <= sprTitle.width()) {
    sprTitle.drawString(scrollText, 0, 1);
  } else {
    sprTitle.drawString(scrollText, -scrollOff, 1);
    sprTitle.drawString(scrollText, scrollLen - scrollOff, 1);
    scrollOff = (scrollOff + 1) % scrollLen;
  }
  sprTitle.pushSprite(TB_X + 2, TB_Y + 2);
}

// ---------------- Touch-Logik ----------------
enum { TG_NONE, TG_VOL, TG_SEEK, TG_BTN, TG_LIST, TG_SBAR, TG_BAL, TG_PLBAR, TG_SKIN, TG_VIS, TG_COVER, TG_LOGO };
void togglePlView();
void nextSkin();
struct {
  bool down = false;
  int tgt = TG_NONE, btn = -1;
  int sx, sy, x, y;
  bool dragging = false;
  int scrollStart = 0;
  float seekFrac = 0;
  uint32_t t0 = 0;
} T;

bool needPlaylist = true, needSeek = true;
int lastVolDrawn = -1;
uint32_t prefsDirtyAt = 0;

bool inBtn(int i, int x, int y) {
  const Btn &b = btns[i];
  return x >= b.x - 2 && x < b.x + b.w + 2 && y >= b.y - 3 && y < b.y + b.h + 3;
}

void buttonAction(int i) {
  if (remoteMode) {
    switch (i) {
      case B_PREV: hostSend("prev"); break;
      case B_PLAY: hostSend("play"); break;
      case B_PAUSE: hostSend("playpause"); break;
      case B_STOP: hostSend("stop"); break;
      case B_NEXT: hostSend("next"); break;
      case B_SHUF:
        shuffleOn = !shuffleOn;
        userToggleAt = millis();
        hostSend("shuffle %s", shuffleOn ? "On" : "Off");
        break;
      case B_REP:
        remoteLoop = (remoteLoop + 1) % 3;
        repeatOn = remoteLoop != 0;
        userToggleAt = millis();
        hostSend("loop %s", LOOP_NAMES[remoteLoop]);
        break;
    }
    return;
  }
  switch (i) {
    case B_PREV: send(C_PREV); break;
    case B_PLAY:
      if (pstate == ST_PAUSE) send(C_PAUSE);
      else if (pstate == ST_PLAY) send(C_RESTART);
      else send(C_PLAY_IDX, selIdx >= 0 ? selIdx : max(0, (int)curIdx));
      break;
    case B_PAUSE: send(C_PAUSE); break;
    case B_STOP: send(C_STOP); break;
    case B_NEXT: send(C_NEXT); break;
    case B_EJECT: send(C_RESCAN); break;
    case B_SHUF:
      shuffleOn = !shuffleOn;
      prefsDirtyAt = millis();
      break;
    case B_REP:
      repeatOn = !repeatOn;
      prefsDirtyAt = millis();
      break;
  }
}

void setVolFromX(int x) {
  int v = constrain((x - VOL_X - 7) * 100 / (VOL_W - 14), 0, 100);
  if (v == volume) return;
  volume = v;
  if (remoteMode) {
    static uint32_t lastSent = 0;
    userVolAt = millis();
    if (millis() - lastSent > 120) {
      lastSent = millis();
      hostSend("vol %d", v);
    }
    return;
  }
  out->setVolume(v);
  prefsDirtyAt = millis();
}

void setBalFromX(int x) {
  int b = constrain((x - BAL_X - 7) * 200 / (BAL_W - 14) - 100, -100, 100);
  if (abs(b) < 15) b = 0;  // rastet in der Mitte ein wie beim Original
  if (b == remoteBal) return;
  remoteBal = b;
  userBalAt = millis();
  static uint32_t lastSent = 0;
  if (millis() - lastSent > 120) {
    lastSent = millis();
    hostSend("bal %d", b);
  }
}

#include "easter.h"

void handleTouch() {
  int x, y;
  bool pressed = readTouch(x, y);
  if (eggActive) {
    eggTouch(pressed);
    if (!eggActive) T.down = true, T.tgt = TG_NONE;  // Tipp hat beendet: Loslassen loest nichts aus
    if (!pressed) T.down = false;
    return;
  }
  if (standby) {
    // Beruehrung weckt nur auf, loest aber nichts aus
    if (pressed && !T.down) {
      T.down = true;
      T.tgt = TG_NONE;
      leaveStandby();
    }
    if (!pressed) T.down = false;
    return;
  }
  if (gmShow) {
    // Spielbild: Tipp wechselt zum Player, loest dort aber nichts aus
    if (pressed && !T.down) {
      T.down = true;
      T.tgt = TG_NONE;
      gmExit();
    }
    if (!pressed) T.down = false;
    return;
  }
  if (fsActive) {
    fsTouch(pressed);
    if (!pressed) T.down = false;
    return;
  }
  if (btMenu) {
    if (pressed && !T.down) {
      T.down = true;
      T.tgt = TG_NONE;
      btMenuTap(x, y);
    }
    if (!pressed) T.down = false;
    return;
  }
  // EJECT gedrueckt halten -> Menue Audio-Ausgabe (Bluetooth)
  if (pressed && T.down && T.tgt == TG_BTN && T.btn == B_EJECT && millis() - T.t0 > 800) {
    drawButton(B_EJECT, false);
    T.tgt = TG_NONE;
    btMenuEnter();
    return;
  }
  // Visualisierung gedrueckt halten -> Vollbild
  if (npFull) {
    // Vollbild-Infos: Knoepfe unten steuern, jeder andere Tipp schliesst
    if (pressed && !T.down) {
      T.down = true;
      T.tgt = TG_NONE;
      int b = npButtonAt(x, y);
      if (b >= 0) npButtonPress(b);
      else if (npLyrLayout()) {
        npLyrFull = false;  // Songtext-Vollbild -> zurueck zur Cover-Ansicht
        npDraw();
      } else if (lyrOn && x >= NP_TX - 10) {
        npLyrFull = true;  // Tipp auf den Songtext -> Songtext gross
        npDraw();
      } else npExit();
    }
    if (!pressed && T.down) {
      T.down = false;
      npButtonRelease();
    }
    return;
  }
  // Cover gedrueckt halten -> Vollbild mit Cover und Infos
  if (pressed && T.down && T.tgt == TG_COVER && millis() - T.t0 > 600) {
    T.tgt = TG_NONE;
    npEnter();
    return;
  }
  if (pressed && T.down && T.tgt == TG_LOGO && millis() - T.t0 > 800) {  // Logo halten: Easter Egg
    T.tgt = TG_NONE;
    eggStart();
    return;
  }
  if (pressed && T.down && T.tgt == TG_VIS && millis() - T.t0 > 600) {
    T.tgt = TG_NONE;
    fsEnter();
    if (fsActive) fsDown = fsHoldDone = true;  // Loslassen nicht als "naechster Effekt" werten
    return;
  }
  if (pressed && !T.down) {
    T.down = true;
    T.t0 = millis();
    T.sx = T.x = x;
    T.sy = T.y = y;
    T.dragging = false;
    T.tgt = TG_NONE;
    host.printf("Touch %d,%d raw %d,%d\n", x, y, lastRawX, lastRawY);
    if (y >= 44 && y < 62 && x >= BAL_X - 6 && remoteMode) {
      T.tgt = TG_BAL;
      setBalFromX(x);
    } else if (y >= 44 && y < 62 && x >= VOL_X - 6 && x < BAL_X - 6) {
      T.tgt = TG_VOL;
      setVolFromX(x);
    } else if (y >= VIS_Y - 4 && y < VIS_Y + VIS_H + 3 && x < PX + PW) {
      T.tgt = TG_VIS;  // Visualisierung: Spektrum -> Oszilloskop -> aus
    } else if (y >= 61 && y < 76 && pstate != ST_STOP && durSec > 0) {
      T.tgt = TG_SEEK;
    } else if (y < 13) {
      T.tgt = TG_SKIN;  // WINAMP-Titelleiste: naechster Skin
    } else if (y >= PL_TOP && y < LIST_Y - 3) {
      T.tgt = TG_PLBAR;  // Titelleiste der Playlist: Ansicht umschalten
    } else if (y >= LIST_Y - 2 && plView == 1 && x < LIST_X + 5 + COVER_W + 3) {
      T.tgt = TG_COVER;  // Cover: tippen = zurueck zur Playlist, halten = Vollbild
    } else if (y >= LIST_Y - 2 && plView == 1) {
      T.tgt = TG_PLBAR;  // in der Now-Playing-Ansicht schaltet jeder Tipp zurueck
    } else if (y >= LIST_Y - 2 && x >= SB_X - 4) {
      T.tgt = TG_SBAR;
    } else if (y >= LIST_Y - 2) {
      T.tgt = TG_LIST;
      T.scrollStart = scrollTop;
    } else if (y >= 78 && y < 98 && x >= 268) {
      T.tgt = TG_LOGO;  // CYDamp-Logo rechts in der Knopfleiste (bei Skins deren Logo)
    } else {
      for (int i = 0; i < B_COUNT; i++)
        if (inBtn(i, x, y)) {
          T.tgt = TG_BTN;
          T.btn = i;
          drawButton(i, true);
          break;
        }
    }
  }
  if (pressed && T.down) {
    T.x = x;
    T.y = y;
    switch (T.tgt) {
      case TG_VOL: setVolFromX(x); break;
      case TG_BAL: setBalFromX(x); break;
      case TG_SEEK:
        T.seekFrac = constrain((x - SEEK_X - THUMB_W / 2) / (float)(SEEK_W - THUMB_W), 0.0f, 1.0f);
        drawSeek(T.seekFrac, true);
        break;
      case TG_LIST:
        if (abs(y - T.sy) > 6) T.dragging = true;
        if (T.dragging) {
          int ns = T.scrollStart - (y - T.sy) / ROW_H;
          if (ns != scrollTop) {
            scrollTop = ns;
            needPlaylist = true;
          }
        }
        break;
      case TG_SBAR: {
        int n = listSize();
        int ns = (y - LIST_Y) * n / LIST_H - ROWS / 2;
        if (ns != scrollTop) {
          scrollTop = ns;
          needPlaylist = true;
        }
        break;
      }
    }
  }
  if (!pressed && T.down) {
    T.down = false;
    switch (T.tgt) {
      case TG_BTN:
        drawButton(T.btn, false);
        if (inBtn(T.btn, T.x, T.y)) {
          buttonAction(T.btn);
          if (T.btn == B_SHUF || T.btn == B_REP) drawButton(T.btn, false);
        }
        break;
      case TG_VOL:
        if (remoteMode) {
          hostSend("vol %d", (int)volume);
          userVolAt = millis();
        }
        break;
      case TG_SEEK:
        if (remoteMode) {
          float s = T.seekFrac * durSec;
          hostSend("seek %.1f", s);
          remotePos = s;
          remotePosAt = millis();
          posSec = s;
        } else {
          send(C_SEEK, (int32_t)(T.seekFrac * 1000));
        }
        break;
      case TG_BAL:
        hostSend("bal %d", remoteBal);
        userBalAt = millis();
        break;
      case TG_COVER:
      case TG_PLBAR:
        togglePlView();
        break;
      case TG_SKIN:
        nextSkin();
        break;
      case TG_VIS:
        visMode = (visMode + 1) % VM_COUNT;
        visGen++;
        prefs.putInt("vism", visMode);
        break;
      case TG_LIST:
        if (!T.dragging && remoteMode) {
          int idx = scrollTop + (T.sy - LIST_Y) / ROW_H;
          if (idx >= 0 && idx < (int)remoteRows.size()) {
            remoteActive = idx;
            userPlayerAt = millis();
            needPlaylist = true;
            hostSend("player %d", idx);
          }
        } else if (!T.dragging) {
          int idx = scrollTop + (T.sy - LIST_Y) / ROW_H;
          if (idx >= 0 && idx < plSize()) {
            selIdx = idx;
            needPlaylist = true;
            send(C_PLAY_IDX, idx);
          }
        }
        break;
    }
    T.tgt = TG_NONE;
  }
}

// ---------------- Host-Protokoll ----------------
void screenshot() {
  static uint16_t line[320];
  host.print("SCR\n");
  for (int y = 0; y < 240; y++) {
    tft.readRect(0, y, 320, 1, line);
    host.write((uint8_t *)line, sizeof(line));
  }
  host.flush();
}

void setPlaylistTitle() {
  if (standby || fsActive || npFull || btMenu) return;  // Remote an/aus soll Standby/Vollbild nicht uebermalen
  if (plView == 1) titleBar(PL_TOP, "WINAMP NOW PLAYING");
  else titleBar(PL_TOP, remoteMode ? "WINAMP PLAYLIST - PLAYER" : "WINAMP PLAYLIST");
}

// ---------------- Skins ----------------
const char *skinName(int i) { return i == 0 ? "CYDamp" : SKINS[i - 1]->name; }

void selectSkin(int i) {
  if (i < 0 || i > SKIN_COUNT) i = 0;
  skinIdx = i;
  S = i ? SKINS[i - 1] : nullptr;
  builtinColors();
  if (S) {
    const uint16_t *c = S->col;
    C_FACE = c[K_FACE];
    C_FACE_HI = c[K_FACE_HI];
    C_FACE_LO = c[K_FACE_LO];
    C_TRACK = c[K_FACE_LO];
    C_LABEL = c[K_LABEL];
    C_LCD_BG = c[K_LCD_BG];
    C_LCD = c[K_LCD_TEXT];
    C_LCD_DIM = c[K_LCD_DIM];
    C_PL_TXT = c[K_PL_TEXT];
    C_PL_CUR = c[K_PL_CUR];
    C_PL_BG = c[K_PL_BG];
    C_PL_SEL = c[K_PL_SEL];
    C_INFO_LAB = c[K_PL_LAB];
  }
  setVisColors();
}

void fullRedraw() {
  if (gmShow) {  // z.B. Skin per App gewechselt: Player zeigen, nach GM_IDLE_MS wieder das Spielbild
    gmShow = false;
    free(gmStrip);
    gmStrip = nullptr;
  }
  if (standby) {  // z.B. Vollbild beendet oder Skin gewechselt per App, waehrend der CYD schlaeft
    drawStandby(true);
    needPlaylist = true;  // beim Aufwachen
    return;
  }
  drawSkin();
  setPlaylistTitle();
  drawVolume(volume);
  drawBalance(remoteBal);
  uint8_t st = pstate;
  drawTime(st == ST_STOP ? 0 : (int)posSec, st == ST_STOP);
  drawStateIcon(st);
  drawInfo();
  bool show = st != ST_STOP && durSec > 0;
  drawSeek(show ? posSec / durSec : 0, show);
  needPlaylist = true;
}

void nextSkin() {
  selectSkin((skinIdx + 1) % (SKIN_COUNT + 1));
  prefs.putString("skin", skinName(skinIdx));
  host.printf("Skin: %s\n", skinName(skinIdx));
  fullRedraw();
}

void togglePlView() {
  plView = plView ? 0 : 1;
  prefs.putInt("view", plView);
  setPlaylistTitle();
  needPlaylist = true;
  if (plView == 1 && remoteMode && !coverValid) hostSend("cover");
}

void enterRemote() {
  if (remoteMode) return;
  if (btEnabled) {
    // Bridge kommt, Bluetooth laeuft: neu starten, damit der Speicher wieder frei ist (der Stack laesst
    // sich nicht sauber beenden). Nach dem Neustart bleibt Bluetooth aus, solange die Bridge da ist.
    host.println("Bridge verbunden - Neustart ohne Bluetooth");
    delay(100);
    ESP.restart();
  }
  send(C_STOP);
  delay(30);
  localVolume = volume;
  localShuffle = shuffleOn;
  localRepeat = repeatOn;
  remoteRows.clear();
  remoteHist.clear();
  remoteLastTrack = "";
  remoteRowsRaw = "";
  remoteActive = -1;
  remoteRowsVer++;
  coverValid = false;
  coverExpect = 0;
  infoKV.clear();
  infoRaw = "";
  infoVer++;
  // Cover-Puffer nur im Fernsteuer-Modus belegen (lokal mit Bluetooth wird der Speicher knapp)
  if (!coverBuf) coverBuf = (uint16_t *)malloc(COVER_W * COVER_H * 2);
  remoteMode = true;
  hostSend("cover");  // Cover neu anfordern (z.B. nach Neustart des CYD)
  hostSend("game");   // ebenso das Spielbild, falls ein Steam-Spiel laeuft
  kbps = 0;
  khz = 0;
  setTitle("Fernsteuerung aktiv - warte auf Player...");
  setPlaylistTitle();
  needPlaylist = true;
}

void leaveRemote() {
  if (!remoteMode) return;
  remoteMode = false;
  coverValid = false;
  coverExpect = 0;
  free(coverBuf);
  coverBuf = nullptr;
  gmDrop();
  pstate = ST_STOP;
  posSec = 0;
  durSec = 0;
  volume = localVolume;
  out->setVolume(volume);
  shuffleOn = localShuffle;
  repeatOn = localRepeat;
  remoteBal = 0;
  setTitle("CYDamp - Fernsteuerung beendet");
  setPlaylistTitle();
  needPlaylist = true;
}

uint32_t loopIdleUs = 0, loopFrames = 0;  // fuer "X": Leerlauf der Hauptschleife und gezeichnete Bilder

void handleTrackLine(char *l) {
  // Status, Artist, Titel, Pos, Laenge, Vol, Shuffle, Loop[, Balance]
  char *f[9];
  int n = 0;
  f[n++] = l;
  for (char *p = l; *p && n < 9; p++)
    if (*p == '\t') {
      *p = 0;
      f[n++] = p + 1;
    }
  if (n < 8) return;
  if (n >= 9 && f[8][0] && T.tgt != TG_BAL && millis() - userBalAt > 1500)
    remoteBal = constrain(atoi(f[8]), -100, 100);

  uint8_t st = !strcmp(f[0], "Playing") ? ST_PLAY : !strcmp(f[0], "Paused") ? ST_PAUSE : ST_STOP;
  pstate = st;
  stereo = true;

  String track;
  if (f[1][0] && f[2][0]) track = String(f[1]) + " - " + f[2];
  else track = f[2][0] ? String(f[2]) : String(f[1]);
  if (track.length() && track != remoteLastTrack) {
    remoteLastTrack = track;
    xSemaphoreTake(plMutex, portMAX_DELAY);
    remoteHist.push_back(track);
    if (remoteHist.size() > 100) remoteHist.erase(remoteHist.begin());
    remoteRowsVer++;
    xSemaphoreGive(plMutex);
  }
  if (track.length()) {
    char buf[160];
    snprintf(buf, sizeof(buf), "%d. %s", (int)remoteHist.size(), track.c_str());
    portENTER_CRITICAL(&titleMux);
    bool changed = strcmp(trackTitle, buf) != 0;
    portEXIT_CRITICAL(&titleMux);
    if (changed) setTitle(buf);
  } else if (st == ST_STOP) {
    setTitle("Fernsteuerung aktiv - kein Player spielt");
  }

  if (T.tgt != TG_SEEK) {
    remotePos = atof(f[3]);
    remotePosAt = millis();
    posSec = remotePos;
  }
  durSec = atof(f[4]);

  int v = atoi(f[5]);
  if (f[5][0] && v >= 0 && T.tgt != TG_VOL && millis() - userVolAt > 1500) volume = constrain(v, 0, 100);
  if (millis() - userToggleAt > 1500) {
    if (f[6][0] == '0' || f[6][0] == '1') shuffleOn = f[6][0] == '1';
    for (int i = 0; i < 3; i++)
      if (!strcmp(f[7], LOOP_NAMES[i])) remoteLoop = i;
    repeatOn = remoteLoop != 0;
  }
}

void handleHostLine(char *l) {
  if (l[0] == '?' && l[1] == 0) {  // wer bin ich: Apps erkennen daran einen CYD mit anderer Firmware am selben PC
    host.printf("#id\tCYDamp\t%s\n", APP_VERSION);
    return;
  }
  if (!strcmp(l, "S")) {
    screenshot();  // dauert ~3,5 s - in der Zeit kommt nichts von der Bridge
    lastHostMsg = millis();
    return;
  }
  if (l[0] == 'L' && (l[1] == 0 || l[1] == '\t')) {
    // Songtext: "L" = keiner, "L\t<vorige>\t<aktuelle>\t<naechste>"
    lyrOn = l[1] == '\t';
    lyrPrev = lyrOn ? tabField(l + 2, 0) : "";
    lyrCur = lyrOn ? tabField(l + 2, 1) : "";
    lyrNext = lyrOn ? tabField(l + 2, 2) : "";
    lyrVer++;
    return;
  }
  if (l[0] == 'E' && l[1] == '\t') {
    // Wetter: "E\t<Temp>\t<Code>\t<Beschreibung>\t<Min>\t<Max>\t<Ort>"
    const char *f = l + 2;
    wxTemp = tabField(f, 0).toInt();
    wxCode = tabField(f, 1).toInt();
    wxDesc = tabField(f, 2);
    wxMin = tabField(f, 3).toInt();
    wxMax = tabField(f, 4).toInt();
    wxPlace = tabField(f, 5);
    wxValid = true;
    wxVer++;
    return;
  }
  if (l[0] == 'Z' && l[1] == ' ') {
    // Uhrzeit von der Bridge: "Z <Unix-Zeit> <Abstand Ortszeit zu UTC in s>"
    char *e;
    long long unix = strtoll(l + 2, &e, 10);
    long off = strtol(e, nullptr, 10);
    if (unix > 1600000000LL) {
      clockBase = unix + off;
      clockBaseMs = millis();
      bool first = !clockSet;
      clockSet = true;
      if (standby && first) drawStandby(true);  // "kommt von der Bridge" durch die Uhr ersetzen
    }
    return;
  }
  if (l[0] == 'X' && l[1] == 0) {
    // Test: Speicher, Bluetooth-Status und Auslastung der Hauptschleife seit dem letzten "X"
    static uint32_t xAt = 0, xIdle = 0, xFrames = 0;
    uint32_t us = micros(), span = us - xAt;
    int load = xAt ? 100 - (int)((uint64_t)(loopIdleUs - xIdle) * 100 / span) : -1;
    float fps = xAt ? (loopFrames - xFrames) * 1e6f / span : 0;
    xAt = us, xIdle = loopIdleUs, xFrames = loopFrames;
    host.printf("#heap frei=%u min=%u block=%u bt=%d ziel=%s geraete=%d unterlauf=%u last=%d%% fps=%.1f\n",
                  ESP.getFreeHeap(), ESP.getMinFreeHeap(), ESP.getMaxAllocHeap(), btSearchPaused ? -btState() : btState(), btTarget, (int)btDevN,
                  (unsigned)btUnderruns, load, fps);
    for (int i = 0; i < btDevN; i++) host.printf("#bt %d %s %d\n", i, btDevs[i].name, btDevs[i].rssi);
    if (fsUsN) host.printf("#vollbild senden=%u us bild=%u us\n", fsUsPush / fsUsN, fsUsFrame / fsUsN);
    fsUsPush = fsUsFrame = fsUsN = 0;
    return;
  }
  if (l[0] == 'R' && l[1] == 0) {  // WLANs suchen
    if (btEnabled) host.print("#wifi\terr=bt\n");  // Bluetooth belegt Funk und Speicher
    else netScanStart();
    return;
  }
  if (l[0] == 'G' && l[1] == ' ') {  // App anmelden (Schluessel fuers WLAN), nur ueber USB
    if (!netViaTcp) {
      netLoadKeys();
      netAddKey(l + 2);
      host.print("#paired\n");
    }
    return;
  }
  if (l[0] == 'J' && (l[1] == 0 || l[1] == '\t')) {
    netConfigure(l[1] ? l + 2 : nullptr);  // WLAN einrichten (nur ueber USB)
    return;
  }
  if (l[0] == 'Q' && l[1] == 0) {
    // Einstellungen fuer die Companion-App: eine Zeile, Felder durch Tab getrennt, Listen durch '|'
    host.printf("#cfg\tskin=%d\tskins=CYDamp", skinIdx);
    for (int i = 0; i < SKIN_COUNT; i++) host.printf("|%s", SKINS[i]->name);
    host.printf("\tvism=%d\tview=%d\tfx=%d\tfxs=", visMode, plView, fsPreset);
    for (int i = 0; i < FX_COUNT; i++) host.printf(i ? "|%s" : "%s", FX_NAMES[i]);
    host.printf("\tout=%d\tbttgt=%s\tbt=%d\tfs=%d\tnp=%d\tnpl=%d\tbm=%d\tstandby=%d\tsh=%d\trp=%d\tlp=%d\theap=%u",
                  btChosen ? 1 : 0, btTarget, btSearchPaused ? -btState() : btState(), fsActive ? 1 : 0,
                  npFull ? 1 : 0, npLyrFull ? 1 : 0, btMenu ? 1 : 0, standby ? 1 : 0, shuffleOn ? 1 : 0,
                  repeatOn ? 1 : 0, remoteLoop, ESP.getFreeHeap());
    host.printf("\tgm=%d\tgmv=%d", gmShow ? 1 : 0, gmValid ? 1 : 0);
    host.printf("\twifi=%d\twid=%s\tip=%s\twssid=%s\n", netState(), netOn ? netId : "",
                netState() >= 2 ? WiFi.localIP().toString().c_str() : "", netSsid);
    return;
  }
  if (l[0] == 'U' && (l[1] == 0 || l[1] == ' ')) {
    int x, y;
    if (l[1] == ' ' && sscanf(l + 2, "%d %d", &x, &y) == 2) {
      if (!vtActive || vtRelease) vtSeen = false;  // neuer Druck
      vtX = constrain(x, 0, 319);
      vtY = constrain(y, 0, 239);
      vtRelease = false;
      vtActive = true;
    } else {
      vtRelease = true;
    }
    return;
  }
  if (l[0] == 'W' && l[1] == ' ') {
    // Playlist-Bereich: "W 0" Liste, "W 1" Cover + Infos
    if ((l[2] == '1') != (plView == 1)) togglePlView();
    return;
  }
  if (l[0] == 'B' && l[1] == ' ') {
    // Test: "B M" Menue, "B 0"/"B 1" Ausgabe intern/Bluetooth (Neustart), "B -" neu suchen, "B =Name" waehlen
    if (l[2] == 'M') btMenu ? btMenuExit() : btMenuEnter();
    else if ((l[2] == '0' || l[2] == '1') && remoteMode && !btEnabled) {
      // Fernsteuer-Modus: Bluetooth laeuft nicht, nur umstellen (gilt, sobald lokal gespielt wird)
      btChosen = l[2] == '1';
      prefs.putInt("out", btChosen ? 1 : 0);
      if (btMenu) btMenuDraw();
    } else if (l[2] == '0' || l[2] == '1') btApplyAndRestart(l[2] - '0', false);
    else if (l[2] == '-') btApplyAndRestart(1, true);
    else if (l[2] == '=') btChoose(l + 3);
    else if (l[2] == 'P' && !remoteMode) send(C_PLAY_IDX, atoi(l + 3));  // "B P 0" lokalen Titel spielen
    else if (l[2] == 'S' && !remoteMode) send(C_STOP);
    return;
  }
  if (l[0] == 'N' && l[1] == ' ') {
    // Test: "N 1" Vollbild Cover+Infos an, "N 0" aus
    npLyrFull = l[2] == '2';  // "N 2" = gleich mit grossem Songtext
    if (l[2] != '0' && npFull) npDraw();
    else if (l[2] != '0' && !npFull) npEnter();
    else if (l[2] == '0' && npFull) npExit();
    return;
  }
  if (l[0] == 'Y' && l[1] == ' ') {
    // Test: "Y 1" Standby an, "Y 0" aus
    if (l[2] == '1' && !standby) enterStandby();
    else if (l[2] == '0' && standby) leaveStandby();
    return;
  }
  if (l[0] == 'F' && l[1] == ' ') {
    lastHostMsg = millis();
    fsHostLine(l);
    return;
  }
  if (l[0] == 'M' && l[1] == ' ') {
    // Visualisierung: 0 Spektrum, 1 Oszilloskop, 2 aus, 3 Vollbild an/aus, "M 3 n" Vollbild mit Effekt n
    if (atoi(l + 2) == 3) {
      if (l[3] == ' ') fsPreset = atoi(l + 4);
      if (!fsActive) fsEnter();
      else if (l[3] == ' ') fsSelectPreset(fsPreset);
      else fsExit();
      return;
    }
    visMode = constrain(atoi(l + 2), 0, VM_COUNT - 1);
    visGen++;
    prefs.putInt("vism", visMode);
    return;
  }
  if (l[0] == 'K' && (l[1] == 0 || l[1] == ' ')) {
    // Skin waehlen: "K" = naechster, "K n" = Nummer n (0 = eingebaut)
    if (l[1] == ' ') skinIdx = atoi(l + 2) - 1 + SKIN_COUNT + 1;
    nextSkin();
    return;
  }
  if (l[0] == 'H' && l[1] == 0) {
    lastHostMsg = millis();
    enterRemote();
    return;
  }
  if (l[0] == 'V' && l[1] == ' ') {
    lastHostMsg = millis();
    enterRemote();
    for (int b = 0; b < VIS_BARS && l[2 + b]; b++) hostBars[b] = max(0, l[2 + b] - '0');
    // optional: " <50 Wellenform-Punkte>" fuers Oszilloskop
    const char *w = (strlen(l) > 2 + VIS_BARS) ? l + 2 + VIS_BARS : nullptr;
    hostWaveOk = w && *w == ' ' && strlen(w + 1) >= WAVE_PTS;
    if (hostWaveOk)
      for (int i = 0; i < WAVE_PTS; i++) hostWave[i] = constrain(w[1 + i] - '0', 0, VIS_H - 1);
    hostBarsAt = millis();
    return;
  }
  if (l[0] == 'T' && l[1] == '\t') {
    lastHostMsg = millis();
    enterRemote();
    handleTrackLine(l + 2);
    return;
  }
  // "I\t<Label>\t<Wert>\t..." Track-Infos fuer die Now-Playing-Ansicht
  if (l[0] == 'I' && l[1] == '\t') {
    lastHostMsg = millis();
    enterRemote();
    String raw(l + 2);
    if (raw == infoRaw) return;
    infoRaw = raw;
    std::vector<String> kv;
    for (char *p = l + 2; p;) {
      char *t = strchr(p, '\t');
      if (t) *t = 0;
      kv.push_back(p);
      p = t ? t + 1 : nullptr;
    }
    infoKV.swap(kv);
    infoVer++;
    return;
  }
  // "C <w> <h> <bytes>" danach <bytes> Rohdaten RGB565 (big endian, so wie pushImage sie ans Display schickt); bytes=0 -> kein Cover
  if (l[0] == 'C' && l[1] == ' ') {
    lastHostMsg = millis();
    int w = 0, h = 0, n = 0;
    sscanf(l + 2, "%d %d %d", &w, &h, &n);
    if (n == 0) {
      coverValid = false;
      coverVer++;
    } else if (w == COVER_W && h == COVER_H && n == COVER_W * COVER_H * 2 && coverBuf) {
      coverExpect = n;
      coverGot = 0;
      coverStartAt = millis();
      coverValid = false;
    }
    return;
  }
  // "D <bytes>" danach <bytes> JPEG: Bild des laufenden Steam-Spiels; bytes=0 -> kein Spiel
  if (l[0] == 'D' && l[1] == ' ') {
    lastHostMsg = millis();
    gmReceive(atoi(l + 2));
    return;
  }
  // "P\t<aktiv>\t<Name>\t<P|A|S>\t<Titel>\t<Name>\t..."
  if (l[0] == 'P' && l[1] == '\t') {
    lastHostMsg = millis();
    enterRemote();
    if (millis() - userPlayerAt > 1500) {
      int a = atoi(l + 2);
      if (a != remoteActive) {
        remoteActive = a;
        needPlaylist = true;
      }
    }
    char *rest = strchr(l + 2, '\t');
    String raw = rest ? String(rest) : String();
    if (raw == remoteRowsRaw) return;
    remoteRowsRaw = raw;
    std::vector<char *> tok;
    for (char *p = rest ? rest + 1 : nullptr; p;) {
      tok.push_back(p);
      p = strchr(p, '\t');
      if (p) *p++ = 0;
    }
    std::vector<String> rows;
    for (size_t i = 0; i + 3 <= tok.size(); i += 3) {
      String name = tok[i];
      char stc = tok[i + 1][0];
      String title = tok[i + 2];
      while (name.length() < 9) name += ' ';
      const char *sym = stc == 'P' ? "\x10" : stc == 'A' ? "\xBA" : "\xFE";
      rows.push_back(name + sym + " " + (title.length() ? title : String("-")));
    }
    xSemaphoreTake(plMutex, portMAX_DELAY);
    remoteRows.swap(rows);
    remoteRowsVer++;
    xSemaphoreGive(plMutex);
  }
}

// Empfangene Bytes verarbeiten: Zeilen, nach "C ..." die Rohdaten des Covers (koennen mitten im Block beginnen)
static void feedSerial(const uint8_t *p, size_t n) {
  static char buf[400];
  static int len = 0;
  while (n) {
    if (gmExpect) {
      size_t k = gmFeed(p, n);
      p += k;
      n -= k;
      continue;
    }
    if (coverExpect) {
      size_t k = min(n, coverExpect - coverGot);
      memcpy((uint8_t *)coverBuf + coverGot, p, k);
      coverGot += k;
      p += k;
      n -= k;
      if (coverGot >= coverExpect) {
        coverExpect = 0;
        coverValid = true;
        coverVer++;
      }
      continue;
    }
    char c = (char)*p++;
    n--;
    if (c == '\r') continue;
    if (c == '\n') {
      buf[len] = 0;
      if (len) handleHostLine(buf);
      len = 0;
    } else if (len < (int)sizeof(buf) - 1) {
      buf[len++] = c;
    }
  }
}

void pollSerial() {
  // blockweise lesen: Serial.read() je Byte kostet jedes Mal Mutex und Treiberaufruf
  static uint8_t in[256];
  if (coverExpect && millis() - coverStartAt > 3000) {
    coverExpect = 0;  // Uebertragung abgebrochen - Rest wird als Zeilen verworfen
    coverVer++;
  }
  if (gmExpect && millis() - gmStartAt > 5000) gmExpect = 0;  // Spielbild abgebrochen (bleibt ungueltig)
  int avail;
  while ((avail = Serial.available()) > 0) {
    size_t got = Serial.read(in, min((size_t)avail, sizeof(in)));
    if (!got) break;
    netViaTcp = false;  // USB spricht: Antworten wieder ueber USB
    feedSerial(in, got);
  }
  netPoll();
}

// ---------------- Setup / Loop ----------------
void setup() {
  Serial.setRxBufferSize(4096);
  Serial.begin(460800);
  randomSeed(esp_random());
  // BLE wird nie gebraucht (Bluetooth-Ausgabe nur klassisch, siehe btStartStack). Die Bibliothek haelt den
  // Controller-Speicher sonst ab dem Start reserviert - schon jetzt freigeben, dann hat jeder Modus mehr Heap.
  esp_bt_controller_mem_release(ESP_BT_MODE_BLE);

  prefs.begin("cydamp", false);
  volume = prefs.getInt("vol", 60);
  shuffleOn = prefs.getBool("shuf", false);
  repeatOn = prefs.getBool("rep", true);
  plView = prefs.getInt("view", 0);
  visMode = constrain(prefs.getInt("vism", VM_SPECTRUM), 0, VM_COUNT - 1);
  fsPreset = prefs.getInt("fx", 0);

  tft.init();
  tft.setRotation(1);
  // Texte kommen als CP437 (Umlaute im eingebauten GLCD-Font), nicht als UTF-8
  tft.setAttribute(UTF8_SWITCH, 0);
  tft.setAttribute(CP437_SWITCH, 1);
  ledcSetup(BL_CH, 5000, 8);  // Hintergrundbeleuchtung dimmbar (Standby)
  ledcAttachPin(TFT_BL, BL_CH);
  setBacklight(255);
  touchPinsInit();

  visInit();
  {
    // gespeicherten Skin per Name suchen (Reihenfolge kann sich durch neue .wsz aendern)
    String sk = prefs.getString("skin", "CYDamp");
    int found = 0;
    for (int i = 1; i <= SKIN_COUNT; i++)
      if (sk == skinName(i)) found = i;
    selectSkin(found);
  }
  drawSkin();
  setPlaylistTitle();  // gespeicherte Ansicht
  drawVolume(volume);
  lastVolDrawn = volume;
  drawTime(0, true);
  drawStateIcon(ST_STOP);
  drawInfo();
  drawSeek(0, false);

  sdSPI.begin(SD_SCK, SD_MISO, SD_MOSI, SD_CS);

  out = new CydOut();
  out->SetOutputModeMono(true);
  out->setVolume(volume);
  mp3 = new AudioGeneratorMP3();

  cmdQ = xQueueCreate(16, sizeof(Msg));
  plMutex = xSemaphoreCreateMutex();
  xTaskCreatePinnedToCore(audioTask, "audio", 12288, nullptr, 5, nullptr, 0);

  host.printf("Speicher frei: %u (groesster Block %u)\n", ESP.getFreeHeap(), ESP.getMaxAllocHeap());
  prefs.getString("bttgt", "").toCharArray(btTarget, sizeof(btTarget));
  // Bluetooth erst starten, wenn klar ist, dass keine Bridge da ist (siehe loop): im Fernsteuer-Modus
  // kommt der Ton vom PC, und der Speicher wird fuer Cover und Vollbild-Visualisierung gebraucht
  btChosen = prefs.getInt("out", 0) == 1;
  netStart();  // WLAN, falls eingerichtet
}

void loop() {
  static uint32_t lastFrame = 0, shownPlVer = 0;
  static int shownSec = -1, shownCur = -2, shownKbps = -1, shownKhz = -1;
  static uint8_t shownState = 255;
  static bool shownStereo = false;
  static int lastSeekPx = -1;

  // Touch reicht alle 10 ms (jede Abfrage taktet ~120 us lang den XPT2046 per Software)
  static uint32_t lastTouchAt = 0;
  if (millis() - lastTouchAt >= 10) {
    lastTouchAt = millis();
    handleTouch();
  }
  pollSerial();

  uint32_t now = millis();
  if (now - lastFrame < 33) {
    uint32_t t = micros();
    delay(2);
    loopIdleUs += micros() - t;
    return;
  }
  lastFrame = now;
  loopFrames++;

  if (remoteMode && now - lastHostMsg > 4000) leaveRemote();
  // lokal: jetzt Bluetooth. Mit WLAN laenger warten (die Bridge braucht ein paar Sekunden ins Netz), und
  // vorher das WLAN abschalten - beides zusammen ist ohne PSRAM zu viel fuer Speicher und Funk
  if (btChosen && !btEnabled && !remoteMode && now > (netOn ? 20000u : 6000u)) {
    netStop();
    btStartStack();
  }
  if (remoteMode && pstate == ST_PLAY && T.tgt != TG_SEEK) {
    float p = remotePos + (now - remotePosAt) / 1000.0f;
    posSec = (durSec > 0) ? min(p, (float)durSec) : p;
  }
  if (pstate == ST_PLAY || T.down || btMenu || gmValid) lastActive = now;  // im Menue und beim Spielen kein Standby
  if (T.down) gmTouchAt = now;
  if (!standby && now - lastActive > STANDBY_MS) enterStandby();
  static uint8_t sbLastState = ST_STOP;
  uint8_t sbState = pstate;
  bool startedPlaying = sbState == ST_PLAY && sbLastState != ST_PLAY;
  sbLastState = sbState;
  if (startedPlaying && !remoteMode) btSearchAgain();  // Play: Lautsprecher wieder suchen
  btSearchTick(btMenu);                                // im Audio-Menue immer suchen
  // Spielbild: ein anderes Vollbild (per App oder Halten) hat uebernommen bzw. das Spiel ist beendet
  if (gmShow && (standby || npFull || fsActive || btMenu || eggActive)) gmShow = false;
  if (gmShow && !gmValid && !gmExpect) gmExit();
  // nach GM_IDLE_MS ohne Beruehrung zurueck zum Spielbild (nicht aus Visualisierung, Audio-Menue, Spielerei)
  if (!gmShow && gmValid && remoteMode && !standby && !fsActive && !btMenu && !eggActive && !T.down &&
      now - gmTouchAt > GM_IDLE_MS) {
    npFull = false;
    gmEnter();
  }
  if (gmShow) {
    gmUpdate();
    return;
  }
  if (standby) {
    if (startedPlaying) leaveStandby();  // Musik geht los -> aufwachen
    else {
      drawStandby(false);
      return;
    }
  }
  if (eggActive) {
    eggFrame();
    return;
  }
  if (fsActive) {
    fsFrame();
    return;
  }
  if (npFull) {
    npUpdate();
    return;
  }
  if (btMenu) {
    btMenuUpdate();
    return;
  }

  static bool shownShuf = false, shownRep = false;
  static int shownLoop = -1;
  if (shuffleOn != shownShuf) {
    shownShuf = shuffleOn;
    if (!(T.down && T.tgt == TG_BTN && T.btn == B_SHUF)) drawButton(B_SHUF, false);
  }
  if (repeatOn != shownRep || remoteLoop != shownLoop) {
    shownRep = repeatOn;
    shownLoop = remoteLoop;
    if (!(T.down && T.tgt == TG_BTN && T.btn == B_REP)) drawButton(B_REP, false);
  }

  updateVis();
  drawTitleScroll();

  uint8_t st = pstate;
  int sec = (int)posSec;
  if (st != shownState) {
    drawStateIcon(st);
    needSeek = true;
  }
  // Zeit blinkt bei Pause wie im Original
  bool blank = (st == ST_PAUSE) && ((now / 500) % 2);
  static bool shownBlank = false;
  if (sec != shownSec || st != shownState || blank != shownBlank) {
    drawTime(st == ST_STOP ? 0 : sec, st == ST_STOP || blank);
    shownSec = sec;
    shownBlank = blank;
  }
  if (st != shownState || kbps != shownKbps || khz != shownKhz || stereo != shownStereo) {
    drawInfo();
    shownKbps = kbps;
    shownKhz = khz;
    shownStereo = stereo;
  }
  shownState = st;

  if (volume != lastVolDrawn) {
    drawVolume(volume);
    lastVolDrawn = volume;
  }

  if (T.tgt != TG_SEEK) {
    bool show = st != ST_STOP && durSec > 0;
    float frac = show ? posSec / durSec : 0;
    int px = show ? (int)(frac * (SEEK_W - THUMB_W)) : -1;
    if (px != lastSeekPx || needSeek) {
      drawSeek(frac, show);
      lastSeekPx = px;
      needSeek = false;
    }
  }

  if (playlistVer != shownPlVer) {
    shownPlVer = playlistVer;
    selIdx = -1;
    scrollTop = 0;
    needPlaylist = true;
  }
  static uint32_t shownRowsVer = 0;
  if (remoteMode && remoteRowsVer != shownRowsVer) {
    shownRowsVer = remoteRowsVer;
    needPlaylist = true;
    // neuer Titel -> ans Ende scrollen, damit er sichtbar ist (nicht waehrend man scrollt)
    static size_t shownHist = 0;
    if (remoteHist.size() != shownHist) {
      shownHist = remoteHist.size();
      if (!T.down) scrollTop = listSize() - ROWS;
    }
  }
  // Now-Playing-Ansicht bei neuen Infos/Cover bzw. lokal bei Titel-/Laengen-Aenderung neu zeichnen
  if (plView == 1) {
    static uint32_t shownCov = 0, shownInf = 0, shownTV = 0;
    static int shownD = -1, shownK = -1;
    uint32_t tv = titleVer;
    int d = (int)durSec / 3, k = kbps;
    bool chg = remoteMode ? (coverVer != shownCov || infoVer != shownInf) : (tv != shownTV || d != shownD || k != shownK);
    if (chg && !coverExpect) {
      shownCov = coverVer;
      shownInf = infoVer;
      shownTV = tv;
      shownD = d;
      shownK = k;
      needPlaylist = true;
    }
  }
  static int shownBal = 999;
  if (remoteBal != shownBal) {
    shownBal = remoteBal;
    drawBalance(remoteBal);
  }
  if (!remoteMode && curIdx != shownCur) {
    shownCur = curIdx;
    if (curIdx >= 0) {
      selIdx = curIdx;
      if (curIdx < scrollTop || curIdx >= scrollTop + ROWS) scrollTop = curIdx - ROWS / 2;
    }
    needPlaylist = true;
  }
  if (needPlaylist) {
    drawPlaylist();
    needPlaylist = false;
  }

  if (prefsDirtyAt && now - prefsDirtyAt > 2000 && !T.down && !remoteMode) {
    prefs.putInt("vol", volume);
    prefs.putBool("shuf", shuffleOn);
    prefs.putBool("rep", repeatOn);
    prefsDirtyAt = 0;
  }
}
