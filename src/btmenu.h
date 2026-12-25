// Menue "Audio-Ausgabe": interner Lautsprecher oder Bluetooth, Lautsprecher suchen und waehlen.
// Oeffnen: EJECT gedrueckt halten. Wird in main.cpp nach dem Vollbild-Code eingebunden.
#pragma once

bool btMenu = false;
static int bmShownState = -1;
static uint32_t bmShownDevVer = 0, bmShownConnVer = 0;
static char bmShownTarget[48] = "";

#define BM_BTN_Y 30
#define BM_BTN_H 34
#define BM_STATUS_Y 74
#define BM_LIST_Y 96
#define BM_ROW_H 22
#define BM_ROWS 5
#define BM_DONE_Y 206

// Einstellung speichern und neu starten: der Bluetooth-Stack laesst sich nicht sauber im Betrieb umschalten
void btApplyAndRestart(int outMode, bool forget) {
  prefs.putInt("out", outMode);
  if (forget) {
    btForgetPeer();
    prefs.putString("bttgt", "");
  }
  tft.fillRect(0, BM_STATUS_Y, 320, BM_DONE_Y - BM_STATUS_Y, TFT_BLACK);
  tft.setTextFont(1);
  tft.setTextSize(2);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(C_PL_TXT, TFT_BLACK);
  tft.drawString("Starte neu...", 160, 140);
  tft.setTextSize(1);
  tft.setTextDatum(TL_DATUM);
  delay(300);
  ESP.restart();
}

void btChoose(const char *name) {
  strlcpy(btTarget, name, sizeof(btTarget));
  prefs.putString("bttgt", btTarget);
  Serial.printf("Bluetooth-Ziel: %s\n", btTarget);
  btConnVer++;  // Menue neu zeichnen; verbunden wird beim naechsten Fund in der Suche
}

static void bmButton(int x, int w, const char *label, bool on) {
  uint16_t bg = on ? C_LCD : RGB(30, 30, 38), fg = on ? TFT_BLACK : C_PL_TXT;
  tft.fillRoundRect(x, BM_BTN_Y, w, BM_BTN_H, 6, bg);
  tft.drawRoundRect(x, BM_BTN_Y, w, BM_BTN_H, 6, on ? C_LCD : RGB(70, 70, 84));
  tft.setTextFont(1);
  tft.setTextSize(2);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(fg);
  tft.drawString(label, x + w / 2, BM_BTN_Y + BM_BTN_H / 2 + 1);
  tft.setTextSize(1);
  tft.setTextDatum(TL_DATUM);
}

static void bmBigButton(int y, const char *label) {
  tft.fillRoundRect(40, y, 240, 28, 6, RGB(30, 30, 38));
  tft.drawRoundRect(40, y, 240, 28, 6, RGB(70, 70, 84));
  tft.setTextFont(1);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(C_PL_TXT);
  tft.drawString(label, 160, y + 14);
  tft.setTextDatum(TL_DATUM);
}

static void bmSignal(int x, int y, int rssi) {
  int bars = rssi > -60 ? 4 : rssi > -70 ? 3 : rssi > -80 ? 2 : 1;
  for (int i = 0; i < 4; i++)
    tft.fillRect(x + i * 4, y + 9 - i * 3, 3, 3 + i * 3, i < bars ? C_LCD : RGB(50, 50, 60));
}

static void bmDrawBody() {
  int st = btState();
  bmShownState = st;
  bmShownDevVer = btDevVer;
  bmShownConnVer = btConnVer;
  strlcpy(bmShownTarget, btTarget, sizeof(bmShownTarget));
  tft.fillRect(0, BM_STATUS_Y, 320, BM_DONE_Y - BM_STATUS_Y - 2, TFT_BLACK);
  tft.setTextFont(1);
  tft.setTextSize(1);
  tft.setTextDatum(TC_DATUM);
  char line[96];
  bool known = btTarget[0] != 0;
  if (st == 0 && btChosen) {
    tft.setTextColor(C_INFO_LAB);
    tft.drawString(remoteMode ? "Fernsteuer-Modus: Ton kommt vom PC." : "Bluetooth startet gleich ...", 160, BM_STATUS_Y);
    if (remoteMode) {
      tft.drawString("Bluetooth gilt fuer die Wiedergabe von SD/Demo", 160, BM_STATUS_Y + 12);
      tft.drawString("und startet, sobald keine Bridge verbunden ist.", 160, BM_STATUS_Y + 24);
      if (btTarget[0]) {
        snprintf(line, sizeof(line), "Lautsprecher: %s", btTarget);
        tft.setTextColor(C_PL_TXT);
        tft.drawString(line, 160, BM_STATUS_Y + 42);
      }
    }
  } else if (st == 0) {
    tft.setTextColor(C_INFO_LAB);
    tft.drawString("Ton kommt aus dem eingebauten Lautsprecher.", 160, BM_STATUS_Y);
    tft.drawString("Fuer Bluetooth oben \"Bluetooth\" waehlen.", 160, BM_STATUS_Y + 12);
  } else if (st == 3) {
    snprintf(line, sizeof(line), "Verbunden mit %s", known ? btTarget : "Lautsprecher");
    tft.setTextColor(C_LCD);
    tft.drawString(line, 160, BM_STATUS_Y);
    bmBigButton(BM_LIST_Y + 10, "Anderen Lautsprecher suchen");
  } else if (st == 2 && known && btSearchPaused) {  // kommt nur ausserhalb des Menues vor, kurz beim Oeffnen
    snprintf(line, sizeof(line), "%s nicht gefunden - Suche pausiert.", btTarget);
    tft.setTextColor(C_PL_TXT);
    tft.drawString(line, 160, BM_STATUS_Y);
    tft.setTextColor(C_INFO_LAB);
    tft.drawString("Sucht wieder bei Play oder hier im Menue.", 160, BM_STATUS_Y + 12);
    bmBigButton(BM_LIST_Y + 22, "Anderen Lautsprecher suchen");
  } else if (st == 2 && known) {
    snprintf(line, sizeof(line), "Warte auf %s ...", btTarget);
    tft.setTextColor(C_PL_TXT);
    tft.drawString(line, 160, BM_STATUS_Y);
    tft.setTextColor(C_INFO_LAB);
    tft.drawString("Einschalten - bis dahin spielt der interne.", 160, BM_STATUS_Y + 12);
    bmBigButton(BM_LIST_Y + 22, "Anderen Lautsprecher suchen");
  } else {
    tft.setTextColor(C_PL_TXT);
    tft.drawString(known ? "Verbinde ..." : "Suche Lautsprecher ...", 160, BM_STATUS_Y);
    tft.setTextColor(C_INFO_LAB);
    tft.drawString("Lautsprecher koppelbereit machen, dann antippen.", 160, BM_STATUS_Y + 12);
    tft.setTextDatum(TL_DATUM);
    portENTER_CRITICAL(&btMux);
    int n = min((int)btDevN, BM_ROWS);
    BtDev devs[BM_ROWS];
    memcpy(devs, btDevs, sizeof(BtDev) * n);
    portEXIT_CRITICAL(&btMux);
    for (int i = 0; i < n; i++) {
      int y = BM_LIST_Y + 8 + i * BM_ROW_H;
      bool sel = known && !strcmp(devs[i].name, btTarget);
      tft.fillRoundRect(20, y, 280, BM_ROW_H - 3, 4, sel ? RGB(20, 60, 30) : RGB(22, 22, 28));
      tft.setTextColor(sel ? C_LCD : C_PL_TXT);
      tft.drawString(devs[i].name, 30, y + 6);
      bmSignal(274, y + 4, devs[i].rssi);
    }
    if (!n) {
      tft.setTextColor(RGB(90, 90, 100));
      tft.setTextDatum(TC_DATUM);
      tft.drawString("(noch nichts gefunden)", 160, BM_LIST_Y + 30);
    }
  }
  tft.setTextDatum(TL_DATUM);
}

void btMenuDraw() {
  tft.fillScreen(TFT_BLACK);
  tft.setTextFont(1);
  tft.setTextSize(2);
  tft.setTextDatum(TC_DATUM);
  tft.setTextColor(C_PL_CUR);
  tft.drawString("AUDIO-AUSGABE", 160, 6);
  tft.setTextSize(1);
  tft.setTextDatum(TL_DATUM);
  bmButton(10, 145, "Intern", !btChosen);
  bmButton(165, 145, "Bluetooth", btChosen);
  tft.fillRoundRect(110, BM_DONE_Y, 100, 28, 6, RGB(30, 30, 38));
  tft.drawRoundRect(110, BM_DONE_Y, 100, 28, 6, RGB(70, 70, 84));
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(C_PL_TXT);
  tft.drawString("Fertig", 160, BM_DONE_Y + 14);
  tft.setTextDatum(TL_DATUM);
  bmDrawBody();
}

void btMenuEnter() {
  if (fsActive) fsExit();
  btMenu = true;
  btMenuDraw();
}

void btMenuExit() {
  btMenu = false;
  fullRedraw();
}

void btMenuUpdate() {
  static uint32_t last = 0;
  if (millis() - last < 300) return;
  last = millis();
  if (btState() != bmShownState || btDevVer != bmShownDevVer || btConnVer != bmShownConnVer || strcmp(btTarget, bmShownTarget))
    bmDrawBody();
}

void btMenuTap(int x, int y) {
  if (y >= BM_BTN_Y && y < BM_BTN_Y + BM_BTN_H) {
    bool wantBt = x >= 160;
    if (wantBt == btChosen) return;
    if (remoteMode || (!wantBt && !btEnabled)) {
      // Stack laeuft (noch) nicht: nur umstellen, kein Neustart noetig
      btChosen = wantBt;
      prefs.putInt("out", wantBt ? 1 : 0);
      btMenuDraw();
    } else {
      btApplyAndRestart(wantBt ? 1 : 0, false);
    }
    return;
  }
  if (y >= BM_DONE_Y - 4) {
    btMenuExit();
    return;
  }
  int st = btState();
  if ((st == 3 || (st == 2 && btTarget[0])) && y >= BM_LIST_Y && y < BM_LIST_Y + 60) {
    btApplyAndRestart(1, true);  // "Anderen Lautsprecher suchen"
    return;
  }
  if ((st == 1 || st == 2) && y >= BM_LIST_Y + 8) {
    int i = (y - BM_LIST_Y - 8) / BM_ROW_H;
    char name[40] = "";
    portENTER_CRITICAL(&btMux);
    if (i >= 0 && i < btDevN && i < BM_ROWS) strlcpy(name, btDevs[i].name, sizeof(name));
    portEXIT_CRITICAL(&btMux);
    if (name[0]) btChoose(name);
  }
}
