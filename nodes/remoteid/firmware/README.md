# Remote ID scanner firmware (ESP32-S3)

`tessera_rid/tessera_rid.ino` turns an ESP32-S3 board into a receive-only drone Remote ID
scanner. Drones in the US must broadcast Remote ID (FAA rule, ASTM F3411 format) so that
anyone nearby, phones included, can receive it. The board listens for those broadcasts
over Bluetooth LE and Wi-Fi beacons. It sends the raw Remote ID bytes to the computer over
USB, one JSON line each. It does no decoding. The host does that in Python
(`nodes/remoteid/odid.py` and `nodes/remoteid/bridge.py`).

The only dependency is Espressif's official Arduino core, "esp32 by Espressif Systems",
version 3.x (github.com/espressif/arduino-esp32). It needs no other libraries. Under the
project rule on third-party installs, get the core approved before you install it.

## Board settings

| Setting (Arduino IDE, Tools menu) | Value |
|---|---|
| Board | ESP32S3 Dev Module |
| USB CDC On Boot | Enabled |
| USB Mode | Hardware CDC and JTAG |
| Partition Scheme | Huge APP (3MB No OTA/1MB SPIFFS) |
| Core Debug Level | None |
| Everything else | leave the default |

- **USB CDC On Boot: Enabled** makes the program's serial output come out of the chip's
  own USB port. Some boards have two USB ports, like the ESP32-S3-DevKitC-1. On those,
  plug into the one labelled **USB**, not **UART**.
- **Huge APP**: Bluetooth plus Wi-Fi make a large program, and the default partition
  may be too small for it. If the compile says "Sketch too big", this setting is the fix.
- **Core Debug Level: None** keeps the serial port to JSON only. If something won't
  start, raise it to "Error" to see what failed. Put it back to None afterwards.

## Flash with the Arduino IDE (2.x)

1. Settings > Additional boards manager URLs: add
   `https://espressif.github.io/arduino-esp32/package_esp32_index.json`
2. Boards Manager: search "esp32", install **esp32 by Espressif Systems**, version 3.x.
3. File > Open: `nodes/remoteid/firmware/tessera_rid/tessera_rid.ino`. The folder name
   has to match the sketch name, so keep the folder as it is.
4. Pick the board settings above, then the port (on a Mac it looks like
   `/dev/cu.usbmodem1101`).
5. Click Upload. If it can't connect, hold **BOOT**, tap **RST**, let go of BOOT, and
   upload again. Tap RST once the upload finishes.
6. Tools > Serial Monitor, 115200 baud. The `hello` line comes first, and then a
   `stats` line every 10 seconds.

Close the Serial Monitor before you run the Python bridge, because only one program can
have the port open at a time.

## Flash with arduino-cli

```
URL=https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli core update-index --additional-urls $URL
arduino-cli core install esp32:esp32 --additional-urls $URL

FQBN=esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,PartitionScheme=huge_app
arduino-cli board list                                   # find the port
arduino-cli compile --fqbn $FQBN nodes/remoteid/firmware/tessera_rid
arduino-cli upload  --fqbn $FQBN -p /dev/cu.usbmodem1101 nodes/remoteid/firmware/tessera_rid
arduino-cli monitor -p /dev/cu.usbmodem1101 -c baudrate=115200
```

If `compile` rejects an option name in the FQBN, run
`arduino-cli board details -b esp32:esp32:esp32s3`. It lists the exact menu keys your
core version uses.

## What the serial output looks like

The port runs at 115200 baud and sends one JSON object per line, each ending in `\n`:

```
{"hello":"tessera-rid","fw":"0.2"}
{"src":"ble","mac":"60:60:1f:aa:bb:cc","rssi":-67,"ch":0,"hex":"0d0102125445535453455249414c30303030303030303031000000"}
{"src":"wifi","mac":"60:60:1f:aa:bb:cd","rssi":-71,"ch":6,"hex":"0d05f2190102125445535453455249414c30303030303030303031000000"}
{"src":"wifi_drone","mac":"60:60:1f:aa:bb:ce","rssi":-74,"ch":1,"match":"DJI Tello"}
{"stats":{"ble":1,"wifi":1,"wifi_drone":1,"uptime_s":10}}
```

| Field | Meaning |
|---|---|
| `hello` | Sent once at boot, with the firmware version in `fw`. |
| `src` | `"ble"` or `"wifi"`: which radio heard the Remote ID. `"wifi_drone"`: a beacon from a drone's own Wi-Fi network (see below). |
| `mac` | The transmitter's address, lowercase and colon separated. |
| `rssi` | Signal strength in dBm (closer to 0 is stronger). |
| `ch` | The Wi-Fi channel it was heard on. Always 0 for Bluetooth. |
| `hex` | The Remote ID bytes, untouched, starting at the `0x0D` byte: `[0x0D][message counter][one 25-byte message, or a message pack]`. |
| `match` | `wifi_drone` lines only: which rule in `DRONE_SIGNS` recognised the drone, such as `"DJI Tello"` or `"Parrot"`. The network name itself is never printed. |
| `stats` | Sent every 10 s. Counts the lines sent since boot, per source, and gives the seconds since boot. |

The two example `hex` values above are made up. Both carry the same Basic ID message
(serial number `TESTSERIAL0000000001`, multirotor). The Bluetooth one carries it as a
single message after `0d01`. The Wi-Fi one wraps it in a message pack: `f2` is the pack
header, `19` gives the message size (25 bytes) and `01` says it holds one message.

Some lines are not JSON, for example the chip's own boot messages right after a reset.
Skip those lines. If the host opens the port after the board has booted, it misses the
`hello` line. Press RST to see it again.

## Settings in the sketch

- `WIFI_CHANNELS`: the Wi-Fi channels to listen on, `WIFI_HOP_MS` on each in turn. The
  default `{6, 1, 6, 11}` spends half its time on channel 6, where Remote ID beacons
  usually are, and the rest on 1 and 11, where drone Wi-Fi networks usually are. `{6}`
  stays on channel 6 only, which is best for Remote ID alone.
- `DRONE_SIGNS`: how a drone's own Wi-Fi network is recognised: the start of the network
  name each maker uses out of the box (`TELLO-`, `Spark-`, `ANAFI-`, `WIFI-UFO`...), or
  the maker's part of the address (DJI and Parrot). Add a line to recognise another make.
  A drone whose owner renamed its network is only caught by the address rule. The same
  drone is printed at most once a second.
- `TRY_BLE5_EXTENDED_SCAN`: when this is 1 and the core supports it, the board runs a
  Bluetooth 5 extended scan, which also hears the ordinary Bluetooth 4 adverts. Set it to
  0 to fall back to the plain Bluetooth 4 scan.

## What it never does

- **It never transmits.** Wi-Fi runs in "NULL" mode with no station and no access point,
  so it never connects to a network, never scans and never sends probe requests. It never
  sends a raw frame either. The Bluetooth scan is passive: it never sends scan requests
  and never advertises.
- **It never keeps or prints anything that isn't Remote ID or a drone's own network.**
  Every Bluetooth advert and Wi-Fi beacon is checked inside the radio callback against
  the Remote ID signature and the drone rules in `DRONE_SIGNS`. For a drone network it
  prints only the drone's address and which rule matched. Phone and laptop addresses,
  every Wi-Fi network name (drones' included) and every other advert are dropped right
  there, on the chip. Only beacons get through the filter, and beacons carry no traffic.
- **It never decodes or changes the Remote ID bytes.** It forwards them exactly as
  received, and the host does the decoding.
- **It never writes to flash.** Wi-Fi settings live in RAM only.
- **It never joins the internet.** Its only output is the USB cable.

To test it you need a real drone that is broadcasting Remote ID nearby. This project
never creates test broadcasts. Fake signals exist only as software-injected data on the
Python side.

## Known limits

- It reads Wi-Fi **beacons** only. Remote ID can also go out over Wi-Fi NaN (Neighbor
  Awareness Networking), which this scanner doesn't read.
- A very large Bluetooth 5 message pack can arrive split across several reports. The
  scanner drops split reports instead of joining them back together. Typical packs fit
  in one report.
- Wi-Fi and Bluetooth share one radio, so each one listens part of the time. Drones
  repeat each message every few seconds at most (location about once a second), so
  missing a few copies is fine.
