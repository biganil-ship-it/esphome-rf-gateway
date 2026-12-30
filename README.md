# ESPHome RF Gateway for Home Assistant

A wired 433 MHz RF transmitter and learner for Home Assistant. It controls RF ceiling fans, LED controllers and other fixed-code RF remotes. It was built to replace a Broadlink RM4 Pro that kept dropping off Wi-Fi.

- **Wired.** One Ethernet cable gives it power (PoE) and network. There's no Wi-Fi to drop, though Wi-Fi is configured as an automatic fallback.
- **Knows nothing about your devices.** The board only plays and hears pulse timings. Every code lives in Home Assistant, so a new remote never needs new firmware.
- **Learning on the dashboard.** You type a device and button name, press the remote a few times, and tap Save. You can test, rename or delete saved codes from drop-downs on the same page, with no pop-ups.
- **Tells you when a command didn't go out.** Every send is logged. Commands that couldn't be sent, and a gateway that goes offline, raise alerts.

It has run every ceiling fan and the kitchen lights in my house since December 2026.

## Hardware

| Part | Notes |
|---|---|
| Waveshare ESP32-S3-ETH, with its PoE module | ESP32-S3R8, 16 MB flash, W5500 Ethernet, 802.3af PoE |
| CC1101 433 MHz module with an SMA antenna | Tested with an E07-M1101D-style board marked "433M V2.0" |
| 8 female-to-female jumper wires | |
| Small ABS project box | About 100 x 68 x 50 mm, with holes for Ethernet, USB-C and the antenna, plus a few vent holes |
| A PoE switch port | Or USB-C power for the bench |

### Wiring

Power the radio **only from 3V3**. VBUS and VSYS carry about 5 V and will destroy it. Screw the antenna on before you power up.

| CC1101 pin | Signal | ESP32-S3-ETH pin | Position along the edge, from the USB-C end |
|---|---|---|---|
| 1 | GND | GND | 8th |
| 2 | VCC | 3V3 | 5th |
| 3 | GDO0 (transmit) | GPIO1 | 16th |
| 4 | CSN | GPIO18 | 10th |
| 5 | SCK | GPIO15 | 12th |
| 6 | MOSI | GPIO16 | 9th |
| 7 | MISO | GPIO17 | 7th |
| 8 | GDO2 (receive) | GPIO2 | 15th |

GPIO9 to GPIO14 are used by the Ethernet chip, so don't use them. Radio pin 1 is the square pad. Once it tests OK, a dab of hot glue at the base of each plug keeps the wires from slipping.

## How it works

```
Dashboard / automations
        │  script.rf_send(device, command)
        ▼
Home Assistant ── rf_codes.py looks up the code in /config/rf/rf_codes.json
        │  esphome.rf_gateway_send_raw(timings, repeats, gap_us, frequency_mhz)
        ▼
RF Gateway (ESPHome) ── tunes the CC1101, plays the timings, returns to listening
```

**Learning** turns the board's Learn Mode on and runs in three steps:

1. It listens for 6 seconds without you pressing anything, to note background signals (neighbours' weather sensors and so on).
2. You press the button a few times, about a second apart. The button is the signal that is heard 3 times within 10 seconds and wasn't in the background.
3. Save, Try again or Cancel appear on the dashboard. Nothing is stored until you tap Save.

The codes file is written atomically, keeps a `.bak` copy, and is locked against two changes at once. Codes marked `"protected": true` can be re-learned but not renamed or deleted, so the codes your automations depend on can't be removed by accident.

## Install

1. **Board.** In the ESPHome Device Builder, create a device from `esphome/rf-gateway.yaml`, add the three secrets in `esphome/secrets.example.yaml`, and install it over USB-C the first time. After that, updates go over the network. Then add the device in Home Assistant.
2. **Allow actions.** In Settings > Devices & services > ESPHome > RF Gateway > Configure, turn on *Allow the device to perform Home Assistant actions*. Learning needs this to send its captures.
3. **Code helper.** Copy `homeassistant/rf/rf_codes.py` to `/config/rf/`. To start with an empty store, create `/config/rf/rf_codes.json` containing `{}`. `rf_codes.example.json` shows the format.
4. **Package.** Enable packages in `configuration.yaml` if you haven't already:
   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```
   Then copy both files from `homeassistant/packages/` into your `packages` folder and restart Home Assistant.
5. **Automations.** Add the four files in `homeassistant/automations/`. In the two alert automations, change `notify.notify` to your phone.
6. **Dashboard.** Paste `homeassistant/dashboard/rf-gateway-view.yaml` as a view, then replace the example fan and light with your own. The status chips need [Mushroom](https://github.com/piitaya/lovelace-mushroom).

To send from your own scripts:

```yaml
- action: script.rf_send
  data:
    device: family_room_fan
    command: fan_speed_2
```

## Command-line helper

```
python3 /config/rf/rf_codes.py list
python3 /config/rf/rf_codes.py get DEVICE BUTTON
python3 /config/rf/rf_codes.py save DEVICE BUTTON FREQ_MHZ GAP_US TIMINGS [replace]
python3 /config/rf/rf_codes.py rename DEVICE BUTTON NEW_DEVICE NEW_BUTTON
python3 /config/rf/rf_codes.py delete DEVICE BUTTON
```

Names may contain lowercase letters, digits and underscores only. Timings are in microseconds: positive is carrier on, negative is carrier off. The helper uses the Python standard library only.

## Limits

- **433 MHz.** The CC1101 also covers 300–348 and 779–928 MHz, and the board refuses anything else. A 433 radio board and antenna will have short range on other bands.
- **Fixed-code remotes only.** Rolling-code remotes such as garage doors and car fobs change on every press and can't be copied.
- **One-way.** The alerts know whether the gateway sent a command, not whether the device received it.
- **Toggle codes.** Many fan lights use a single toggle code. Send those once, without blind retries. If a toggle follows a speed command, wait about 3 seconds first, or some receivers ignore it.

## Credits

The board and pin choices follow [forlornlawngnome/ha_rf_generic_network](https://github.com/forlornlawngnome/ha_rf_generic_network). Built with [ESPHome](https://esphome.io) and [Home Assistant](https://www.home-assistant.io).

## License

MIT. See [LICENSE](LICENSE).
