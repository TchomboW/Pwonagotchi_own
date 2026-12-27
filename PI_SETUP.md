# Raspberry Pi Zero 2 W — Setup & Test Guide

A practical, staged guide to installing and verifying Pwonagotchi_own on a
Pi Zero 2 W, pulling directly from this repo. It covers the real gotchas of
this hardware: 512 MB RAM at build time, the onboard Wi-Fi chip's lack of
monitor mode, and injection-capable USB adapters.

> ⚠️ **Legal / safety.** The Wi-Fi capture and deauth features are only lawful
> against a network **you own or have written permission to test**. Keep
> `wifi.deauth.enabled: false` in `config.json` unless you are actively testing
> reconnection on your **own** access point. Do not point this at anyone else's
> network. You are responsible for how you use it.

---

## 1. Hardware you need

| Item | Notes |
|---|---|
| Raspberry Pi Zero 2 W | 512 MB RAM — see the build note in §4. |
| microSD, 16 GB+ | Class 10 / UHS-I. |
| **USB Wi-Fi adapter with monitor mode + injection** | **Required for capture/deauth.** The onboard BCM43436 does **not** support monitor mode. Known-good chips: Atheros AR9271, RTL8812AU, MT7612U. A micro-USB OTG adapter is needed for the Zero's port. |
| Power supply | A weak supply causes brownouts and SD corruption under load. |
| (Optional) Waveshare 2.13" e-ink | For the headless display; not needed to test. |

The onboard Wi-Fi stays as your normal connection (`wlan0`); the USB adapter
becomes the monitor interface (e.g. `wlan1`).

---

## 2. Flash Raspberry Pi OS (64-bit)

1. In **Raspberry Pi Imager**, choose **Raspberry Pi OS Lite (64-bit), Bookworm**. 32-bit is not supported.
2. In the gear/edit settings before writing: set a hostname, enable **SSH**, set a username (the service file assumes user `pi` — if you use another name, see §8), set your Wi-Fi country and your home network so it comes up headless.
3. Boot the Pi, then from your laptop: `ssh pi@<pi-hostname>.local`.

---

## 3. Pull the project from GitHub

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/TchomboW/Pwonagotchi_own.git ~/Pwonagotchi_own
cd ~/Pwonagotchi_own
```

> Pulling `main` assumes the hygiene/clippy fixes (PR with `config.json`
> untracked) are merged. If they are not merged yet, either merge that PR first
> or clone its branch: `git clone -b fix/hygiene-clippy https://github.com/TchomboW/Pwonagotchi_own.git`.

---

## 4. Install (with the 512 MB RAM build fix)

Compiling the Rust engine (`tokio`, `chrono`) on 512 MB can run out of memory
and get killed. Add swap and limit build parallelism **before** building.

```bash
# One-time: add 1 GB swap so the Rust build doesn't OOM
sudo dphys-swapfile swapoff
sudo sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=1024/' /etc/dphys-swapfile
sudo dphys-swapfile setup && sudo dphys-swapfile swapon

# System + build deps
sudo apt install -y build-essential pkg-config libssl-dev python3-venv python3-pip iw

# Rust toolchain
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
source ~/.cargo/env

# Python env
cd ~/Pwonagotchi_own
python3 -m venv venv && source venv/bin/activate
pip install --upgrade pip && pip install -r requirements.txt

# Build the engine single-threaded (slow: ~10-20 min on a Zero 2 W, but won't OOM)
cd rust_engine && CARGO_BUILD_JOBS=1 cargo build --release && cd ..
```

**Faster alternative — cross-compile on your laptop** (which already has Rust):
`rustup target add aarch64-unknown-linux-gnu`, install an aarch64 linker
(`aarch64-linux-gnu-gcc`), `cargo build --release --target aarch64-unknown-linux-gnu`,
then `scp` the `pwon_core` binary to the Pi's `rust_engine/target/release/`.

---

## 5. Install the Wi-Fi tools (for handshake cracking)

The native engine does its own capture, but `cracker.py` shells out to these:

```bash
sudo apt install -y aircrack-ng hcxtools
mkdir -p ~/wordlists   # drop one or more *.txt wordlists here
```

---

## 5b. Onboard monitor mode via nexmon (optional — no USB adapter)

The Pi Zero 2 W's onboard chip (BCM43436s) has **no monitor mode** on stock
Raspberry Pi OS. To capture handshakes on `wlan0` *without* a USB adapter, run
**Kali** on the Pi and install the nexmon DKMS packages:

```bash
# On Kali (Raspberry Pi Zero 2 W image):
sudo bash scripts/install_nexmon.sh      # installs brcmfmac-nexmon-dkms + firmware-nexmon
sudo reboot
sudo bash scripts/install_nexmon.sh      # re-run after reboot to bring up wlan0mon
# then set  "monitor_iface": "wlan0mon"  in config.json
```

The orchestrator runs a **monitor preflight** on startup of each Wi-Fi pass: if
`monitor_iface` is set but nexmon isn't active, it logs a loud WARNING (no more
silent no-op). Full rationale, feasibility and caveats — including that onboard
**deauth/injection is unstable** (capture is the reliable mode) and the 512 MB
RAM constraints — are in **[docs/NEXMON_MONITOR_MODE.md](docs/NEXMON_MONITOR_MODE.md)**.

> Reliable **deauth + capture** still want a monitor-mode USB adapter (sections
> 5, 7c–7e). nexmon gives onboard **passive capture**; treat onboard deauth as
> best-effort.

---

## 6. Configure

```bash
cp config.json.example config.json
cp .env.example .env     # holds scanner credentials; already gitignored
nano config.json
```

In `config.json`, set:
- `wifi.monitor_iface` → your USB adapter (e.g. `wlan1`), or leave blank and
  export `PWN_CRACK_IFACE=wlan1` instead.
- `intelligence.seed_targets` → IPs on **your** network only.
- `wifi.deauth.enabled` → keep `false` for now.

Credentials the Rust binary reads come from `.env` (`PWN_SSH_USER`,
`PWN_SSH_PASS`, …). Never put real secrets in `config.json` — it is only a
template now, but `.env` is the right place.

---

## 7. Test in stages

Run these in order. Stop and check at each step.

```bash
cd ~/Pwonagotchi_own

# (a) Engine unit tests — parsers, pcap, EAPOL M1-M4
cd rust_engine && cargo test --release && cd ..

# (b) Binary smoke test
./rust_engine/target/release/pwon_core                     # prints usage
./rust_engine/target/release/pwon_core ssh 127.0.0.1:22    # JSON result (ok even if closed)

# (c) Plug in the USB adapter, confirm it supports monitor mode
iw dev                                   # note the adapter's name, e.g. wlan1
iw phy phy1 info | grep -A6 'interface modes'   # must list "monitor"

# Bring it up in monitor mode
sudo ip link set wlan1 down
sudo iw dev wlan1 set type monitor
sudo ip link set wlan1 up

# (d) Passive beacon scan (safe: listen-only)
sudo ./rust_engine/target/release/pwon_core wifi native_scan wlan1 1-13
# Expect AP|bssid:...|ssid:...  lines. "IDLE" means the adapter delivered no frames.

# (e) Capture a handshake from YOUR OWN AP (replace bssid/channel; 30 s window)
sudo ./rust_engine/target/release/pwon_core wifi native_capture wlan1 AA:BB:CC:DD:EE:FF 6 30
# Reconnect a device to your AP during the window to generate the handshake.
# SUCCESS|handshake_captured:true + a CAPTURE|...|file:/tmp/hs_*.pcap means it works.

# (f) Full orchestrator (Python) once the above pass
source venv/bin/activate
python3 interface.py
```

Deauth (to speed up handshake capture on your own AP) is only enabled via
`config.json → wifi.deauth.enabled: true`, or by calling
`pwon_core wifi deauth wlan1 <your-bssid> broadcast 4 <channel>` directly.
Leave it off unless you are testing your own network.

---

## 8. Run as a service (optional)

The shipped `pwonagotchi.service` assumes the project is at
`/home/pi/Pwonagotchi_own` and runs as `root`. If your user or path differs,
edit `WorkingDirectory`, `Environment=PATH=`, and the paths first.

```bash
sudo cp pwonagotchi.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pwonagotchi.service
systemctl status pwonagotchi.service
journalctl -u pwonagotchi.service -f      # live logs
```

---

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| Rust build killed / `signal: 9` | Swap not active. Redo §4 swap steps, build with `CARGO_BUILD_JOBS=1`. |
| `monitor mode required` / `IDLE` | You pointed it at the onboard chip. Use the USB adapter's iface (`wlan1`), confirmed monitor-capable in §7c. |
| Capture gets 0 EAPOL frames | Wrong channel, or no device reconnected during the window. Match the AP's channel; reconnect a phone to your AP. |
| Deauth "sent" but nothing captured | Intel/driver injection quirks, or the AP is out of range. This is why a known-good adapter (AR9271/RTL8812AU) matters. |
| `aircrack-ng: command not found` | Run §5. |
| SD corruption / random reboots | Underpowered supply. Use a solid 5 V/2.5 A source. |

---

*Tested end-to-end on x86 (engine, scanners, orchestrator all pass). The
Wi-Fi capture/deauth path is hardware-dependent and must be verified on the Pi
with a monitor-mode USB adapter, against your own access point.*
