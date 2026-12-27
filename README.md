# 🐉 Pwonagotchi_own

> **Autonomous Wi-Fi reconnaissance agent — Rust engine + Python orchestrator.**
> Built for the Raspberry Pi Zero W / Zero 2 W on 64-bit Raspberry Pi OS.

A hobby project that pairs a small, memory-safe **Rust** engine (`pwon_core`) for
packet-level Wi-Fi work with a lightweight **Python** orchestrator for the agent
loop, state, and display. It takes inspiration from the **Pwnagotchi** ecosystem but replaces the Python + Go +
bettercap stack with a native Rust core.

---

## ⚠️ Authorized use only

This tool can put a Wi-Fi adapter into monitor mode, **capture WPA handshakes**, and
**send deauthentication frames**. Doing that to networks you do not own or lack written
permission to test is illegal in most countries.

- Use it **only** on your own networks, or ones you are explicitly authorized to assess.
- Deauth is **disabled by default** (`deauth.enabled: false`) — keep it off unless you are
  testing your own access point.
- You are responsible for how you use it. The authors accept no liability for misuse.

---

## Status: what works today

This is an early-stage project. Be clear-eyed about what is real versus planned.

**✅ Working now**
- **Rust engine (`pwon_core`)** — builds clean (release ≈ **1.4 MB** binary), 14 unit tests pass.
- **Native 802.11** — monitor-mode toggle, passive AP scan, WPA handshake capture, and
  deauth injection via raw `AF_PACKET` sockets with a radiotap/EAPOL parser.
- **TCP service detection** — SSH / FTP / SMB / SQL **banner grabbing** (connect, read banner,
  identify the service). *Note: these detect services only; the credential fields in config are
  not yet used to authenticate.*
- **Python orchestrator** — async agent loop, event bus, pluggable cognitive cycles
  (network observer, visualizer), swappable profiles (Stealth), and JSON-based memory.
- **e-ink display controller** for headless Pi status output.

**🧭 Planned / not yet built**
- Capture validation (hashcat-ready output), tmpfs capture pipeline (SD-card wear protection),
  self-healing watchdog, web dashboard, Bluetooth cycles, and a reinforcement-learning reward
  loop. See the [Roadmap](#roadmap).

---

## Architecture

```
┌─────────────────────────────────────────────────┐
│  IntelligenceAgent (Python async loop)           │
│  ┌─────────────┐ ┌─────────────┐ ┌────────────┐  │
│  │ Network     │ │ Visualizer  │ │ Future:    │  │
│  │ Observer    │ │ Cycle       │ │ BT Cycle   │  │
│  └──────┬──────┘ └──────┬──────┘ └─────┬──────┘  │
│  ┌──────▼────────────────▼──────────────▼──────┐  │
│  │           EventBus (async pub/sub)           │  │
│  └──────┬───────────────────────────────────────┘  │
│  ┌──────▼───────────────────────────────────────┐  │
│  │      EngineOrchestrator (module registry)     │  │
│  │   Networking · Hardware · State managers      │  │
│  └──────┬───────────────────────────────────────┘  │
└─────────┼──────────────────────────────────────────┘
          │ subprocess (line-based JSON IPC)
   ┌──────▼─────────┐
   │   pwon_core    │  ← Rust engine (tokio async)
   │  802.11 · scan │     native Wi-Fi, SSH/FTP/SMB/SQL detect,
   │  net manager   │     Wi-Fi/Ethernet toggle
   └────────────────┘
```

- **`rust_engine/`** — the `pwon_core` crate: Wi-Fi, service detection, network management.
- **`core/`** — orchestrator, event bus, networking (nmcli/ip), and hardware drivers.
- **`intelligence/`** — the agent loop, cognitive cycles, profiles, and persistent memory.

---

## Quick start

### On a Raspberry Pi Zero 2 W

Follow **[PI_SETUP.md](PI_SETUP.md)** — a staged install-and-test guide that covers the
512 MB-RAM build workaround, the required monitor-mode USB adapter (the onboard chip can't
inject), and own-AP-only testing.

### Development build (any 64-bit Linux)

```bash
# Dependencies (Debian/Ubuntu)
sudo apt update
sudo apt install -y git build-essential pkg-config libssl-dev python3-venv python3-pip

# Rust (if not already installed)
if ! command -v rustc >/dev/null 2>&1; then
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
  source "$HOME/.cargo/env"
fi

# Clone and build
git clone https://github.com/TchomboW/Pwonagotchi_own.git
cd Pwonagotchi_own
cargo build --release --manifest-path rust_engine/Cargo.toml

# Python environment
python3 -m venv venv && source venv/bin/activate
pip install --upgrade pip && pip install -r requirements.txt

# Configure (copy the templates — never commit the real files)
cp config.json.example config.json
cp .env.example .env            # optional: credentials for service checks

# Run the orchestrator
python3 interface.py
```

There is also a convenience installer, `quick_setup.sh`, which performs the apt/Rust/clone/build
steps above. Read it before running it:

```bash
bash quick_setup.sh
```

---

## Using the Rust engine directly

`pwon_core` is a CLI the orchestrator drives over a subprocess, but you can run it by hand.
Monitor-mode and capture commands need `sudo` and a capable adapter.

```bash
BIN=rust_engine/target/release/pwon_core

# Service detection (banner grab) against a host you own
$BIN ssh 192.168.1.10
$BIN sql 192.168.1.10

# Wi-Fi (replace wlan1 with your monitor-capable adapter)
sudo $BIN wifi monitor_on  wlan1
sudo $BIN wifi native_scan wlan1 1-13                 # passive AP scan, channels 1-13
sudo $BIN wifi native_capture wlan1 <YOUR_BSSID> 6 30 # capture handshake on ch 6 for 30s
sudo $BIN wifi monitor_off wlan1
```

> Only point capture/deauth at an access point you own or are authorized to test.

---

## Configuration

Two templates are provided; copy each to its real (gitignored) name and edit:

- **`config.json`** (from `config.json.example`) — engine paths, cycle interval, seed targets,
  and per-service settings. Replace the `TARGET_IP_HERE` and `YOUR_USERNAME`/`YOUR_PASSWORD`
  placeholders.
- **`.env`** (from `.env.example`) — `PWN_`-prefixed credentials (`PWN_SSH_USER`, `PWN_SSH_PASS`,
  …) kept out of `config.json`.

**Never commit `config.json` or `.env`.** Both are in `.gitignore`, along with `*.key`, `*.pem`,
and build artifacts.

### Profiles

| Profile | Description |
|---------|-------------|
| **Default** | Balanced general-purpose scanning |
| **Stealth** | Low-footprint, minimal noise |

---

## Project structure

```
├── core/                     # Orchestrator, event bus, networking, hardware
│   ├── hardware/             # Display + peripheral controllers
│   ├── orchestration/        # Engine orchestrator (module registry)
│   ├── event_bus.py          # Async pub/sub
│   └── networking.py         # nmcli/ip network management
├── intelligence/             # Agent layer
│   ├── agent.py              # IntelligenceAgent (main loop)
│   ├── cycles/               # Cognitive cycles (observe → reflect)
│   ├── profiles/             # Swappable behavior profiles
│   └── memory/               # Persistent JSON state
├── rust_engine/              # pwon_core crate
│   └── src/
│       ├── main.rs           # CLI dispatch
│       ├── lib.rs            # Scanner trait + shared types
│       ├── wifi80211.rs      # Native 802.11: scan, capture, deauth
│       ├── wifi_scanner.rs   # iw/tcpdump-based Wi-Fi helpers
│       ├── {ssh,ftp,smb,sql}_scanner.rs  # TCP service detection
│       └── network_manager.rs
├── interface.py              # Entry point
├── quick_setup.sh            # Convenience installer
├── config.json.example       # Config template
├── .env.example              # Credentials template
└── requirements.txt          # Python deps (Pillow only; stdlib otherwise)
```

### Extending it

- **New Rust scanner:** add `rust_engine/src/<svc>_scanner.rs`, implement the `Scanner` trait
  from `lib.rs`, wire it into `lib.rs` and `main.rs`, then rebuild.
- **New cognitive cycle:** add `intelligence/cycles/<name>_cycle.py`, extend `BaseIntelligenceCycle`,
  implement `observe()`/`reflect()`, and register it with `agent.add_cycle(...)`.
- **New profile:** add `intelligence/profiles/<name>.py`, extend `BaseProfile`, implement
  `get_parameters()`.

---

## Requirements

| | Minimum | Recommended |
|---|---|---|
| Hardware | Pi Zero W | Pi Zero 2 W |
| OS | Raspberry Pi OS 64-bit (Bookworm) | Bookworm Lite 64-bit or newer |
| Wi-Fi capture | — | USB adapter with monitor mode + injection (e.g. AR9271, MT7612U, RTL8812AU) |
| Rust | 1.75+ (stable) | latest stable |
| Python | 3.11 | 3.12 |

> 32-bit OS is **not** supported — Pwonagotchi_own needs 64-bit ARM (`aarch64`).
> The onboard Pi Wi-Fi chip cannot do monitor mode; a USB adapter is required for capture/deauth.

---

## Roadmap

None of the following are implemented yet; they're the intended direction.

| Feature | Inspiration |
|---------|-------------|
| Validated, hashcat-ready captures | AngryOxide |
| tmpfs capture pipeline (SD-card protection) | Oxigotchi |
| Self-healing watchdog / crash resilience | Oxigotchi |
| Web dashboard for remote monitoring | Pwnagotchi |
| Aggressive / wardriving profiles | Oxigotchi |
| Bluetooth tethering + cycles | jayofelony |
| Reinforcement-learning reward loop | Pwnagotchi |

---

## Docs & learning

This is a learning project — the engineering journey is part of the point. The
`docs/` folder records what was learned and why decisions were made:

- [docs/LEARNINGS.md](docs/LEARNINGS.md) — engineering lessons from the build:
  512 MB hardware limits, NetworkManager pitfalls, offline SD recovery, Wi-Fi
  monitor-mode reality, git hygiene, licensing.
- [docs/ARCHITECTURE_RUST_PORT.md](docs/ARCHITECTURE_RUST_PORT.md) — why a single
  Rust binary (Rust vs C/Zig/Go/Nim for a 512 MB Pi) and the behaviour-preserving
  port plan.
- [docs/NEXMON_MONITOR_MODE.md](docs/NEXMON_MONITOR_MODE.md) — onboard monitor-mode
  feasibility via nexmon on Kali, and its limits.

## Credits & license

**Licensed under the GNU General Public License v3.0** — see [`LICENSE`](LICENSE).
Copyright (C) 2026 Tony Chen (TchomboW).

This project is GPLv3 because it incorporates code derived from GPLv3 work:

- **Display UI** (`pwonagotchi_display.py`, `pwonagotchi_display_v4.py`) is ported from
  **[jayofelony/pwnagotchi](https://github.com/jayofelony/pwnagotchi)** (GPLv3) — faces, fonts,
  layout and status rendering.
- **E-ink drivers** (`epd_v3/`) come from the **Waveshare** e-Paper library (MIT); their original
  headers are retained.

The Rust engine (`pwon_core`) and the Python orchestrator are original work. Architectural ideas
also draw on [Oxigotchi](https://github.com/CoderFX/oxigotchi) and
[AngryOxide](https://github.com/Ragnt/AngryOxide).

### Related projects

| Project | Approach |
|---------|----------|
| [evilsocket/pwnagotchi](https://pwnagotchi.ai/) | Original (archived), Python + bettercap |
| [jayofelony/pwnagotchi](https://github.com/jayofelony/pwnagotchi) | Most active fork, Python + bettercap |
| [CoderFX/oxigotchi](https://github.com/CoderFX/oxigotchi) | 100% Rust, firmware-patched |
| [Ragnt/AngryOxide](https://github.com/Ragnt/AngryOxide) | Rust 802.11 attack engine |
