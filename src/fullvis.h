// Vollbild-Visualisierung im Stil von MilkDrop/AVS: Rueckkopplungs-Effekte auf einem 160x120-Puffer
// (8 Bit Helligkeit), der jedes Bild verzerrt (Zoom/Drehung/Verschiebung), abgedunkelt und mit der
// aktuellen Musik neu bemalt wird. Eine Farbpalette macht daraus Farbe; angezeigt in doppelter Groesse.
// Wird in main.cpp eingebunden (nutzt dessen Globals).
#pragma once

#define FS_W 160
#define FS_H 120
#define FS_PTS 160  // Wellenform-Punkte
#define FS_BARS 32
#define FS_MAX 62  // Wertebereich der F-Zeile

bool fsActive = false;
static uint8_t *fsCur = nullptr, *fsPrev = nullptr;
// Verzerrung der Rueckkopplung (Zoom/Drehung/Verschiebung) als lineare Abbildung in 16.16-Festkomma: Quelle
// von Pixel (x, y) = (x0 + x*ax + y*bx, y0 + x*ay + y*by). Live gerechnet statt als Tabelle (sparte 38,4 KB).
static struct {
  int32_t x0, y0, ax, ay, bx, by;
  bool ident, jitter;
} fsWarp;
static uint16_t fsPal[256];        // RGB565, Bytes getauscht (pushPixels schickt Speicher-Reihenfolge)
static uint8_t fsFade[256];
uint32_t fsUsPush = 0, fsUsFrame = 0, fsUsN = 0;  // fuer "X": Zeit fuers Senden ans Display und das ganze Bild
static int fsPreset = 0;
static uint32_t fsPresetAt = 0, fsFrameNo = 0, fsHostAt = 0, fsPingAt = 0;
static int8_t fsWave[FS_PTS];    // -31..31
static uint8_t fsBars[FS_BARS];  // 0..62
static float fsPeaks[FS_BARS], fsBassAvg = 0, fsHue = 0;
static int fsBeat = 0;
static uint8_t hostFsWave[FS_PTS], hostFsBars[FS_BARS];
static int fsBandEdge[FS_BARS + 1];
// Texteinblendung
static char fsText[2][28];
static uint32_t fsTextUntil = 0, fsShownTitleVer = 0;
// Touch im Vollbild
static bool fsDown = false, fsHoldDone = false;
static uint32_t fsDownAt = 0;

enum { FX_TUNNEL, FX_SPIRAL, FX_FIRE, FX_STARGATE, FX_CLASSIC, FX_PLASMA, FX_STARS, FX_COVER, FX_ALBUM, FX_COUNT };
static const char *const FX_NAMES[FX_COUNT] = {"Tunnel", "Spirale", "Feuer", "Sternentor", "Spektrum",
                                               "Plasma", "Sternenfeld", "Cover", "Albumcover"};
// Plasma
static uint8_t fsSin[256];
static float fsPh[4];
// Sternenfeld
#define FS_STARS 220
static float fsStX[FS_STARS], fsStY[FS_STARS], fsStZ[FS_STARS];
// Cover-Effekt: echtes RGB565-Bild, 160x120x2 Byte = genau fsCur + fsPrev (beide braucht er sonst nicht):
// obere Haelfte in fsCur, untere in fsPrev
static inline uint16_t *fsRgbRow(int y) {
  return (uint16_t *)(y < FS_H / 2 ? fsCur : fsPrev) + (y % (FS_H / 2)) * FS_W;
}

void fullRedraw();
extern bool standby;
void leaveStandby();

// ---------- Hilfen ----------
static inline uint16_t fsSwap(uint16_t c) { return (c << 8) | (c >> 8); }

static uint16_t hsv565(float h, float s, float v) {
  h = fmodf(h, 360.0f);
  if (h < 0) h += 360;
  float c = v * s, x = c * (1 - fabsf(fmodf(h / 60.0f, 2) - 1)), m = v - c;
  float r, g, b;
  if (h < 60) r = c, g = x, b = 0;
  else if (h < 120) r = x, g = c, b = 0;
  else if (h < 180) r = 0, g = c, b = x;
  else if (h < 240) r = 0, g = x, b = c;
  else if (h < 300) r = x, g = 0, b = c;
  else r = c, g = 0, b = x;
  return RGB((int)((r + m) * 255), (int)((g + m) * 255), (int)((b + m) * 255));
}

static inline void fsPlot(int x, int y, uint8_t v) {
  if ((unsigned)x < FS_W && (unsigned)y < FS_H) fsCur[y * FS_W + x] = v;
}

static void fsLine(int x0, int y0, int x1, int y1, uint8_t v) {
  int dx = abs(x1 - x0), sx = x0 < x1 ? 1 : -1, dy = -abs(y1 - y0), sy = y0 < y1 ? 1 : -1, err = dx + dy;
  for (;;) {
    fsPlot(x0, y0, v);
    if (x0 == x1 && y0 == y1) break;
    int e2 = 2 * err;
    if (e2 >= dy) err += dy, x0 += sx;
    if (e2 <= dx) err += dx, y0 += sy;
  }
}

// GLCD-Schrift (5x7) aus TFT_eSPI direkt in den Puffer, mit dunklem Rand zum Lesen
static void fsChar(int x, int y, uint8_t c, uint8_t v) {
  for (int col = 0; col < 5; col++) {
    uint8_t bits = pgm_read_byte(&font[c * 5 + col]);
    for (int row = 0; row < 8; row++)
      if (bits & (1 << row)) fsPlot(x + col, y + row, v);
  }
}

static void fsString(const char *s, int y) {
  int n = strlen(s), x = (FS_W - n * 6) / 2;
  for (int i = 0; i < n; i++)
    for (int oy = -1; oy <= 1; oy++)
      for (int ox = -1; ox <= 1; ox++) fsChar(x + i * 6 + ox, y + oy, (uint8_t)s[i], 0);
  for (int i = 0; i < n; i++) fsChar(x + i * 6, y, (uint8_t)s[i], 255);
}

// Text auf zwei Zeilen umbrechen und fuer ms einblenden
static void fsShowText(const char *t, uint32_t ms) {
  const int maxc = 26;
  fsText[0][0] = fsText[1][0] = 0;
  int n = strlen(t);
  if (n <= maxc) {
    strlcpy(fsText[0], t, sizeof(fsText[0]));
  } else {
    int cut = maxc;
    while (cut > 8 && t[cut] != ' ') cut--;
    if (t[cut] != ' ') cut = maxc;
    memcpy(fsText[0], t, cut);
    fsText[0][cut] = 0;
    const char *r = t + cut + (t[cut] == ' ');
    strlcpy(fsText[1], r, sizeof(fsText[1]));
    if (strlen(r) > (size_t)maxc) strcpy(fsText[1] + maxc - 3, "...");
  }
  fsTextUntil = millis() + ms;
}

// ---------- Effekte ----------
static void fsBuildMap(float zoom, float rot, float dy, bool jitter) {
  const float cx = (FS_W - 1) / 2.0f, cy = (FS_H - 1) / 2.0f, F = 65536.0f;
  float cs = cosf(rot) * zoom, sn = sinf(rot) * zoom;
  // sx = cx + (x-cx)*cs - (y-cy)*sn,  sy = cy + (x-cx)*sn + (y-cy)*cs + dy; +0.5 zum Runden
  fsWarp.ax = lroundf(cs * F), fsWarp.bx = lroundf(-sn * F);
  fsWarp.ay = lroundf(sn * F), fsWarp.by = lroundf(cs * F);
  fsWarp.x0 = lroundf((cx - cx * cs + cy * sn + 0.5f) * F);
  fsWarp.y0 = lroundf((cy - cx * sn - cy * cs + dy + 0.5f) * F);
  fsWarp.jitter = jitter;  // Flackern fuer Feuer
  fsWarp.ident = zoom == 1.0f && rot == 0.0f && dy == 0.0f && !jitter;
}

// Rueckkopplung: voriges Bild verzerrt und abgedunkelt nach fsCur
static void fsFeedback() {
  if (fsWarp.ident) {
    for (int i = 0; i < FS_W * FS_H; i++) fsCur[i] = fsFade[fsPrev[i]];
    return;
  }
  uint8_t *out = fsCur;
  for (int y = 0; y < FS_H; y++) {
    int32_t sx = fsWarp.x0 + y * fsWarp.bx, sy = fsWarp.y0 + y * fsWarp.by;
    int j = (y * 13) % 3;  // (x*7 + y*13) % 3, laeuft mit x um 1 weiter
    for (int x = 0; x < FS_W; x++, sx += fsWarp.ax, sy += fsWarp.ay) {
      int ix = sx >> 16, iy = sy >> 16;
      if (fsWarp.jitter) {
        ix += j - 1;
        if (++j == 3) j = 0;
      }
      ix = ix < 0 ? 0 : ix >= FS_W ? FS_W - 1 : ix;
      iy = iy < 0 ? 0 : iy >= FS_H ? FS_H - 1 : iy;
      *out++ = fsFade[fsPrev[iy * FS_W + ix]];
    }
  }
}

static void fsBuildFade(float mul, int sub) {
  for (int v = 0; v < 256; v++) fsFade[v] = (uint8_t)max(0, (int)(v * mul) - sub);
}

static bool fsHaveCover() { return remoteMode && coverValid && coverBuf; }

// Cover mit Spiegelung an den Raendern abtasten (u, v in Cover-Pixeln), Ergebnis natives RGB565
static inline uint16_t fsCoverAt(int u, int v) {
  u %= 2 * COVER_W;
  if (u < 0) u += 2 * COVER_W;
  if (u >= COVER_W) u = 2 * COVER_W - 1 - u;
  v %= 2 * COVER_H;
  if (v < 0) v += 2 * COVER_H;
  if (v >= COVER_H) v = 2 * COVER_H - 1 - v;
  return fsSwap(coverBuf[v * COVER_W + u]);
}

static void fsStarReset(int i, bool far) {
  fsStX[i] = random(-2000, 2001) / 1000.0f;
  fsStY[i] = random(-1500, 1501) / 1000.0f;
  fsStZ[i] = far ? 1.0f : random(50, 1000) / 1000.0f;
}

static void fsSelectPreset(int p) {
  fsPreset = (p + FX_COUNT) % FX_COUNT;
  while ((fsPreset == FX_COVER || fsPreset == FX_ALBUM) && !fsHaveCover())
    fsPreset = (fsPreset + 1) % FX_COUNT;  // ohne Cover ueberspringen
  fsPresetAt = millis();
  memset(fsPrev, 0, FS_W * FS_H);
  switch (fsPreset) {
    case FX_PLASMA:
      // fsPrev dient hier als Tabelle (Plasma braucht keine Rueckkopplung): Abstand jedes Pixels zur Mitte.
      // Genutzt wird nur (Abstand + Phase) & 255, also reichen die unteren 8 Bit.
      for (int y = 0; y < FS_H; y++)
        for (int x = 0; x < FS_W; x++) fsPrev[y * FS_W + x] = (uint8_t)(int)(sqrtf((x - 80) * (x - 80) + (y - 60) * (y - 60)) * 5);
      break;
    case FX_STARS:
      fsBuildMap(1.0f, 0, 0, false), fsBuildFade(0.6f, 10);
      for (int i = 0; i < FS_STARS; i++) fsStarReset(i, false);
      break;
    case FX_COVER:
      for (int y = 0; y < FS_H; y++)
        for (int x = 0; x < FS_W; x++) fsRgbRow(y)[x] = fsCoverAt((x - 20) * COVER_W / 120, y * COVER_H / 120);
      break;
  }
  switch (fsPreset) {
    case FX_TUNNEL: fsBuildMap(0.93f, 0.0f, 0, false), fsBuildFade(0.90f, 4); break;
    case FX_SPIRAL: fsBuildMap(0.96f, 0.07f, 0, false), fsBuildFade(0.90f, 4); break;
    case FX_FIRE: fsBuildMap(1.0f, 0.0f, 1.0f, true), fsBuildFade(0.96f, 3); break;
    case FX_STARGATE: fsBuildMap(1.05f, -0.03f, 0, false), fsBuildFade(0.95f, 3); break;
    case FX_CLASSIC: fsBuildMap(1.0f, 0, 0, false), fsBuildFade(0.0f, 0); break;
  }
  fsShowText(FX_NAMES[fsPreset], 1500);
}

static void fsBuildPalette() {
  if (fsPreset == FX_FIRE) {
    for (int v = 0; v < 256; v++) {
      int r = min(255, v * 3), g = constrain((v - 85) * 3, 0, 255), b = constrain((v - 170) * 3, 0, 255);
      fsPal[v] = fsSwap(RGB(r, g, b));
    }
  } else if (fsPreset == FX_PLASMA) {
    // zyklischer Regenbogen (Plasma-Werte laufen ueber), heller bei Lautstaerke und Beat
    float lvl = 0;
    for (int b = 0; b < FS_BARS; b++) lvl += fsBars[b];
    float bright = constrain(0.45f + lvl / (FS_BARS * FS_MAX) * 0.6f + fsBeat * 0.03f, 0.0f, 1.0f);
    for (int v = 0; v < 256; v++) fsPal[v] = fsSwap(hsv565(fsHue + v * 720.0f / 256, 0.85f, bright));
  } else if (fsPreset == FX_STARS) {
    // Sterne: dunkelblau -> weiss
    for (int v = 0; v < 256; v++) {
      float t = v / 255.0f;
      fsPal[v] = fsSwap(hsv565(215 + fsBeat * 4, max(0.0f, 0.8f - t * 0.8f), t));
    }
  } else if (fsPreset == FX_CLASSIC) {
    // Wert = Hoehe: Farben wie die kleine Anzeige (bei Skins aus viscolor.txt), 255 = Spitzen
    fsPal[0] = fsSwap(C_VIS_BG);
    for (int v = 1; v < 255; v++) fsPal[v] = fsSwap(visCol[(254 - v) * VIS_H / 254]);
    fsPal[255] = fsSwap(C_VIS_PEAK);
  } else {
    // Farbverlauf ueber zwei Farbtoene, wandert langsam weiter; hell wird es weiss
    float base = fsHue + (fsPreset == FX_STARGATE ? 200 : 0);
    for (int v = 0; v < 256; v++) {
      float t = v / 255.0f;
      fsPal[v] = fsSwap(hsv565(base + t * 120, 1.0f - max(0.0f, t - 0.75f) * 3.0f, min(1.0f, t * 1.4f)));
    }
  }
}

// ---------- Audiodaten ----------
static void fsGetAudio() {
  bool host = remoteMode && millis() - fsHostAt < 500;
  bool hostSmall = remoteMode && millis() - hostBarsAt < 500;
  if (host) {
    for (int i = 0; i < FS_PTS; i++) fsWave[i] = (int)hostFsWave[i] - FS_MAX / 2;
    memcpy(fsBars, hostFsBars, FS_BARS);
  } else if (hostSmall) {
    // Bridge noch ohne F-Zeile (z.B. alte Version): kleine Daten hochrechnen
    for (int i = 0; i < FS_PTS; i++) {
      int w = hostWaveOk ? hostWave[i * WAVE_PTS / FS_PTS] : (VIS_H - 1) / 2;
      fsWave[i] = (w - (VIS_H - 1) / 2) * FS_MAX / (VIS_H - 1);
    }
    for (int b = 0; b < FS_BARS; b++) fsBars[b] = hostBars[b * VIS_BARS / FS_BARS] * FS_MAX / VIS_H;
  } else if (!remoteMode && pstate == ST_PLAY) {
    // lokal: Wellenform und FFT aus dem Audiopuffer
    const int step = 2, span = FS_PTS * step;
    uint32_t base = visPos - VIS_N;
    int start = VIS_N - span;
    for (int i = VIS_N - span - 1; i > 0; i--)
      if (visBuf[(base + i - 1) & (VIS_N - 1)] < 0 && visBuf[(base + i) & (VIS_N - 1)] >= 0) {
        start = i;
        break;
      }
    for (int p = 0; p < FS_PTS; p++) {
      int32_t s = visBuf[(base + start + p * step) & (VIS_N - 1)] + visBuf[(base + start + p * step + 1) & (VIS_N - 1)];
      fsWave[p] = (int8_t)constrain(s / 2 * 50 / 32768, -31, 31);
    }
    for (int i = 0; i < FFT_N; i++) {
      fre[i] = visBuf[(base + VIS_N - FFT_N + i) & (VIS_N - 1)] * hann[i];
      fim[i] = 0;
    }
    fft(fre, fim, FFT_N);
    for (int b = 0; b < FS_BARS; b++) {
      float mx = 0;
      for (int k = fsBandEdge[b]; k < fsBandEdge[b + 1] && k < FFT_N / 2; k++) mx = max(mx, fre[k] * fre[k] + fim[k] * fim[k]);
      float db = 20 * log10f(sqrtf(mx) / (FFT_N / 4.0f * 32768.0f) + 1e-7f) + b * 0.35f;
      fsBars[b] = constrain((int)((db + 50) / 50 * FS_MAX), 0, FS_MAX);
    }
  } else {
    memset(fsWave, 0, sizeof(fsWave));
    memset(fsBars, 0, sizeof(fsBars));
  }
  // Beat: Bass deutlich ueber seinem gleitenden Mittel
  float bass = (fsBars[0] + fsBars[1] + fsBars[2] + fsBars[3]) / 4.0f;
  if (bass > fsBassAvg * 1.25f + 3 && bass > 20 && fsBeat == 0) fsBeat = 8;
  else if (fsBeat > 0) fsBeat--;
  fsBassAvg = fsBassAvg * 0.95f + bass * 0.05f;
}

// ---------- Zeichnen ----------
static void fsDrawAudio() {
  const int cx = FS_W / 2, cy = FS_H / 2;
  switch (fsPreset) {
    case FX_TUNNEL: {
      // Kreis-Oszilloskop, waechst beim Beat
      float r0 = 22 + fsBeat * 1.5f;
      int px = 0, py = 0;
      for (int i = 0; i <= FS_PTS; i++) {
        float a = i * 2 * PI / FS_PTS;
        float r = r0 + fsWave[i % FS_PTS] * 0.5f;
        int x = cx + (int)(cosf(a) * r), y = cy + (int)(sinf(a) * r);
        if (i) fsLine(px, py, x, y, 255);
        px = x, py = y;
      }
      break;
    }
    case FX_SPIRAL: {
      // waagrechtes Oszilloskop, dreht durch die Rueckkopplung zur Spirale
      int py = cy;
      for (int i = 0; i < FS_PTS; i++) {
        int y = cy + fsWave[i] * 4 / 5;
        if (i) fsLine(i - 1, py, i, y, 255);
        py = y;
      }
      break;
    }
    case FX_FIRE: {
      // Spektrum als Glut am unteren Rand, die Rueckkopplung laesst es nach oben lodern
      for (int b = 0; b < FS_BARS; b++) {
        // nur die Spitze glueht hell, darunter dunkle Glut -> Flammen statt gelber Wand
        int h = fsBars[b] * 36 / FS_MAX;
        for (int y = FS_H - h; y < FS_H; y++)
          for (int x = b * 5; x < b * 5 + 4; x++) fsPlot(x, y, (y < FS_H - h + 3) ? 255 : 110);
      }
      break;
    }
    case FX_STARGATE: {
      // Strahlen je Frequenzband vom Rand zur Mitte; Rueckkopplung zieht sie nach innen
      float rot = fsFrameNo * 0.02f;
      for (int b = 0; b < FS_BARS; b++) {
        float a = rot + b * 2 * PI / FS_BARS;
        float r1 = 75, r0 = 75 - fsBars[b] * 0.6f;
        fsLine(cx + (int)(cosf(a) * r0), cy + (int)(sinf(a) * r0), cx + (int)(cosf(a) * r1), cy + (int)(sinf(a) * r1), 255);
      }
      break;
    }
    case FX_PLASMA: {
      // vier ueberlagerte Sinuswellen (waagrecht, senkrecht, diagonal, kreisfoermig); Bass treibt das Tempo
      float lvl = (fsBars[0] + fsBars[1] + fsBars[2] + fsBars[3]) / (4.0f * FS_MAX);
      fsPh[0] += 1.5f + lvl * 6;
      fsPh[1] += 1.1f + lvl * 4;
      fsPh[2] -= 0.9f + lvl * 3;
      fsPh[3] -= 2.0f + lvl * 8 + fsBeat * 1.5f;
      int p0 = (int)fsPh[0], p1 = (int)fsPh[1], p2 = (int)fsPh[2], p3 = (int)fsPh[3];
      for (int y = 0; y < FS_H; y++) {
        uint8_t *row = fsCur + y * FS_W;
        const uint8_t *dist = fsPrev + y * FS_W;
        int vy = fsSin[(y * 4 + p1) & 255];
        for (int x = 0; x < FS_W; x++)
          row[x] = (fsSin[(x * 3 + p0) & 255] + vy + fsSin[((x + y) * 2 + p2) & 255] + fsSin[(dist[x] + p3) & 255]) >> 2;
      }
      break;
    }
    case FX_STARS: {
      // Flug durchs All: Tempo nach Lautstaerke, Schub beim Beat; Striche von alter zu neuer Position
      float lvl = 0;
      for (int b = 0; b < FS_BARS; b++) lvl += fsBars[b];
      lvl /= FS_BARS * FS_MAX;
      float speed = 0.006f + lvl * 0.03f + fsBeat * 0.004f;
      for (int i = 0; i < FS_STARS; i++) {
        float z0 = fsStZ[i];
        int x0 = cx + (int)(fsStX[i] / z0 * 40), y0 = cy + (int)(fsStY[i] / z0 * 40);
        fsStZ[i] -= speed;
        if (fsStZ[i] < 0.03f) {
          fsStarReset(i, true);
          continue;
        }
        float z = fsStZ[i];
        int x1 = cx + (int)(fsStX[i] / z * 40), y1 = cy + (int)(fsStY[i] / z * 40);
        if (x1 < -20 || x1 > FS_W + 20 || y1 < -20 || y1 > FS_H + 20) {
          fsStarReset(i, true);
          continue;
        }
        fsLine(x0, y0, x1, y1, (uint8_t)constrain((int)((1.05f - z) * 255), 40, 255));
      }
      break;
    }
    case FX_CLASSIC: {
      // grosses Winamp-Spektrum mit fallenden Spitzen; Farbe nach Hoehe
      for (int b = 0; b < FS_BARS; b++) {
        float h = fsBars[b] * (FS_H - 4) / (float)FS_MAX;
        if (h >= fsPeaks[b]) fsPeaks[b] = h;
        else fsPeaks[b] = max(0.0f, fsPeaks[b] - 0.8f);
        for (int y = FS_H - (int)h; y < FS_H; y++) {
          uint8_t v = 1 + (FS_H - 1 - y) * 253 / (FS_H - 1);
          for (int x = b * 5; x < b * 5 + 4; x++) fsCur[y * FS_W + x] = v;
        }
        int py = FS_H - 1 - (int)fsPeaks[b];
        if (fsPeaks[b] > 0)
          for (int x = b * 5; x < b * 5 + 4; x++) fsCur[py * FS_W + x] = 255;
      }
      break;
    }
  }
}

// Cover zerfliesst: jedes Bild = 3/4 voriges Bild (nach unten getropft, seitlich gewellt) + 1/4 Cover
// (im Takt gezoomt). Beim Beat schlaegt das Cover staerker durch. Rechnet in echten Farben (RGB565).
static inline uint16_t fsAvg(uint16_t a, uint16_t b) { return ((a & 0xF7DE) + (b & 0xF7DE)) >> 1; }

static void fsCoverFrame() {
  static uint16_t tmp[FS_W];
  float lvl = 0;
  for (int b = 0; b < FS_BARS; b++) lvl += fsBars[b];
  lvl /= FS_BARS * FS_MAX;
  int drip = (int)(lvl * 10);  // 0..10: Anteil tropfender Pixel (von 8)
  float wob = 0.5f + lvl * 4 + fsBeat * 0.4f;
  float zoom = (1.0f - fsBeat * 0.015f) * COVER_W / 120.0f;
  float t = fsFrameNo * 0.09f;
  bool beat = fsBeat >= 6;
  for (int y = FS_H - 1; y >= 0; y--) {
    uint16_t *row = fsRgbRow(y);
    memcpy(tmp, row, sizeof(tmp));
    int dx = (int)lroundf(sinf(y * 0.13f + t) * wob);
    int v = (int)((y - 60) * zoom) + COVER_H / 2;
    for (int x = 0; x < FS_W; x++) {
      bool down = y > 0 && ((x * 37 + y * 11 + fsFrameNo * 5) & 7) < drip;
      int sx = constrain(x + dx, 0, FS_W - 1);
      uint16_t prev = down ? fsRgbRow(y - 1)[sx] : tmp[sx];
      uint16_t cov = fsCoverAt((int)((x - 80) * zoom) + COVER_W / 2, v);
      uint16_t half = fsAvg(prev, cov);
      row[x] = beat ? half : fsAvg(prev, half);
    }
  }
  static uint16_t line[320];
  tft.startWrite();
  tft.setAddrWindow(0, 0, 320, 240);
  for (int y = 0; y < FS_H; y++) {
    const uint16_t *row = fsRgbRow(y);
    for (int x = 0; x < FS_W; x++) line[2 * x] = line[2 * x + 1] = fsSwap(row[x]);
    tft.pushPixels(line, 320);
    tft.pushPixels(line, 320);
  }
  tft.endWrite();
}

// Albumcover: das Cover scharf und gross in der Mitte (pulsiert mit dem Bass), dahinter dasselbe Cover
// gestreckt und abgedunkelt; links und rechts Spektrum-Balken, durch die das Hintergrundbild in voller
// Helligkeit scheint. Unten der Titel. Wird direkt in voller Aufloesung gezeichnet (keine Puffer).
static inline uint16_t fsDim(uint16_t c) { return ((c >> 2) & 0x39E7) + ((c >> 3) & 0x18E3); }  // ~3/8 hell

static void fsAlbumText(uint16_t *line, int y, const char *s, int ty) {
  // GLCD-Schrift doppelt gross (12x16 je Zeichen), weiss mit dunklem Rand
  int row = (y - ty) >> 1;
  if (row < -1 || row > 8) return;
  int n = strlen(s), x0 = (320 - n * 12) / 2;
  for (int i = 0; i < n; i++) {
    const uint8_t *g = &font[(uint8_t)s[i] * 5];
    for (int col = -1; col <= 5; col++) {
      // Rand: Pixel neben einem gesetzten Pixel (8er-Nachbarschaft)
      bool on = false, edge = false;
      for (int dc = -1; dc <= 1; dc++) {
        int c = col + dc;
        if (c < 0 || c > 4) continue;
        uint8_t bits = pgm_read_byte(&g[c]);
        for (int dr = -1; dr <= 1; dr++) {
          int r = row + dr;
          if (r < 0 || r > 7 || !(bits & (1 << r))) continue;
          if (!dc && !dr) on = true;
          else edge = true;
        }
      }
      if (!on && !edge) continue;
      uint16_t c = on ? 0xFFFF : 0x0000;
      int x = x0 + i * 12 + col * 2;
      for (int k = 0; k < 2; k++)
        if ((unsigned)(x + k) < 320) line[x + k] = c;
    }
  }
}

static void fsAlbumFrame() {
  static uint16_t line[320];
  static int16_t barTop[320];  // je Bildspalte: oberste Zeile des Balkens (240 = keiner), Spitze
  static int16_t peakY[320];
  // 16 Balken je Seite, Bass zur Mitte hin; zwei Baender je Balken
  float pk[16];
  int bh[16];
  for (int b = 0; b < 16; b++) {
    int v = max(fsBars[2 * b], fsBars[2 * b + 1]);
    float h = v * 200.0f / FS_MAX;
    bh[b] = (int)h;
    if (h >= fsPeaks[b]) fsPeaks[b] = h;
    else fsPeaks[b] = max(0.0f, fsPeaks[b] - 2.5f);
    pk[b] = fsPeaks[b];
  }
  for (int x = 0; x < 320; x++) barTop[x] = peakY[x] = 240;
  for (int b = 0; b < 16; b++)
    for (int k = 0; k < 3; k++) {
      int xl = 66 - 4 * b - k, xr = 253 + 4 * b + k;
      barTop[xl] = barTop[xr] = 240 - bh[b];
      peakY[xl] = peakY[xr] = pk[b] > 1 ? 238 - (int)pk[b] : 240;
    }
  // Cover: 176 px, mit dem Bass bis 192; leicht schwankend
  int S = 176 + fsBeat * 2;
  int cx = 160 + (int)lroundf(sinf(fsFrameNo * 0.02f) * 3), cy = 100;
  int x0 = cx - S / 2, y0 = cy - S / 2;
  uint32_t step = (uint32_t)COVER_W * 65536 / S;
  bool flash = fsBeat >= 7;  // Rahmen blitzt beim Schlag
  bool text = millis() < fsTextUntil;
  bool two = fsText[1][0] != 0;
  int ty0 = two ? 200 : 210, ty1 = 220;
  tft.startWrite();
  tft.setAddrWindow(0, 0, 320, 240);
  for (int y = 0; y < 240; y++) {
    const uint16_t *bg = coverBuf + (y * COVER_H / 240) * COVER_W;
    for (int x = 0; x < 320; x++) {
      uint16_t c = fsSwap(bg[x * COVER_W / 320]);
      line[x] = (y >= barTop[x]) ? c : (y == peakY[x] || y == peakY[x] + 1) ? 0xFFFF : fsDim(c);
    }
    if (y >= y0 - 2 && y < y0 + S + 2) {
      int a = max(0, x0 - 2), e = min(320, x0 + S + 2);
      if (y < y0 || y >= y0 + S) {
        for (int x = a; x < e; x++) line[x] = flash ? 0xFFFF : 0x0000;
      } else {
        const uint16_t *src = coverBuf + ((uint32_t)(y - y0) * step >> 16) * COVER_W;
        for (int x = a; x < e; x++) {
          int u = x - x0;
          line[x] = (u < 0 || u >= S) ? (flash ? 0xFFFF : 0x0000) : fsSwap(src[(uint32_t)u * step >> 16]);
        }
      }
    } else if (y >= y0 + S + 2 && y < y0 + S + 8) {  // Schatten unter dem Cover
      for (int x = max(0, x0 + 4); x < min(320, x0 + S + 4); x++) line[x] = fsDim(fsDim(line[x]));
    }
    if (text) {
      fsAlbumText(line, y, fsText[0], ty0);
      if (two) fsAlbumText(line, y, fsText[1], ty1);
    }
    for (int x = 0; x < 320; x++) line[x] = fsSwap(line[x]);
    tft.pushPixels(line, 320);
  }
  tft.endWrite();
}

static void fsPush() {
  static uint16_t line[320];
  tft.startWrite();
  tft.setAddrWindow(0, 0, 320, 240);
  for (int y = 0; y < FS_H; y++) {
    const uint8_t *row = fsCur + y * FS_W;
    for (int x = 0; x < FS_W; x++) line[2 * x] = line[2 * x + 1] = fsPal[row[x]];
    tft.pushPixels(line, 320);
    tft.pushPixels(line, 320);
  }
  tft.endWrite();
}

// ---------- Ein/Aus ----------
void fsEnter() {
  if (fsActive) return;
  if (standby) leaveStandby();  // im Standby liefe der Effekt unsichtbar (die Hauptschleife zeichnet ihn nicht)
  // Steam-Spielbild freigeben (beides zusammen liesse kaum Speicher fuers WLAN), nach fsExit neu holen
  gmRelease();
  fsCur = (uint8_t *)malloc(FS_W * FS_H);
  fsPrev = (uint8_t *)malloc(FS_W * FS_H);
  if (!fsCur || !fsPrev) {
    host.printf("#Vollbild: zu wenig Speicher (frei %u, Block %u)\n", ESP.getFreeHeap(), ESP.getMaxAllocHeap());
    free(fsCur), free(fsPrev);
    fsCur = fsPrev = nullptr;
    return;
  }
  int prev = 1;
  for (int i = 0; i <= FS_BARS; i++) {
    int e = (int)roundf(powf(FFT_N / 2, i / (float)FS_BARS));
    if (e <= prev) e = prev + 1;
    fsBandEdge[i] = e;
    prev = e;
  }
  memset(fsCur, 0, FS_W * FS_H);
  memset(fsPeaks, 0, sizeof(fsPeaks));
  for (int i = 0; i < 256; i++) fsSin[i] = (uint8_t)(127.5f + 127.5f * sinf(i * 2 * PI / 256));
  if (remoteMode && !coverValid) hostSend("cover");  // fuer den Cover-Effekt
  fsActive = true;
  fsSelectPreset(fsPreset);
  fsShowText("Tippen: Effekt  Halten: Ende", 2500);
  fsShownTitleVer = titleVer;
  fsPingAt = 0;
  Serial.println("Vollbild-Visualisierung an");
}

void fsExit() {
  if (!fsActive) return;
  fsActive = false;
  free(fsCur), free(fsPrev);
  fsCur = fsPrev = nullptr;
  prefs.putInt("fx", fsPreset);
  fullRedraw();
  gmRefetch();
}

// F-Zeile der Bridge: "F <160 Wellenform> <32 Baender>", Zeichen = '0' + Wert
void fsHostLine(const char *l) {
  if (strlen(l) < 2 + FS_PTS + 1 + FS_BARS || l[2 + FS_PTS] != ' ') return;
  for (int i = 0; i < FS_PTS; i++) hostFsWave[i] = constrain(l[2 + i] - '0', 0, FS_MAX);
  for (int b = 0; b < FS_BARS; b++) hostFsBars[b] = constrain(l[3 + FS_PTS + b] - '0', 0, FS_MAX);
  fsHostAt = millis();
}

// Touch im Vollbild: kurz tippen = naechster Effekt, halten = zurueck
void fsTouch(bool pressed) {
  uint32_t now = millis();
  if (pressed && !fsDown) {
    fsDown = true;
    fsHoldDone = false;
    fsDownAt = now;
  } else if (pressed && fsDown && !fsHoldDone && now - fsDownAt > 600) {
    fsHoldDone = true;
    fsExit();
  } else if (!pressed && fsDown) {
    fsDown = false;
    if (!fsHoldDone && fsActive) fsSelectPreset(fsPreset + 1);
  }
}

void fsFrame() {
  uint32_t t0 = micros();
  uint32_t now = millis();
  if (remoteMode && now - fsPingAt > 1000) {
    hostSend("fs");  // Bridge soll feine Daten (F-Zeilen) schicken
    fsPingAt = now;
  }
  if (now - fsPresetAt > 30000) fsSelectPreset(fsPreset + 1);  // wie MilkDrop: Effekt wechselt von selbst
  if (titleVer != fsShownTitleVer) {
    fsShownTitleVer = titleVer;
    char t[160];
    portENTER_CRITICAL(&titleMux);
    strlcpy(t, trackTitle, sizeof(t));
    portEXIT_CRITICAL(&titleMux);
    fsShowText(t, 5000);
  }
  fsGetAudio();
  fsHue += 0.6f + (fsBeat == 8 ? 25 : 0);
  if (fsPreset == FX_COVER || fsPreset == FX_ALBUM) {
    if (!fsHaveCover()) fsSelectPreset(fsPreset + 1);  // Cover weg (z.B. Player ohne Bild)
    else {
      if (fsPreset == FX_COVER) fsCoverFrame();
      else fsAlbumFrame();
      fsFrameNo++;
      fsUsFrame += micros() - t0;
      fsUsN++;
      return;
    }
  }
  // Rueckkopplung: voriges Bild verzerrt und abgedunkelt uebernehmen (Plasma malt alles neu)
  if (fsPreset != FX_PLASMA) fsFeedback();
  fsDrawAudio();
  // Text kommt in den Rueckkopplungs-Puffer erst nach dem Kopieren -> er hinterlaesst Spuren wie bei MilkDrop
  if (now < fsTextUntil) {
    bool two = fsText[1][0] != 0;
    fsString(fsText[0], two ? FS_H - 22 : FS_H - 13);
    if (two) fsString(fsText[1], FS_H - 12);
  }
  fsBuildPalette();
  uint32_t t1 = micros();
  fsPush();
  fsUsPush += micros() - t1;
  if (fsPreset != FX_PLASMA) {  // Plasma: fsPrev haelt die Abstandstabelle
    uint8_t *t = fsPrev;
    fsPrev = fsCur;
    fsCur = t;
  }
  fsFrameNo++;
  fsUsFrame += micros() - t0;
  fsUsN++;
}
