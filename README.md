# Omshare — Unified AirDrop & Quick Share for Omarchy

Send and receive files and links natively with nearby **Android**, **Windows**, **iPhone**, **iPad**, and **Mac** devices from a single bar widget and radar in [Omarchy Linux](https://omarchy.org) — no third-party app required on the phone.

![Omshare preview](preview.png)

> **Built upon Omdrop:** Omshare is built directly on top of **[Omdrop (`netmojo-systems/omdrop-plugin`)](https://github.com/netmojo-systems/omdrop-plugin)** by Brent Kearney, preserving its keyboard-driven Quickshell panel, animated peer radar, and Apple AirDrop stack while unifying it with native Android & Windows **Quick Share** via [`quickshare-cli`](https://github.com/amitpadhan525/quickshare-cli) / [`open-quickshare`](https://github.com/ignotusbucius/open-quickshare).

---

## Highlights

- **One switch, both ecosystems:** Opening a receive window (`1m` to `1h`, `One file, then off`, or `Until I turn it off`) makes your computer discoverable simultaneously in **Android/Windows Quick Share** (over Bluetooth LE + Wi-Fi LAN) and **Apple AirDrop** (over `awdl0`).
- **Works on any PC or Mac:**
  - **Quick Share (Android & Windows)** works on **any** Linux PC or Mac with Bluetooth and Wi-Fi.
  - **AirDrop (iPhone, iPad & Mac)** activates automatically alongside Quick Share whenever an AWDL radio backend (`omdrop-awdl`, `omdrop-bcm4360`, or `omdrop-owl`) is installed.
- **Unified Radar & Peer List:** Discovers nearby Android, Windows, and Apple devices together, tags each peer with its protocol (`Quick Share` or `AirDrop`), and routes outbound transfers automatically.
- **Unified Received Drawer & Bidirectional Clipboard:**
  - **Send clipboard in 1 click:** Click the clipboard icon (`󰅌`) on any nearby Apple, Android, or Windows peer (or press `C` while focused, or run `omshare send --clipboard --to <peer>`) to send copied **text**, **URLs**, **screenshots/images**, or **copied files** directly.
  - **Receive straight into clipboard:** Incoming text, web links, and images from Quick Share or AirDrop are automatically copied to the Wayland clipboard (`wl-copy`) alongside shared download directory, **Ask to receive** consent prompt, and safe URL handling.
- **Multilingual & Theme-native:** Ships live Omarchy translations (`en`, `pt-BR`), follows Omarchy themes and `reduceMotion`, and enforces strict `Text.PlainText` UI safety on all untrusted peer names and filenames.

---

## Install

```bash
omarchy plugin add https://github.com/lucasvllima/omshare.git --enable
```

Click the Omshare drop icon on the right side of the bar and press **Install sharing backends** (or run `~/.config/omarchy/plugins/io.github.lucasvllima.omshare/bin/omshare setup`) to build/configure `quickshare-cli` and, on supported Wi-Fi hardware, the AirDrop radio backend.

---

## Supported Backends & Hardware

| Protocol | Target Devices | Backend Used | Hardware Requirement |
| :--- | :--- | :--- | :--- |
| **Quick Share** | Android phones/tablets, Chromebooks, Windows 10/11 | [`quickshare-cli`](https://github.com/amitpadhan525/quickshare-cli) (`open-quickshare`) | Any Linux PC or Mac with BlueZ (Bluetooth LE) and Wi-Fi |
| **AirDrop** | iPhone, iPad, Mac (Everyone & Contacts Only) | [`omdrop-awdl`](https://github.com/netmojo-systems/omdrop-awdl) / [`omdrop-bcm4360`](https://github.com/bydash-xyz/omdrop-bcm4360) / [`Owly`](https://github.com/t4t5/owly) | Apple Silicon Macs (`brcmfmac` AWDL), Intel Macs (BCM4360), or Owly-compatible PC Wi-Fi cards |

### Firewall (UFW)

If UFW is enabled with a default-drop incoming policy, Omshare checks and offers to add the required rules:

- **Quick Share (Wi-Fi LAN):** `sudo ufw allow 45333/tcp comment "Omshare Quick Share receiver"`
- **AirDrop (`awdl0` link-local IPv6):** `sudo ufw allow in on awdl0 from fe80::/10 to fe80::/10 port 8771 proto tcp comment "Omdrop AirDrop receiver"`

### Troubleshooting: sending to an Android phone fails, then works

Android advertises Quick Share over Bluetooth LE from a **resolvable private address** and
rotates it every few minutes. Discovery reads one address, the dial reaches it after it has
already changed, and the send dies before the phone ever shows a prompt:

```
couldn't establish a live L2CAP channel to 30:07:D8:3A:2E:98
Z Fold7 de Lucas is no longer advertising over BLE
```

Omshare retries that dial up to three times, which clears it in practice. The retry is
deliberately narrow: it fires only while nothing has reached the phone's screen, and never
after the prompt appeared, after bytes moved, or after the transfer was declined — asking twice
for one send is worse than failing.

Two things make it reliable rather than merely likely:

- **Put both devices on the same Wi-Fi.** Discovery then finds the phone as `[Wi-Fi]` with a
  stable `ip:port` target instead of `[BLE/L2CAP]`, and there is no address to lose.
- **Keep the Quick Share screen in the foreground** on the phone while sending. Android stops
  advertising as visible when it goes to the background.

Check which transport is in play with `omshare peers` — the `transport` column reads `Wi-Fi`
or `BLE/L2CAP`.

---

### Troubleshooting: Quick Share works but no AirDrop devices appear

AirDrop is carried entirely over the IPv6 **link-local** address of `awdl0` — it is the only
address an AirDrop transfer is sent from or delivered to. If `awdl0` has no link-local address,
`omshare status` reports **Quick Share** only and no Apple device ever shows up in the radar,
even with correct hardware, a loaded driver and live firmware:

```bash
ip -6 addr show dev awdl0 scope link     # must print an inet6 fe80::… line
omshare doctor                           # names the blocker if there is one
```

The usual cause is **NetworkManager still managing `awdl0`**, which gives it a randomised MAC and
no link-local. The driver package ships the fix as a vendor snippet
(`/usr/lib/NetworkManager/conf.d/99-awdl-unmanaged.conf`), but that is not enough on its own:
NetworkManager merges `conf.d` **per key**, reads `/etc` after `/usr/lib`, and a plain
`unmanaged-devices=` line in *any* `/etc` snippet **replaces** the vendor list instead of adding
to it. One unrelated file keeping its own interface unmanaged is therefore enough to silently drop
`awdl0` — and `nmcli general reload conf` cannot bring it back, because the setting was never in
force to reload. Check what is actually in effect with:

```bash
NetworkManager --print-config | grep -A2 '\[keyfile\]'
nmcli -g GENERAL.STATE device show awdl0   # "(unmanaged)" is what you want
```

`omshare setup` repairs this by writing `/etc/NetworkManager/conf.d/zz-omshare-awdl-unmanaged.conf`,
which is read after every other snippet and **appends** `awdl0` with `+=`:

```ini
[keyfile]
unmanaged-devices+=interface-name:awdl0
```

---

## Command-Line Usage

`bin/omshare` drives everything the bar panel does and can also be used directly from a terminal:

```bash
omshare on 10m                     # Become visible for 10 minutes (AirDrop + Quick Share)
omshare on once                    # Close automatically after receiving one file
omshare off                        # Close window and stop receivers
omshare status                     # Show active protocols and remaining time
omshare peers                      # Discover nearby Apple, Android, and Windows peers
omshare send --pick --to qs:ab9z   # Send files to a Quick Share device
omshare send -c --to qs:ab9z       # Send current clipboard (text/URL/image/files) to Quick Share
omshare send -c --to aa:bb:cc      # Send current clipboard (URL/text/image/files) to AirDrop
omshare clipboard-info             # Show what is currently in the Wayland clipboard
omshare send --pick --to aa:bb:cc  # Send files to an AirDrop device
omshare received                   # List recent received files and links
omshare receive-mode ask           # Prompt Accept/Decline before saving incoming files
omshare name "My Omarchy"          # Set the name shown in AirDrop and Quick Share
omshare doctor                     # Check backend and firewall readiness
```

---

## Remove

To stop active receivers, remove optional services/firewall rules, and uninstall the plugin:

```bash
~/.config/omarchy/plugins/io.github.lucasvllima.omshare/bin/omshare off
systemctl --user disable --now omshare-quickshare.service 2>/dev/null || true
rm -f ~/.config/systemd/user/omshare-quickshare.service ~/.local/bin/omshare
sudo ufw delete allow 45333/tcp 2>/dev/null || true
omarchy plugin remove io.github.lucasvllima.omshare
```

If you also installed the optional backends and wish to remove them:

```bash
rm -f ~/.local/bin/quickshare
sudo pacman -R brcmfmac-awdl-dkms 2>/dev/null || true
rm -rf ~/.config/omshare ~/.local/state/omshare
```

---

## Tests

All tests run completely offline without touching systemd or live Wi-Fi/Bluetooth radios:

```bash
python3 -m unittest discover -s tests -v
omarchy plugin validate .
```

---

## Credits & Acknowledgements

Omshare stands on the shoulders of awesome open-source engineering:

- **[Omdrop (`netmojo-systems/omdrop-plugin`)](https://github.com/netmojo-systems/omdrop-plugin)** and **[`omdrop-awdl`](https://github.com/netmojo-systems/omdrop-awdl)** by **Brent Kearney** — the foundation of this plugin's Quickshell panel, animated radar (`Radar.qml`), icon (`OmdropIcon.qml`), and Apple AirDrop implementation for Omarchy Linux.
- **[`quickshare-cli`](https://github.com/amitpadhan525/quickshare-cli)** by **Amit Padhan** and **[`open-quickshare`](https://github.com/ignotusbucius/open-quickshare)** (`rqs_lib`, built upon Martichou's `rquickshare` and Martin Alderson's `ble-receiver`) — the Rust implementation of Google's Quick Share / Nearby Connections protocol on Linux.

"AirDrop" is a trademark of Apple Inc. "Quick Share" and "Android" are trademarks of Google LLC. Omshare is an independent community project and is not affiliated with or endorsed by Apple or Google.

## License

MIT — see [LICENSE](LICENSE).
