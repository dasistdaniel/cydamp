// Bluetooth-Lautsprecher (A2DP-Quelle) fuer die lokale Wiedergabe.
// Der MP3-Decoder schreibt in einen Ringpuffer (44,1 kHz Stereo), der Bluetooth-Stack holt sich daraus die Daten.
// Ohne Verbindung spielt der interne Lautsprecher weiter.
#pragma once
#include "BluetoothA2DPSource.h"

#include <nvs.h>

// Suche pausieren: Das Anfunken des gespeicherten Lautsprechers (alle 10 s, einige Sekunden lang) und die
// Geraetesuche senden im 1,25-ms-Raster - das brummt mit 800 Hz im eingebauten Verstaerker mit.
class CydA2DP : public BluetoothA2DPSource {
 public:
  void pauseSearch() {
    is_target_status_active = false;  // Herzschlag funkt den Lautsprecher nicht mehr an
    is_end = true;                    // abgebrochene Geraetesuche nicht neu starten
    if (discovery_active) esp_bt_gap_cancel_discovery();
  }
  void resumeSearch() {
    is_target_status_active = true;
    is_end = false;
    if (s_a2d_state == APP_AV_STATE_DISCOVERING && !discovery_active)
      esp_bt_gap_start_discovery(ESP_BT_INQ_MODE_GENERAL_INQUIRY, 10, 0);
  }
};

// gespeicherten Lautsprecher vergessen (die Bibliothek merkt sich die Adresse im NVS unter "connected_bda")
void btForgetPeer() {
  nvs_handle h;
  if (nvs_open("connected_bda", NVS_READWRITE, &h) == ESP_OK) {
    nvs_erase_all(h);
    nvs_commit(h);
    nvs_close(h);
  }
}
CydA2DP a2dp;

bool btChosen = false;    // Ausgabe "Bluetooth" gewaehlt (Einstellung)
bool btEnabled = false;   // Bluetooth-Stack laeuft (nur lokal, nicht im Fernsteuer-Modus)
char btTarget[48] = "";   // gewaehlter Lautsprecher (Name)
volatile uint32_t btConnVer = 0;  // Verbindungsstatus geaendert

// ---- gefundene Geraete (fuer die Auswahlliste) ----
#define BT_MAX_DEV 10
struct BtDev {
  char name[40];
  int rssi;
  uint32_t seen;
};
BtDev btDevs[BT_MAX_DEV];
volatile int btDevN = 0;
volatile uint32_t btDevVer = 0;
portMUX_TYPE btMux = portMUX_INITIALIZER_UNLOCKED;

static bool btSsidCB(const char *name, esp_bd_addr_t, int rssi) {
  if (!name || !name[0]) return false;
  portENTER_CRITICAL(&btMux);
  int i = 0;
  while (i < btDevN && strcmp(btDevs[i].name, name)) i++;
  if (i == btDevN && btDevN < BT_MAX_DEV) {
    strlcpy(btDevs[i].name, name, sizeof(btDevs[i].name));
    btDevN++;
  }
  if (i < btDevN) {
    btDevs[i].rssi = rssi;
    btDevs[i].seen = millis();
  }
  btDevVer++;
  portEXIT_CRITICAL(&btMux);
  return btTarget[0] && !strcmp(name, btTarget);  // true = damit verbinden
}

// ---- Ringpuffer: je Eintrag ein Stereo-Frame (links unten, rechts oben) ----
#define BT_RING 4096  // ~93 ms bei 44,1 kHz
static uint32_t *btRing = nullptr;  // 16 KB, erst beim Start von Bluetooth belegt (im Fernsteuer-Modus frei)
static volatile uint32_t btW = 0, btR = 0;
static volatile bool btFlushReq = false;
static volatile uint32_t btUnderruns = 0;

static inline uint32_t btFree() { return BT_RING - (btW - btR); }
static inline void btPush(int16_t l, int16_t r) {
  btRing[btW & (BT_RING - 1)] = (uint16_t)l | ((uint32_t)(uint16_t)r << 16);
  btW = btW + 1;
}
void btFlush() { btFlushReq = true; }  // bei Stop, Titelwechsel, Spulen

// Bluetooth-Task holt Daten; fehlt etwas, kommt Stille
static int32_t btDataCB(Frame *f, int32_t n) {
  if (btFlushReq) {
    btR = btW;
    btFlushReq = false;
  }
  uint32_t avail = btW - btR;
  int32_t i = 0;
  for (; i < n && (uint32_t)i < avail; i++) {
    uint32_t v = btRing[(btR + i) & (BT_RING - 1)];
    int16_t l = (int16_t)(v & 0xFFFF), r = (int16_t)(v >> 16);
    f[i].channel1 = l;
    f[i].channel2 = r;
    // Visualisierung hier fuettern, dann laeuft sie mit dem Ton statt dem Decoder voraus
    visBuf[visPos & (VIS_N - 1)] = (int16_t)(((int32_t)l + r) / 2);
    visPos++;
  }
  btR = btR + i;
  if (i < n && avail) btUnderruns++;
  for (; i < n; i++) f[i].channel1 = f[i].channel2 = 0;
  return n;
}

static void btConnCB(esp_a2d_connection_state_t st, void *) {
  Serial.printf("Bluetooth: %s\n", st == ESP_A2D_CONNECTION_STATE_CONNECTED ? "verbunden" :
                                   st == ESP_A2D_CONNECTION_STATE_CONNECTING ? "verbinde..." :
                                   st == ESP_A2D_CONNECTION_STATE_DISCONNECTED ? "getrennt" : "trenne...");
  btConnVer++;
}

bool btConnected() { return btEnabled && a2dp.is_connected(); }

// Suchgrenze: ohne Verbindung nach BT_SEARCH_MS aufhoeren, damit der interne Lautsprecher nicht brummt.
// Neu gesucht wird bei Play (aus Stopp/Pause) und solange das Audio-Menue offen ist.
#define BT_SEARCH_MS 60000
bool btSearchPaused = false;
uint32_t btSearchSince = 0;
void btSearchAgain() {
  btSearchSince = millis();
  if (!btSearchPaused) return;
  btSearchPaused = false;
  a2dp.resumeSearch();
  Serial.println("Bluetooth: suche wieder");
  btConnVer++;
}
void btSearchTick(bool keepSearching) {
  if (!btEnabled) return;
  if (keepSearching || a2dp.is_connected()) {
    btSearchAgain();
    return;
  }
  if (!btSearchPaused && millis() - btSearchSince > BT_SEARCH_MS) {
    btSearchPaused = true;
    a2dp.pauseSearch();
    Serial.println("Bluetooth: Lautsprecher nicht gefunden, Suche pausiert");
    btConnVer++;
  }
}

// Status fuer Menue und Anzeige: 0 aus, 1 sucht, 2 verbindet/wartet auf bekannten Lautsprecher, 3 verbunden
int btState() {
  if (!btEnabled) return 0;
  if (a2dp.is_connected()) return 3;
  return a2dp.is_discovery_active() ? 1 : 2;
}

void btStartStack() {
  if (btEnabled) return;
  Serial.printf("Bluetooth startet (frei vorher: %u)\n", ESP.getFreeHeap());
  if (!btRing) btRing = (uint32_t *)calloc(BT_RING, sizeof(uint32_t));
  if (!btRing) {
    Serial.println("Bluetooth: zu wenig Speicher fuer den Puffer");
    btChosen = false;  // nicht jedes Bild neu versuchen
    return;
  }
  // Nur klassisches Bluetooth starten: den BLE-Teil des Controllers brauchen wir nicht, das spart Speicher.
  // Die Bibliothek sieht dann einen laufenden Controller und startet ihn nicht nochmal.
  if (esp_bt_controller_get_status() == ESP_BT_CONTROLLER_STATUS_IDLE) {
    esp_bt_controller_mem_release(ESP_BT_MODE_BLE);
    esp_bt_controller_config_t cfg = BT_CONTROLLER_INIT_CONFIG_DEFAULT();
    cfg.mode = ESP_BT_MODE_CLASSIC_BT;
    if (esp_bt_controller_init(&cfg) == ESP_OK) {
      while (esp_bt_controller_get_status() == ESP_BT_CONTROLLER_STATUS_IDLE) delay(1);
      if (esp_bt_controller_enable(ESP_BT_MODE_CLASSIC_BT) != ESP_OK) Serial.println("Bluetooth: Classic-Start fehlgeschlagen");
    }
  }
  a2dp.set_local_name("CYDamp");
  a2dp.set_ssid_callback(btSsidCB);
  a2dp.set_data_callback_in_frames(btDataCB);
  a2dp.set_on_connection_state_changed(btConnCB);
  a2dp.set_auto_reconnect(true);  // gespeicherten Lautsprecher alle 10 s wieder versuchen
  a2dp.start();
  btEnabled = true;
  btSearchSince = millis();
  Serial.printf("Bluetooth laeuft (frei nachher: %u)\n", ESP.getFreeHeap());
}
