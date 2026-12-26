// ---------------- Spiel-Vollbild (Steam): Bild der Bridge als JPEG ----------------
// "D <n>" + n Bytes JPEG (320 x 240, baseline): ein Steam-Spiel laeuft; "D 0": keins (mehr).
// Ohne Beruehrung (GM_IDLE_MS) zeigt der CYD das Bild bildschirmfuellend, Tippen wechselt zum Player. Spielt
// Musik, liegt unten eine abgedunkelte Leiste mit Titel und Zeit darueber. Das JPEG bleibt im RAM (ohne PSRAM
// kein Platz fuer 150 KB Pixel) und wird bei jedem Anzeigen neu dekodiert (~0,1 s).
#include <TJpg_Decoder.h>

#define GM_IDLE_MS 15000  // so lange nach der letzten Beruehrung zurueck zum Spielbild
#define GM_MAX_JPG 48000  // groessere Bilder lehnt der CYD ab (die Bridge zielt auf 30 KB)
#define GM_BAR_H 20
#define GM_BAR_Y (240 - GM_BAR_H)
#define GM_TIME_W 96  // rechter Teil der Leiste mit der Zeit (wird jede Sekunde neu gezeichnet)
#define GM_LINE RGB(0, 120, 0)

uint8_t *gmJpg = nullptr;
size_t gmLen = 0, gmCap = 0;
size_t gmExpect = 0, gmGot = 0;  // laufender Binaer-Empfang
uint32_t gmStartAt = 0;
bool gmValid = false, gmShow = false;
uint32_t gmVer = 0, gmTouchAt = 0;
static uint16_t *gmStrip = nullptr;  // abgedunkelter Bildstreifen unter der Leiste (big endian wie pushImage)
static bool gmBarOn = false;
static uint32_t gmShownVer = 0;
static int gmShownSec = -1;
static String gmShownTrack;

static bool gmMusic() { return remoteMode && pstate == ST_PLAY && remoteLastTrack.length(); }

// Dekoder-Ausgabe: Bloecke (MCU) RGB565 in CPU-Reihenfolge -> big endian; Streifen der Leiste abdunkeln (25 %)
static bool gmOut(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t *bm) {
  if (y >= 240 || x >= 320) return true;
  for (int r = 0; r < h; r++) {
    uint16_t *p = bm + r * w;
    int yy = y + r;
    bool dark = gmBarOn && yy >= GM_BAR_Y && yy < 240;
    for (int c = 0; c < w; c++) {
      uint16_t v = p[c];
      if (dark) v = (v >> 2) & 0x39E7;  // jeder Kanal / 4
      p[c] = __builtin_bswap16(v);
    }
    if (dark && gmStrip) memcpy(gmStrip + (yy - GM_BAR_Y) * 320 + x, p, min((int)w, 320 - x) * 2);
  }
  tft.pushImage(x, y, w, h, bm);
  return true;
}

// Hintergrund der Leiste wiederherstellen (ohne Streifen-Puffer: schwarz)
static void gmRestore(int x, int w) {
  if (!gmStrip) {
    tft.fillRect(x, GM_BAR_Y, w, GM_BAR_H, TFT_BLACK);
  } else {
    for (int r = 0; r < GM_BAR_H; r++) tft.pushImage(x, GM_BAR_Y + r, w, 1, gmStrip + r * 320 + x);
  }
  tft.drawFastHLine(x, GM_BAR_Y, w, GM_LINE);
}

static bool gmAscii(const String &s) {
  for (size_t i = 0; i < s.length(); i++)
    if ((uint8_t)s[i] < 32 || (uint8_t)s[i] > 126) return false;
  return true;
}

static void gmDrawBar(bool full) {
  int pos = (int)posSec, dur = (int)durSec;
  char b[24];
  if (dur > 0) snprintf(b, sizeof(b), "%d:%02d / %d:%02d", pos / 60, pos % 60, dur / 60, dur % 60);
  else snprintf(b, sizeof(b), "%d:%02d", pos / 60, pos % 60);
  tft.setTextPadding(0);
  if (full) {
    gmRestore(0, 320);
    // Font 2 hat nur ASCII - Titel mit Umlauten (CP437) im GLCD-Font
    String t = remoteLastTrack;
    bool f2 = gmAscii(t);
    tft.setTextFont(f2 ? 2 : 1);
    tft.setTextSize(1);
    int maxw = 320 - 6 - GM_TIME_W - 6;
    if (tft.textWidth(t) > maxw) {
      while (t.length() && tft.textWidth(t + "..") > maxw) t.remove(t.length() - 1);
      t += "..";
    }
    tft.setTextDatum(TL_DATUM);
    tft.setTextColor(C_LCD);  // ohne Hintergrund: Bild scheint durch
    tft.drawString(t, 6, GM_BAR_Y + (f2 ? 3 : 7));
  } else {
    gmRestore(320 - GM_TIME_W, GM_TIME_W);
  }
  tft.setTextFont(2);
  tft.setTextSize(1);
  tft.setTextDatum(TR_DATUM);
  tft.setTextColor(C_INFO_LAB);
  tft.drawString(b, 314, GM_BAR_Y + 3);
  tft.setTextDatum(TL_DATUM);
  gmShownSec = pos;
}

void gmDraw() {
  gmBarOn = gmMusic();
  if (gmBarOn && !gmStrip) gmStrip = (uint16_t *)malloc(320 * GM_BAR_H * 2);
  if (!gmBarOn) {
    free(gmStrip);
    gmStrip = nullptr;
  }
  gmShownVer = gmVer;
  gmShownTrack = remoteLastTrack;
  TJpgDec.setJpgScale(1);
  TJpgDec.setSwapBytes(false);
  TJpgDec.setCallback(gmOut);
  if (TJpgDec.drawJpg(0, 0, gmJpg, gmLen) != JDR_OK) tft.fillScreen(TFT_BLACK);
  if (gmBarOn) gmDrawBar(true);
}

void gmEnter() {
  gmShow = true;
  gmDraw();
}

void fullRedraw();
void gmExit() {
  gmShow = false;
  free(gmStrip);
  gmStrip = nullptr;
  fullRedraw();
}

// Spiel beendet oder Bridge weg: Bild verwerfen
void gmDrop() {
  gmValid = false;
  gmExpect = 0;
  free(gmJpg);
  gmJpg = nullptr;
  gmLen = gmCap = 0;
  if (gmShow) gmExit();
}

// Vollbild-Visualisierung braucht den Speicher (ohne PSRAM passt nicht beides): Bild verwerfen und merken, dass
// es danach neu angefordert werden muss. true, wenn etwas frei wurde.
static bool gmWanted = false;
bool gmRelease() {
  if (!gmJpg && !gmStrip) return false;
  gmWanted = gmValid || gmExpect;
  gmShow = false;
  free(gmStrip);
  gmStrip = nullptr;
  gmValid = false;  // laufender Empfang wird weiter abgenommen, aber verworfen (gmLen = 0)
  free(gmJpg);
  gmJpg = nullptr;
  gmLen = gmCap = 0;
  return true;
}

void gmRefetch() {
  if (gmWanted && remoteMode) hostSend("game");
  gmWanted = false;
}

// "D <n>": Empfang vorbereiten (feedSerial schreibt die folgenden n Bytes nach gmJpg)
void gmReceive(int n) {
  if (n <= 0) {
    gmDrop();
    return;
  }
  if (n > GM_MAX_JPG) {
    host.printf("#Spielbild zu gross (%d)\n", n);
  } else if ((size_t)n > gmCap) {
    free(gmJpg);
    gmJpg = (uint8_t *)malloc(n);
    gmCap = gmJpg ? n : 0;
    if (!gmJpg) {
      host.printf("#Spielbild: zu wenig Speicher (frei %u, Block %u)\n", ESP.getFreeHeap(), ESP.getMaxAllocHeap());
      gmWanted = fsActive;  // z.B. waehrend der Vollbild-Visualisierung: danach neu anfordern
    }
  }
  bool ok = n <= GM_MAX_JPG && gmJpg;
  gmValid = false;  // waehrend des Empfangs nicht dekodieren
  gmExpect = n;     // ohne Puffer trotzdem abnehmen (verwerfen), sonst landen die Bytes im Zeilenpuffer
  gmGot = 0;
  gmLen = ok ? n : 0;
  gmStartAt = millis();
}

// Empfangene Bytes; gibt zurueck, wie viele davon zum Bild gehoerten
size_t gmFeed(const uint8_t *p, size_t n) {
  size_t k = min(n, gmExpect - gmGot);
  if (gmLen) memcpy(gmJpg + gmGot, p, k);
  gmGot += k;
  if (gmGot >= gmExpect) {
    gmExpect = 0;
    gmValid = gmLen > 0;
    gmVer++;
  }
  return k;
}

// je Bild der Hauptschleife, solange das Spielbild zu sehen ist
void gmUpdate() {
  bool bar = gmMusic();
  if (!gmValid) return;  // neues Bild kommt gerade
  if (gmVer != gmShownVer || bar != gmBarOn || (bar && remoteLastTrack != gmShownTrack)) gmDraw();
  else if (bar && (int)posSec != gmShownSec) gmDrawBar(false);
}
