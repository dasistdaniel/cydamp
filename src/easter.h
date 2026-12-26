// Easter Eggs: CYDamp-Logo (rechts in der Knopfleiste) lange druecken. Abwechselnd:
//  1. Lama: ein Pixel-Lama trabt ueber den Bildschirm - Hommage an Winamps "It really whips the llama's ass!"
//     (Text und Jingle selbst gemacht, nicht das Original-Sample).
//  2. C64: Startbildschirm des Commodore 64, "BYTES FREE" ist der echte freie Speicher des CYD; danach tippt
//     er LOAD"CYDAMP",8,1 und RUN und kehrt zum Player zurueck.
// Tippen beendet sofort. Wird in main.cpp vor handleTouch eingebunden (nutzt dessen Globals).
#pragma once

bool eggActive = false;
static uint8_t eggKind = 0, eggNext = 0;
static uint32_t eggStartAt = 0, eggFrameNo = 0;
static bool eggDown = true;  // Finger vom langen Druck liegt noch auf: erst Loslassen abwarten

// ---------- Lama ----------
// 16x16, nach rechts schauend: W Wolle, B Bauch/Schatten, D dunkel (Auge, Hufe), P Nase
static const char *const LLAMA_BODY[13] = {
    "..........WW....", "..........WW.W..", "..........WWWW..", ".........WWDWWP.", ".........WWWWWW.",
    ".........WWWW...", ".........WWW....", ".........WWW....", "W........WWW....", "WWWWWWWWWWWW....",
    ".WWWWWWWWWWW....", ".BWWWWWWWWWB....", "..BBBBBBBBB.....",
};
static const char *const LLAMA_LEGS[2][3] = {
    {"..W.W....W.W....", "..W.W....W.W....", "..D.D....D.D...."},
    {"...WW.....WW....", "..W..W...W..W...", ".D....D.D....D.."},
};
#define LL_S 5  // Pixelgroesse
#define LL_Y 128
#define LL_GROUND (LL_Y + 16 * LL_S + 2)

static uint16_t llamaColor(char c) {
  switch (c) {
    case 'W': return RGB(236, 222, 190);
    case 'B': return RGB(190, 170, 132);
    case 'D': return RGB(40, 30, 30);
    case 'P': return RGB(230, 130, 140);
    default: return TFT_BLACK;
  }
}

static void llamaDraw(int x, int y, int frame) {
  for (int r = 0; r < 16; r++) {
    const char *row = r < 13 ? LLAMA_BODY[r] : LLAMA_LEGS[frame][r - 13];
    // ganze Zeile zeichnen (auch die leeren Zellen schwarz): ueberschreibt das vorige Bild ohne Flackern
    int c = 0;
    while (c < 16) {
      char ch = row[c];
      int n = 1;
      while (c + n < 16 && row[c + n] == ch) n++;
      int px = x + c * LL_S, w = n * LL_S;
      if (px < 320 && px + w > 0) tft.fillRect(px, y + r * LL_S, w, LL_S, llamaColor(ch));
      c += n;
    }
  }
}

static void eggLlamaText(int f) {
  // Farbverlauf durch die Zeilen; Font 2 doppelt gross
  uint16_t col = hsv565(f * 6.0f, 0.8f, 1.0f);
  tft.setTextFont(2);
  tft.setTextSize(2);
  tft.setTextDatum(TC_DATUM);
  tft.setTextColor(col, TFT_BLACK);
  tft.drawString("IT REALLY WHIPS", 160, 22);
  tft.drawString("THE LLAMA'S ASS!", 160, 62);
  tft.setTextSize(1);
  tft.setTextDatum(TL_DATUM);
}

static void eggLlamaStart() {
  tft.fillScreen(TFT_BLACK);
  tft.drawFastHLine(0, LL_GROUND, 320, C_LCD_DIM);
  tft.setTextFont(1);
  tft.setTextColor(C_LCD_DIM, TFT_BLACK);
  tft.drawString("CYDamp - in memoriam Winamp 2.x", 70, 228);
  eggLlamaText(0);
  send(C_JINGLE);
}

// true, solange die Szene laeuft
static bool eggLlamaFrame() {
  int f = eggFrameNo;
  if (f % 2 == 0) eggLlamaText(f / 2);
  int x = -16 * LL_S + f * LL_S;  // je Bild eine Lama-Pixelbreite weiter
  if (x > 320 + 10 * LL_S) return false;
  int frame = (f / 3) & 1, bob = frame ? 0 : LL_S / 2 + 1;
  // Huepfen: alte Kopf-/Fusszeile loeschen, die sich durch das Wippen verschiebt
  tft.fillRect(x - LL_S, LL_Y - 3, 16 * LL_S + LL_S, 3, TFT_BLACK);
  tft.fillRect(x - LL_S, LL_Y, LL_S, 16 * LL_S, TFT_BLACK);  // Spur links hinter dem Lama
  llamaDraw(x, LL_Y - bob, frame);
  tft.fillRect(x, LL_Y + 16 * LL_S - bob, 16 * LL_S, bob, TFT_BLACK);
  return true;
}

// ---------- C64 ----------
#define C64_BG RGB(64, 49, 141)    // Blau (Pepto-Palette)
#define C64_FG RGB(120, 105, 196)  // Hellblau
#define C64_X 20                   // 40 Spalten x 7 px = 280, Rahmen 20 px
#define C64_Y 20                   // 25 Zeilen x 8 px = 200
static int c64Row = 0, c64Col = 0;

static void c64Put(int col, int row, const char *s) {
  tft.setTextFont(1);
  tft.setTextSize(1);
  tft.setTextColor(C64_FG, C64_BG);
  for (int i = 0; s[i] && col + i < 40; i++) {
    int x = C64_X + (col + i) * 7, y = C64_Y + row * 8;
    tft.fillRect(x, y, 7, 8, C64_BG);  // Zeichen sind 6 px breit, die Zelle (und der Cursor) 7
    tft.drawChar(x, y, s[i], C64_FG, C64_BG, 1);
  }
}

static void c64Cursor(bool on) {
  tft.fillRect(C64_X + c64Col * 7, C64_Y + c64Row * 8, 7, 8, on ? C64_FG : C64_BG);
}

static void c64Line(const char *s) {  // Ausgabe des "Rechners": ganze Zeile, dann naechste Zeile
  c64Cursor(false);
  c64Put(0, c64Row, s);
  c64Row++;
  c64Col = 0;
}

static void eggC64Start() {
  tft.fillScreen(C64_FG);  // Rahmen
  tft.fillRect(C64_X, C64_Y, 280, 200, C64_BG);
  char b[41];
  c64Row = 1;
  c64Line("    **** COMMODORE 64 BASIC V2 ****");
  c64Row++;
  snprintf(b, sizeof(b), " 64K RAM SYSTEM  %u BASIC BYTES FREE", (unsigned)ESP.getFreeHeap());
  c64Line(b);
  c64Row++;
  c64Line("READY.");
}

// Drehbuch: (Zeitpunkt ms, Aktion). Getippte Zeilen erscheinen Zeichen fuer Zeichen.
static bool eggC64Frame() {
  static const char *TYPE1 = "LOAD\"CYDAMP\",8,1";
  static const char *TYPE2 = "RUN";
  uint32_t t = millis() - eggStartAt;
  static int stage = 0;
  static uint32_t stageAt = 0;
  if (eggFrameNo == 0) stage = 0, stageAt = t;
  bool blink = (t / 500) % 2 == 0;
  auto typeLine = [&](const char *s, uint32_t since) {  // ein Zeichen je 110 ms; true wenn fertig
    int n = min((int)strlen(s), (int)((t - since) / 110));
    while (c64Col < n) {  // auch mehrere auf einmal, falls die Schleife kurz stand (z.B. Screenshot)
      char one[2] = {s[c64Col], 0};
      c64Put(c64Col, c64Row, one);  // ueberschreibt den Cursor an dieser Stelle
      c64Col++;
    }
    c64Cursor(blink);
    return n >= (int)strlen(s);
  };
  switch (stage) {
    case 0:  // Cursor blinkt
      c64Cursor(blink);
      if (t - stageAt > 2200) stage = 1, stageAt = t;
      break;
    case 1:
      if (typeLine(TYPE1, stageAt) && t - stageAt > strlen(TYPE1) * 110 + 400) {
        c64Cursor(false);
        c64Row++, c64Col = 0;
        c64Row++;
        c64Line("SEARCHING FOR CYDAMP");
        stage = 2, stageAt = t;
      }
      break;
    case 2:
      c64Cursor(blink);
      if (t - stageAt > 1500) {
        c64Line("LOADING");
        stage = 3, stageAt = t;
      }
      break;
    case 3:
      c64Cursor(blink);
      if (t - stageAt > 2000) {
        c64Line("READY.");
        stage = 4, stageAt = t;
      }
      break;
    case 4:
      if (t - stageAt > 600 && typeLine(TYPE2, stageAt + 600) && t - stageAt > 600 + 3 * 110 + 500) {
        c64Cursor(false);
        stage = 5, stageAt = t;
      } else if (t - stageAt <= 600) c64Cursor(blink);
      break;
    case 5:
      return t - stageAt < 300;
  }
  return true;
}

// ---------- Steuerung ----------
void eggStart() {
  eggKind = eggNext;
  eggNext = (eggNext + 1) % 2;
  eggActive = true;
  eggDown = true;
  eggStartAt = millis();
  eggFrameNo = 0;
  if (eggKind == 0) eggLlamaStart();
  else eggC64Start();
}

void eggStop() {
  if (!eggActive) return;
  eggActive = false;
  tft.setTextSize(1);
  tft.setTextDatum(TL_DATUM);
  fullRedraw();
}

void eggFrame() {
  lastActive = millis();  // waehrenddessen kein Standby
  bool on = eggKind == 0 ? eggLlamaFrame() : eggC64Frame();
  eggFrameNo++;
  if (!on) eggStop();
}

void eggTouch(bool pressed) {
  if (!pressed) eggDown = false;
  else if (!eggDown) {  // neuer Tipp beendet
    eggDown = true;
    eggStop();
  }
}
