// WLAN-Verbindung zur Bridge: dasselbe Zeilenprotokoll wie ueber USB, nur per TCP.
//
// - Eingerichtet wird per USB mit "J\tSSID\tPasswort\tSchluessel" (nur ueber USB angenommen, "J" allein
//   vergisst das WLAN). Gespeichert im NVS des CYD, das Passwort wird nie zurueckgemeldet.
// - Der CYD meldet sich alle 2 s per UDP-Broadcast an Port NET_UDP_PORT: "CYDAMP <Kennung> <TCP-Port> <belegt>".
// - Die Bridge verbindet sich per TCP (NET_TCP_PORT) und schickt als erste Zeile "A <Schluessel>". Erst dann
//   gilt die Verbindung; eine neue angemeldete Verbindung ersetzt die alte.
// - Antworten (host.print...) gehen dorthin, wo zuletzt Daten herkamen: USB oder WLAN.
// - Bluetooth-Ausgabe und WLAN teilen sich Funk und Speicher: startet Bluetooth, geht das WLAN aus.
#pragma once
#include <WiFi.h>
#include <WiFiUdp.h>

#define NET_TCP_PORT 4210
#define NET_UDP_PORT 4211

WiFiServer netServer(NET_TCP_PORT);
WiFiClient netClient;   // angemeldete Bridge
WiFiClient netPending;  // neue Verbindung, wartet auf "A <Schluessel>"
WiFiUDP netUdp;
uint32_t netPendingAt = 0, netBeaconAt = 0;
char netAuth[48];
int netAuthLen = 0;
bool netOn = false;      // WLAN eingerichtet und gestartet
bool netViaTcp = false;  // Antworten an die WLAN-Bridge statt an USB
// Angemeldete Apps: bis zu NET_KEYS Schluessel (z.B. Linux und Windows auf demselben PC), neuester zuerst.
// NVS: "wk0".."wk3" (aeltere Firmware hatte einen einzigen unter "wkey").
#define NET_KEYS 4
char netKeys[NET_KEYS][33];
char netId[7];  // Kennung aus den letzten 3 Bytes der MAC
char netSsid[33];

// Preferences::getString meldet fehlende Schluessel als Fehler auf der seriellen Leitung - mitten in die
// Antwortzeilen an die Bridge. Deshalb vorher nachsehen.
String netPref(const char *k) { return prefs.isKey(k) ? prefs.getString(k, "") : String(); }

class HostOut : public Print {
 public:
  size_t write(uint8_t c) override { return write(&c, 1); }
  size_t write(const uint8_t *b, size_t n) override {
    if (netViaTcp && netClient.connected()) return netClient.write(b, n);
    return Serial.write(b, n);
  }
  void flush() override {
    if (!netViaTcp) Serial.flush();  // WiFiClient::flush() wuerde den Empfangspuffer leeren
  }
};
HostOut host;

static void feedSerial(const uint8_t *p, size_t n);

// 0 = nicht eingerichtet, 1 = verbindet, 2 = im WLAN, 3 = Bridge per WLAN verbunden
int netState() {
  if (!netOn) return 0;
  if (WiFi.status() != WL_CONNECTED) return 1;
  return netClient.connected() ? 3 : 2;
}

void netLoadKeys() {
  char k[4] = "wk0";
  for (int i = 0; i < NET_KEYS; i++) {
    k[2] = '0' + i;
    netPref(k).toCharArray(netKeys[i], sizeof(netKeys[i]));
  }
  if (!netKeys[0][0] && prefs.isKey("wkey")) {  // von der Ein-Schluessel-Firmware uebernehmen
    netPref("wkey").toCharArray(netKeys[0], sizeof(netKeys[0]));
    prefs.putString("wk0", netKeys[0]);
    prefs.remove("wkey");
  }
}

void netSaveKeys() {
  char k[4] = "wk0";
  for (int i = 0; i < NET_KEYS; i++) {
    k[2] = '0' + i;
    if (netKeys[i][0]) prefs.putString(k, netKeys[i]);
    else if (prefs.isKey(k)) prefs.remove(k);
  }
}

// Schluessel einer App anmelden: nach vorn, der aelteste faellt bei mehr als NET_KEYS heraus
void netAddKey(const char *key) {
  if (!key || !key[0] || strlen(key) >= sizeof(netKeys[0])) return;
  int at = NET_KEYS - 1;
  for (int i = 0; i < NET_KEYS; i++)
    if (!strcmp(netKeys[i], key)) at = i;
  if (at == 0 && !strcmp(netKeys[0], key)) return;  // schon vorn - nichts schreiben (NVS schonen)
  for (int i = at; i > 0; i--) strcpy(netKeys[i], netKeys[i - 1]);
  strlcpy(netKeys[0], key, sizeof(netKeys[0]));
  netSaveKeys();
}

bool netKeyOk(const char *key) {
  for (int i = 0; i < NET_KEYS; i++)
    if (netKeys[i][0] && !strcmp(netKeys[i], key)) return true;
  return false;
}

void netStart() {
  if (netOn) return;
  String ssid = netPref("wssid"), pass = netPref("wpass");
  netLoadKeys();
  ssid.toCharArray(netSsid, sizeof(netSsid));
  if (!ssid.length() || !netKeys[0][0]) return;
  uint8_t mac[6];
  WiFi.macAddress(mac);
  snprintf(netId, sizeof(netId), "%02x%02x%02x", mac[3], mac[4], mac[5]);
  WiFi.mode(WIFI_STA);
  WiFi.setHostname("cydamp");
  WiFi.setSleep(false);  // sonst ruckeln Spektrum und Touch-Antworten (Funk schlaeft bis zu 100 ms)
  WiFi.setAutoReconnect(true);
  WiFi.begin(ssid.c_str(), pass.c_str());
  netServer.begin();
  netServer.setNoDelay(true);
  netOn = true;
  Serial.printf("WLAN startet: %s\n", ssid.c_str());
}

void netStop() {
  if (!netOn) return;
  netClient.stop();
  netPending.stop();
  netServer.end();
  netUdp.stop();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  netOn = netViaTcp = false;
  Serial.printf("WLAN aus (frei: %u)\n", ESP.getFreeHeap());
}

// "J\tSSID\tPasswort\tSchluessel" bzw. "J" (vergessen, auch alle Schluessel); nur ueber USB.
// Andere angemeldete Apps bleiben beim Einrichten erhalten.
void netConfigure(const char *args) {
  if (netViaTcp) return;
  String a = args ? args : "";
  int t1 = a.indexOf('\t'), t2 = t1 < 0 ? -1 : a.indexOf('\t', t1 + 1);
  netStop();
  if (t1 < 0 || t2 < 0) {
    prefs.remove("wssid");
    prefs.remove("wpass");
    prefs.remove("wkey");
    memset(netKeys, 0, sizeof(netKeys));
    netSaveKeys();
    netSsid[0] = 0;
    Serial.println("WLAN vergessen");
    return;
  }
  prefs.putString("wssid", a.substring(0, t1));
  prefs.putString("wpass", a.substring(t1 + 1, t2));
  netLoadKeys();
  netAddKey(a.substring(t2 + 1).c_str());
  netStart();
}

// WLAN-Suche fuer die App ("R"): Antwort "#wifi\t<rssi>,<verschluesselt>,<SSID>\t..." (SSID zuletzt, darf
// Kommas enthalten). Laeuft im Hintergrund, die Hauptschleife bleibt fluessig. Ohne eingerichtetes WLAN wird
// der Funk nur fuer die Suche eingeschaltet.
bool netScanning = false, netScanTemp = false;

void netScanStart() {
  if (netScanning) return;
  if (!netOn) {
    WiFi.mode(WIFI_STA);
    netScanTemp = true;
  }
  WiFi.scanDelete();
  WiFi.scanNetworks(true);
  netScanning = true;
}

void netScanPoll() {
  int n = WiFi.scanComplete();
  if (n == WIFI_SCAN_RUNNING) return;
  netScanning = false;
  host.print("#wifi");
  for (int i = 0; i < n && i < 30; i++) {
    String ssid = WiFi.SSID(i);
    if (!ssid.length()) continue;  // versteckte Netze
    ssid.replace('\t', ' ');
    host.printf("\t%d,%d,%s", (int)WiFi.RSSI(i), WiFi.encryptionType(i) != WIFI_AUTH_OPEN ? 1 : 0, ssid.c_str());
  }
  host.print("\n");
  WiFi.scanDelete();
  if (netScanTemp) {
    WiFi.mode(WIFI_OFF);
    netScanTemp = false;
  }
}

void netPoll() {
  if (netScanning) netScanPoll();
  if (!netOn) return;
  uint32_t now = millis();
  if (WiFi.status() == WL_CONNECTED && now - netBeaconAt > 2000) {
    netBeaconAt = now;
    netUdp.beginPacket(WiFi.broadcastIP(), NET_UDP_PORT);
    netUdp.printf("CYDAMP %s %d %d\n", netId, NET_TCP_PORT, netClient.connected() ? 1 : 0);
    netUdp.endPacket();
  }
  if (netServer.hasClient()) {
    WiFiClient c = netServer.available();
    if (c) {
      netPending.stop();
      netPending = c;
      netPending.setNoDelay(true);
      netPendingAt = now;
      netAuthLen = 0;
    }
  }
  if (netPending) {
    while (netPending.available()) {
      char ch = netPending.read();
      if (ch == '\r') continue;
      if (ch != '\n') {
        if (netAuthLen < (int)sizeof(netAuth) - 1) netAuth[netAuthLen++] = ch;
        continue;
      }
      netAuth[netAuthLen] = 0;
      if (netAuth[0] == 'A' && netAuth[1] == ' ' && netKeyOk(netAuth + 2)) {
        netClient.stop();
        netClient = netPending;
        netClient.print("#ok\n");
        Serial.printf("Bridge per WLAN: %s\n", netClient.remoteIP().toString().c_str());
      } else {
        netPending.print("#denied\n");
        netPending.stop();
      }
      netPending = WiFiClient();
      break;
    }
    if (netPending && (now - netPendingAt > 3000 || !netPending.connected())) {
      netPending.stop();
      netPending = WiFiClient();
    }
  }
  if (netClient) {
    static uint8_t in[512];
    int avail;
    while ((avail = netClient.available()) > 0) {
      int got = netClient.read(in, min(avail, (int)sizeof(in)));
      if (got <= 0) break;
      netViaTcp = true;
      feedSerial(in, got);
    }
    if (!netClient.connected()) {
      netClient.stop();
      netClient = WiFiClient();
      netViaTcp = false;
    }
  }
}
