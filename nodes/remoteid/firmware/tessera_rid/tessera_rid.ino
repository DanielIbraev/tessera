/*
  tessera_rid.ino - Tessera's drone Remote ID scanner for the ESP32-S3
  ====================================================================
  RECEIVE ONLY. Nothing in this sketch transmits.

  What Remote ID is
  -----------------
  Drones sold in the US must broadcast "Remote ID" (FAA rule; the message format
  is ASTM F3411). It is a public broadcast, made so that anyone nearby, phones
  included, can receive it: the drone's ID, where it is and how it's moving. It
  goes out as Bluetooth LE adverts and/or Wi-Fi beacon frames.

  What this sketch does
  ---------------------
  It listens on both, picks out Remote ID broadcasts by their fixed signature,
  and forwards only the raw Remote ID bytes over USB serial, one JSON object per
  line. It does NOT decode them. Decoding happens in Python on the host
  (nodes/remoteid/odid.py), where it is easy to test.

  Drone Wi-Fi. Many drones, toy ones especially and most under 250 g (which don't
  have to send Remote ID), are flown from a phone over the drone's own Wi-Fi
  network, and that network announces itself in beacon frames like any router.
  A beacon whose network name starts the way a drone maker names them (TELLO-,
  Spark-, ANAFI-, WIFI-UFO...) or whose sender address belongs to a drone maker
  (DJI, Parrot) is reported as {"src":"wifi_drone", ..., "match":"<which rule>"}.
  Only the drone's own address and which rule matched are printed: never the
  network name, never anything from phones or other devices, never the content
  of any traffic (the filter only lets beacons through, which carry none).

  Everything else the radio hears (phones, laptops, Wi-Fi networks) is checked
  and dropped inside the radio callback. It is never stored and never printed.

  How the data flows
  ------------------
    Wi-Fi driver task:     beacon frame --> Remote ID? --no--> dropped
    Bluetooth driver task: BLE advert   --> Remote ID? --no--> dropped
                                                       --yes-> copied into a Frame,
                                                               put on a queue
    loop():                takes Frames off the queue and prints them as JSON,
                           prints stats every 10 s, optionally hops Wi-Fi channel.

  The radio callbacks run inside the Wi-Fi and Bluetooth drivers and must be
  quick, so they never touch Serial. All printing happens in loop().

  Serial output: 115200 baud, one JSON object per line, each ending in '\n'
  -----------------------------------------------------------------------
    {"hello":"tessera-rid","fw":"0.1"}                            once, at boot
    {"src":"ble","mac":"60:60:1f:aa:bb:cc","rssi":-67,"ch":0,"hex":"0d01..."}
    {"src":"wifi_drone","mac":"60:60:1f:aa:bb:cc","rssi":-71,"ch":1,"match":"DJI Tello"}
    {"stats":{"ble":12,"wifi":3,"uptime_s":10}}                   every 10 s

    src    "ble" or "wifi"
    mac    transmitter address, lowercase, colon separated
    rssi   received signal strength, dBm
    ch     Wi-Fi channel it was heard on; 0 for Bluetooth
    hex    the Remote ID bytes as lowercase hex, starting at the 0x0D byte:
           [0x0D][message counter][one 25-byte message, or a message pack]
    stats  Remote ID lines sent since boot, per source, and seconds since boot

  Needs: Espressif's official arduino-esp32 core, version 3.x. No other libraries.
  Board settings and flashing steps: see ../README.md.
*/

#include <ctype.h>             // tolower()
#include <string.h>            // strlen(), strcmp()
#include <sdkconfig.h>         // CONFIG_* options the core was built with
#include <soc/soc_caps.h>      // SOC_* facts about the chip, e.g. "has Bluetooth 5"
#include <esp_err.h>           // esp_err_t, esp_err_to_name()
#include <esp_event.h>         // default event loop (the Wi-Fi driver needs one)
#include <esp_netif.h>         // network layer init (the Wi-Fi driver expects it)
#include <esp_timer.h>         // esp_timer_get_time(): microseconds since boot
#include <esp_wifi.h>          // Wi-Fi driver: start, NULL mode, promiscuous receive
#include <BLEDevice.h>         // Bluetooth LE library that ships with the core
#include <BLEScan.h>
#include <BLEAdvertisedDevice.h>

// ============================================================================
// Settings
// ============================================================================

#define FW_VERSION "0.2"

const uint32_t SERIAL_BAUD    = 115200;
const uint32_t STATS_EVERY_MS = 10000;   // how often to print the stats line

// Wi-Fi channels to listen on. Remote ID Wi-Fi beacons are usually on channel 6,
// so the scanner spends half its time there; drone Wi-Fi networks pick their own
// channel, usually 1, 6 or 11, so it also visits 1 and 11. To stay on channel 6
// only (best for Remote ID), use {6}. Channels 1 to 11 work with the default settings.
const uint8_t  WIFI_CHANNELS[] = {6, 1, 6, 11};
const uint32_t WIFI_HOP_MS     = 300;    // time on each channel when hopping

// Bluetooth 5 "long range" adverts.
// Remote ID over Bluetooth 4 uses ordinary ("legacy") adverts. Over Bluetooth 5
// it uses "extended" adverts, usually on the long-range Coded PHY. The ESP32-S3
// radio supports Bluetooth 5, and the core exposes an extended scan
// (BLEScan::setExtScanParams / startExtScan) when the chip has Bluetooth 5
// (SOC_BLE_50_SUPPORTED) and the core uses the Bluedroid Bluetooth stack.
//
// An extended scan also hears legacy adverts, so when it is available we run
// ONLY the extended scan. It has to be one or the other: a Bluetooth controller
// refuses the old scan commands once the new ones have been used.
//
// Set TRY_BLE5_EXTENDED_SCAN to 0 to force the plain legacy scan (Bluetooth 4
// Remote ID only), for example if Bluetooth stays silent on real hardware.
#define TRY_BLE5_EXTENDED_SCAN 1

// (Bluedroid's config flag has an old and a new name; accept either.)
#if TRY_BLE5_EXTENDED_SCAN && defined(SOC_BLE_50_SUPPORTED) && \
    (defined(CONFIG_BLUEDROID_ENABLED) || defined(CONFIG_BT_BLUEDROID_ENABLED))
#define USE_BLE5_EXTENDED_SCAN 1
#else
#define USE_BLE5_EXTENDED_SCAN 0
#endif

// How many received payloads can wait for loop() to print them. If the queue is
// ever full, new payloads are dropped (a drone repeats each message every few
// seconds at most, so a dropped one comes round again).
const int QUEUE_LENGTH = 16;

// ============================================================================
// The Remote ID signature (ASTM F3411)
// ============================================================================

// Bluetooth: an advert is a list of "AD structures", each [length][type][data].
// Remote ID is the one with type 0x16 ("Service Data, 16-bit UUID") and UUID
// 0xFFFA (assigned to ASTM Remote ID; sent little-endian, so FA FF on air).
const uint8_t BLE_AD_SERVICE_DATA_16 = 0x16;
const uint8_t RID_UUID_LO = 0xFA;
const uint8_t RID_UUID_HI = 0xFF;

// Wi-Fi: a beacon frame carries a list of "information elements" (IEs), each
// [id][length][data]. Remote ID is a vendor-specific IE (id 0xDD) whose
// organisation ID (OUI) is FA:0B:BC, the one ASTM F3411 uses.
const uint8_t WIFI_IE_VENDOR = 0xDD;
const uint8_t RID_OUI[3] = {0xFA, 0x0B, 0xBC};

// On both: the Remote ID bytes start with 0x0D (the "app code" on Bluetooth,
// the "OUI type" on Wi-Fi), then a message counter, then the message(s).
const uint8_t RID_APP_CODE = 0x0D;

// Every Remote ID message is 25 bytes, so the shortest valid payload is
// 0x0D + counter + one message. Anything shorter is not Remote ID.
const size_t RID_MIN_BYTES = 1 + 1 + 25;

// Both AD structures and IEs have a one-byte length, so they hold at most 255
// bytes, 3 of which come before the 0x0D (type + UUID, or the OUI).
const size_t RID_MAX_BYTES = 255 - 3;

// ============================================================================
// The queue between the radio callbacks and loop()
// ============================================================================

enum Source : uint8_t { SRC_BLE, SRC_WIFI, SRC_DRONE_WIFI };

// How a drone's own Wi-Fi network gives itself away: the start of its network
// name (as the maker sets it out of the box), or the first half of its address
// (the "OUI", which the IEEE gives each manufacturer). Case doesn't matter.
struct DroneSign { const char *prefix; uint8_t oui[3]; const char *label; };
const DroneSign DRONE_SIGNS[] = {
  {"TELLO-",        {0, 0, 0}, "DJI Tello"},
  {"Spark-",        {0, 0, 0}, "DJI Spark"},
  {"Mavic",         {0, 0, 0}, "DJI Mavic (Wi-Fi mode)"},
  {"Bebop",         {0, 0, 0}, "Parrot Bebop"},
  {"ANAFI-",        {0, 0, 0}, "Parrot Anafi"},
  {"Disco-",        {0, 0, 0}, "Parrot Disco"},
  {"WIFI-UFO",      {0, 0, 0}, "Toy FPV drone"},
  {"WiFi_UFO",      {0, 0, 0}, "Toy FPV drone"},
  {"FPV_WIFI",      {0, 0, 0}, "Toy FPV drone"},
  {"JJRC",          {0, 0, 0}, "JJRC"},
  {"Holy Stone",    {0, 0, 0}, "Holy Stone"},
  {"HolyStone",     {0, 0, 0}, "Holy Stone"},
  {"Potensic",      {0, 0, 0}, "Potensic"},
  {"SNAPTAIN",      {0, 0, 0}, "Snaptain"},
  {"Eachine",       {0, 0, 0}, "Eachine"},
  {"SYMA",          {0, 0, 0}, "Syma"},
  {"HUBSAN",        {0, 0, 0}, "Hubsan"},
  {nullptr, {0x60, 0x60, 0x1F}, "DJI"},
  {nullptr, {0x34, 0xD2, 0x62}, "DJI"},
  {nullptr, {0x48, 0x1C, 0xB9}, "DJI"},
  {nullptr, {0x90, 0x03, 0xB7}, "Parrot"},
  {nullptr, {0xA0, 0x14, 0x3D}, "Parrot"},
  {nullptr, {0x00, 0x12, 0x1C}, "Parrot"},
  {nullptr, {0x00, 0x26, 0x7E}, "Parrot"},
};
const size_t DRONE_SIGN_COUNT = sizeof(DRONE_SIGNS) / sizeof(DRONE_SIGNS[0]);

// One received Remote ID payload, waiting to be printed.
struct Frame {
  uint8_t  src;                  // SRC_BLE or SRC_WIFI
  char     mac[18];              // "aa:bb:cc:dd:ee:ff" plus the closing '\0'
  int8_t   rssi;                 // dBm
  uint8_t  ch;                   // Wi-Fi channel, 0 for Bluetooth
  uint16_t len;                  // how many bytes of data[] are used
  uint8_t  data[RID_MAX_BYTES];  // the payload, starting at the 0x0D byte
};

// A FreeRTOS queue copies each Frame in and out, and is safe to use from
// several tasks at once (here: the Wi-Fi task, the Bluetooth task and loop()).
static QueueHandle_t frameQueue = nullptr;

// Remote ID lines printed since boot. Only loop() touches these.
static uint32_t bleCount  = 0;
static uint32_t wifiCount = 0;

// ============================================================================
// Small helpers
// ============================================================================

// Report a failed setup step. Silent unless Tools > Core Debug Level is raised
// (keep it at "None" in normal use, so the serial port carries only JSON).
static void logIfError(esp_err_t err, const char *what) {
  if (err != ESP_OK) {
    log_e("%s failed: %s", what, esp_err_to_name(err));
  }
}

// Write 6 address bytes as text: "aa:bb:cc:dd:ee:ff".
static void macToText(const uint8_t *b, char *out) {
  snprintf(out, 18, "%02x:%02x:%02x:%02x:%02x:%02x", b[0], b[1], b[2], b[3], b[4], b[5]);
}

// Put one Remote ID payload on the queue for loop() to print.
// Called from the radio callbacks, so it is quick and never waits.
static void queueFrame(uint8_t src, const char *mac, int rssi, uint8_t ch,
                       const uint8_t *payload, size_t len) {
  if (len > RID_MAX_BYTES) return;  // can't happen (one-byte lengths), but be safe

  Frame f;
  f.src = src;
  snprintf(f.mac, sizeof(f.mac), "%s", mac);
  for (char *p = f.mac; *p; p++) *p = (char)tolower((unsigned char)*p);
  f.rssi = (int8_t)rssi;
  f.ch = ch;
  f.len = (uint16_t)len;
  memcpy(f.data, payload, len);

  // Timeout 0: if the queue is full, drop this one instead of stalling the radio.
  xQueueSend(frameQueue, &f, 0);
}

// ============================================================================
// Recognising Remote ID
// ============================================================================

// Bluetooth: walk the AD structures of one advert. If one of them is Remote ID,
// point *payload at its 0x0D byte, set *len to the bytes from there to the end
// of that AD structure, and return true. Otherwise return false.
static bool findBleRid(const uint8_t *adv, size_t advLen,
                       const uint8_t **payload, size_t *len) {
  size_t i = 0;
  while (i < advLen) {
    uint8_t adLen = adv[i];                 // counts the type byte + the data
    if (adLen == 0) break;                  // zero padding: no more structures
    if (i + 1 + adLen > advLen) break;      // runs past the end: malformed, stop
    const uint8_t *ad = &adv[i + 1];        // ad[0] = type, ad[1..] = data

    if (ad[0] == BLE_AD_SERVICE_DATA_16 &&
        adLen >= 3 + RID_MIN_BYTES &&       // type + 2-byte UUID, then the payload
        ad[1] == RID_UUID_LO && ad[2] == RID_UUID_HI &&
        ad[3] == RID_APP_CODE) {
      *payload = &ad[3];
      *len = adLen - 3;
      return true;
    }
    i += 1 + adLen;                         // skip to the next AD structure
  }
  return false;
}

// Wi-Fi: check one management frame. If it is a beacon with a Remote ID vendor
// IE, point *payload at the IE's 0x0D byte, set *len to the bytes from there to
// the end of the IE, and return true. Otherwise return false.
static bool findWifiRid(const uint8_t *frame, int frameLen,
                        const uint8_t **payload, size_t *len) {
  const int HEADER_BYTES = 24;  // 802.11 header: frame control, duration, 3 addresses, sequence
  const int FIXED_BYTES  = 12;  // beacon fixed fields: timestamp 8, interval 2, capabilities 2

  if (frameLen < HEADER_BYTES + FIXED_BYTES) return false;
  // First frame-control byte 0x80 = type "management", subtype 8 "beacon".
  if (frame[0] != 0x80) return false;

  int i = HEADER_BYTES + FIXED_BYTES;       // the IEs start here
  while (i + 2 <= frameLen) {
    uint8_t id = frame[i];
    uint8_t ieLen = frame[i + 1];           // counts the data only, not id/length
    const uint8_t *ie = &frame[i + 2];
    if (i + 2 + ieLen > frameLen) break;    // runs past the end: malformed, stop

    if (id == WIFI_IE_VENDOR &&
        ieLen >= 3 + RID_MIN_BYTES &&       // 3-byte OUI, then the payload
        ie[0] == RID_OUI[0] && ie[1] == RID_OUI[1] && ie[2] == RID_OUI[2] &&
        ie[3] == RID_APP_CODE) {
      *payload = &ie[3];
      *len = ieLen - 3;
      return true;
    }
    i += 2 + ieLen;                         // skip to the next IE
  }
  return false;
}

// ============================================================================
// Wi-Fi: is this beacon a drone's own network? Returns the index of the rule in
// DRONE_SIGNS that matched, or -1. Network-name rules are checked first, so a
// DJI Tello is reported as a Tello and not just "DJI".
static int matchDroneBeacon(const uint8_t *frame, int frameLen) {
  const int HEADER_BYTES = 24, FIXED_BYTES = 12;
  if (frameLen < HEADER_BYTES + FIXED_BYTES || frame[0] != 0x80) return -1;  // beacons only
  const uint8_t *ssid = nullptr;
  uint8_t ssidLen = 0;
  int i = HEADER_BYTES + FIXED_BYTES;
  while (i + 2 <= frameLen) {               // the network name is the IE with id 0
    uint8_t ieLen = frame[i + 1];
    if (i + 2 + ieLen > frameLen) break;
    if (frame[i] == 0) { ssid = &frame[i + 2]; ssidLen = ieLen; break; }
    i += 2 + ieLen;
  }
  for (size_t k = 0; k < DRONE_SIGN_COUNT; k++) {
    const char *p = DRONE_SIGNS[k].prefix;
    if (p == nullptr || ssid == nullptr) continue;
    size_t n = strlen(p);
    if (n > ssidLen) continue;
    bool same = true;
    for (size_t j = 0; j < n && same; j++) same = tolower(ssid[j]) == tolower((unsigned char)p[j]);
    if (same) return (int)k;
  }
  const uint8_t *addr = &frame[10];          // the transmitter, i.e. the drone
  for (size_t k = 0; k < DRONE_SIGN_COUNT; k++) {
    const uint8_t *o = DRONE_SIGNS[k].oui;
    if (DRONE_SIGNS[k].prefix == nullptr && addr[0] == o[0] && addr[1] == o[1] && addr[2] == o[2]) return (int)k;
  }
  return -1;
}

// ============================================================================
// Wi-Fi: promiscuous (listen-only) receive
// ============================================================================

// Called by the Wi-Fi driver, in its own task, for every management frame it
// receives on the current channel (the filter set in startWifiSniffer() hides
// data and control frames). Must be quick: no printing here.
static void onWifiPacket(void *buf, wifi_promiscuous_pkt_type_t type) {
  if (type != WIFI_PKT_MGMT) return;

  const wifi_promiscuous_pkt_t *pkt = (const wifi_promiscuous_pkt_t *)buf;
  const uint8_t *frame = pkt->payload;               // starts at the 802.11 header
  int frameLen = (int)pkt->rx_ctrl.sig_len - 4;      // sig_len includes the 4-byte checksum (FCS)

  const uint8_t *payload;
  size_t len;
  char mac[18];
  if (findWifiRid(frame, frameLen, &payload, &len)) {
    macToText(&frame[10], mac);                      // bytes 10-15 = addr2, the transmitter
    queueFrame(SRC_WIFI, mac, pkt->rx_ctrl.rssi, pkt->rx_ctrl.channel, payload, len);
    return;
  }
  int sign = matchDroneBeacon(frame, frameLen);
  if (sign < 0) return;                              // not a drone: dropped
  uint8_t which = (uint8_t)sign;                     // only the rule's number goes on the queue
  macToText(&frame[10], mac);
  queueFrame(SRC_DRONE_WIFI, mac, pkt->rx_ctrl.rssi, pkt->rx_ctrl.channel, &which, 1);
}

// Start Wi-Fi in listen-only mode. Same start-up as Espressif's own
// "simple_sniffer" example: WIFI_MODE_NULL means no station and no access
// point, so the chip never connects, never scans and never sends probe
// requests. Promiscuous mode just hands us what the radio hears.
static void startWifiSniffer() {
  // The Wi-Fi driver expects the network layer and the default event loop to
  // exist, even though we never create a network interface.
  logIfError(esp_netif_init(), "esp_netif_init");
  esp_err_t err = esp_event_loop_create_default();
  if (err != ESP_ERR_INVALID_STATE) {               // INVALID_STATE = it already exists, fine
    logIfError(err, "esp_event_loop_create_default");
  }

  wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
  logIfError(esp_wifi_init(&cfg), "esp_wifi_init");
  logIfError(esp_wifi_set_storage(WIFI_STORAGE_RAM), "esp_wifi_set_storage");  // never write Wi-Fi settings to flash
  logIfError(esp_wifi_set_mode(WIFI_MODE_NULL), "esp_wifi_set_mode");          // radio on, no network role
  logIfError(esp_wifi_start(), "esp_wifi_start");

  wifi_promiscuous_filter_t filter = {};
  filter.filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT;  // management frames only (beacons are management)
  logIfError(esp_wifi_set_promiscuous_filter(&filter), "esp_wifi_set_promiscuous_filter");
  logIfError(esp_wifi_set_promiscuous_rx_cb(&onWifiPacket), "esp_wifi_set_promiscuous_rx_cb");
  logIfError(esp_wifi_set_promiscuous(true), "esp_wifi_set_promiscuous");
  logIfError(esp_wifi_set_channel(WIFI_CHANNELS[0], WIFI_SECOND_CHAN_NONE), "esp_wifi_set_channel");
}

// If WIFI_CHANNELS lists more than one channel, move to the next one every
// WIFI_HOP_MS. Changing channel only retunes the receiver; nothing is sent.
static void hopWifiChannelIfDue() {
  const size_t count = sizeof(WIFI_CHANNELS) / sizeof(WIFI_CHANNELS[0]);
  if (count < 2) return;                             // one channel: just stay on it

  static size_t index = 0;
  static uint32_t lastHopMs = 0;
  uint32_t now = millis();
  if (now - lastHopMs < WIFI_HOP_MS) return;
  lastHopMs = now;
  index = (index + 1) % count;
  esp_wifi_set_channel(WIFI_CHANNELS[index], WIFI_SECOND_CHAN_NONE);
}

// ============================================================================
// Bluetooth LE: passive scan
// ============================================================================
// The Bluetooth stack calls onResult() from its own task for every advert it
// hears. We look for the Remote ID AD structure and drop everything else.

#if USE_BLE5_EXTENDED_SCAN

// Extended scan: one callback for both legacy (Bluetooth 4) and extended
// (Bluetooth 5) adverts. `report` is the raw report from the Bluetooth stack.
class RidBleListener : public BLEExtAdvertisingCallbacks {
  void onResult(esp_ble_gap_ext_adv_report_t report) {
    // A long extended advert can arrive split across several reports. We only
    // take reports that hold a whole advert; a split one is dropped.
    if (report.data_status != ESP_BLE_GAP_EXT_ADV_DATA_COMPLETE) return;

    const uint8_t *payload;
    size_t len;
    if (!findBleRid(report.adv_data, report.adv_data_len, &payload, &len)) return;  // not Remote ID

    char mac[18];
    macToText(report.addr, mac);
    queueFrame(SRC_BLE, mac, report.rssi, 0, payload, len);
  }
};

#else

// Legacy scan: Bluetooth 4 adverts only.
class RidBleListener : public BLEAdvertisedDeviceCallbacks {
  void onResult(BLEAdvertisedDevice device) {
    const uint8_t *payload;
    size_t len;
    if (!findBleRid(device.getPayload(), device.getPayloadLength(), &payload, &len)) return;  // not Remote ID

    queueFrame(SRC_BLE, device.getAddress().toString().c_str(), device.getRSSI(), 0, payload, len);
  }
};

#endif

static RidBleListener bleListener;

// Start a passive, never-ending Bluetooth scan. Passive means the scanner only
// listens: it never sends a "scan request" to ask a device for more data.
static void startBleScan() {
  BLEDevice::init("");  // start the Bluetooth stack (it does not advertise unless told to)
  BLEScan *scan = BLEDevice::getScan();

#if USE_BLE5_EXTENDED_SCAN
  // Scan both the normal 1M PHY (legacy adverts + most extended ones) and the
  // long-range Coded PHY. Interval and window are in units of 0.625 ms: listen
  // 25 ms out of every 50 ms on each, leaving radio time for Wi-Fi.
  static esp_ble_ext_scan_params_t params = {};       // static: stays valid after this function returns
  params.own_addr_type  = BLE_ADDR_TYPE_PUBLIC;       // only matters for active scans; we never send
  params.filter_policy  = BLE_SCAN_FILTER_ALLOW_ALL;  // hear every advertiser, then filter ourselves
  params.scan_duplicate = BLE_SCAN_DUPLICATE_DISABLE; // report every advert, not just the first per device
  params.cfg_mask = ESP_BLE_GAP_EXT_SCAN_CFG_UNCODE_MASK | ESP_BLE_GAP_EXT_SCAN_CFG_CODE_MASK;
  params.uncoded_cfg.scan_type     = BLE_SCAN_TYPE_PASSIVE;
  params.uncoded_cfg.scan_interval = 80;              // 80 x 0.625 ms = 50 ms
  params.uncoded_cfg.scan_window   = 40;              // 40 x 0.625 ms = 25 ms
  params.coded_cfg = params.uncoded_cfg;              // same settings on the Coded PHY

  scan->setExtendedScanCallback(&bleListener);
  scan->setExtScanParams(&params);
  delay(1000);              // let the stack apply the settings (as in the core's BLE5 scan example)
  scan->startExtScan(0, 0); // duration 0 = scan until stopped; period 0 = no repeat schedule
#else
  scan->setAdvertisedDeviceCallbacks(&bleListener, true);  // true = report every advert, keep no list
  scan->setActiveScan(false);                              // passive: never send scan requests
  scan->setInterval(100);                                  // ms
  scan->setWindow(80);                                     // ms: listen 80 of every 100, leave time for Wi-Fi
  scan->start(0, nullptr, false);                          // 0 = scan forever, in the background
#endif
}

// ============================================================================
// Printing (only ever called from loop())
// ============================================================================

// A drone's network beacons about ten times a second; one line a second per drone
// is plenty. Remembers the last few drones it printed.
static bool droneSeenRecently(const char *mac) {
  static char macs[8][18];
  static uint32_t when[8];
  static uint8_t next = 0;
  uint32_t now = millis();
  for (int k = 0; k < 8; k++) {
    if (strcmp(macs[k], mac) == 0) {
      if (now - when[k] < 1000) return true;
      when[k] = now;
      return false;
    }
  }
  snprintf(macs[next], sizeof(macs[next]), "%s", mac);
  when[next] = now;
  next = (next + 1) % 8;
  return false;
}

static uint32_t droneCount = 0;

static void printFrame(const Frame &f) {
  static const char HEX_DIGITS[] = "0123456789abcdef";
  if (f.src == SRC_DRONE_WIFI) {
    if (f.len != 1 || f.data[0] >= DRONE_SIGN_COUNT || droneSeenRecently(f.mac)) return;
    Serial.printf("{\"src\":\"wifi_drone\",\"mac\":\"%s\",\"rssi\":%d,\"ch\":%u,\"match\":\"%s\"}\n",
                  f.mac, (int)f.rssi, (unsigned)f.ch, DRONE_SIGNS[f.data[0]].label);
    droneCount++;
    return;
  }
  // Longest line: about 70 characters of fields + 2 hex digits per byte + 3.
  static char line[96 + 2 * RID_MAX_BYTES];

  int n = snprintf(line, sizeof(line),
                   "{\"src\":\"%s\",\"mac\":\"%s\",\"rssi\":%d,\"ch\":%u,\"hex\":\"",
                   f.src == SRC_BLE ? "ble" : "wifi", f.mac, (int)f.rssi, (unsigned)f.ch);
  for (uint16_t i = 0; i < f.len; i++) {
    line[n++] = HEX_DIGITS[f.data[i] >> 4];
    line[n++] = HEX_DIGITS[f.data[i] & 0x0F];
  }
  line[n++] = '"';
  line[n++] = '}';
  line[n++] = '\n';  // '\n' only (println would send "\r\n")
  Serial.write((const uint8_t *)line, n);

  if (f.src == SRC_BLE) bleCount++;
  else wifiCount++;
}

static void printStatsIfDue() {
  static uint32_t lastStatsMs = 0;
  uint32_t now = millis();
  if (now - lastStatsMs < STATS_EVERY_MS) return;
  lastStatsMs = now;

  // esp_timer_get_time() counts microseconds in 64 bits, so unlike millis() it
  // does not wrap around after 49 days.
  unsigned long uptimeS = (unsigned long)(esp_timer_get_time() / 1000000);
  Serial.printf("{\"stats\":{\"ble\":%lu,\"wifi\":%lu,\"wifi_drone\":%lu,\"uptime_s\":%lu}}\n",
                (unsigned long)bleCount, (unsigned long)wifiCount, (unsigned long)droneCount, uptimeS);
}

// ============================================================================
// Arduino entry points
// ============================================================================

void setup() {
  Serial.begin(SERIAL_BAUD);  // native USB ignores the baud rate, but set it anyway

  // Give the host up to 3 s to open the port, so it sees the hello line.
  uint32_t start = millis();
  while (!Serial && millis() - start < 3000) delay(10);

  Serial.print("{\"hello\":\"tessera-rid\",\"fw\":\"" FW_VERSION "\"}\n");

  // The queue must exist before any radio callback can run.
  frameQueue = xQueueCreate(QUEUE_LENGTH, sizeof(Frame));
  if (frameQueue == nullptr) {
    log_e("not enough memory for the frame queue");
    while (true) delay(1000);  // nothing useful we can do; stay idle
  }

  startWifiSniffer();
  startBleScan();
}

void loop() {
  // Wait up to 10 ms for a received payload, print it, then do the timed jobs.
  Frame f;
  if (xQueueReceive(frameQueue, &f, pdMS_TO_TICKS(10)) == pdTRUE) {
    printFrame(f);
  }
  hopWifiChannelIfDue();
  printStatsIfDue();
}
