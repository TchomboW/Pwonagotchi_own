# Architecture decision: port the daemon to a single Rust binary

Status: accepted (2026-12-27). Target hardware: Raspberry Pi Zero 2 W —
quad Cortex-A53 aarch64, **512 MB RAM**, SD storage.

## Goal

Make the device **more efficient without changing what it does**. Same
intelligence cycle, same e-ink layout and faces, same cracker behaviour, same
config and goals — just lighter, smaller, and more robust on 512 MB.

## Why Rust (and not C / Zig / Go / Nim)

| Language | Binary | RAM | Safety (root inject daemon) | Ecosystem (GPIO/SPI, e-ink, 802.11) | Rewrite |
|---|---|---|---|---|---|
| **Rust** | tiny static | very low | memory-safe | mature (`rppal`, `epd-waveshare`, `embedded-graphics`, `tokio`) | **0 — engine exists** |
| C | tiniest | very low | unsafe (segfault = dead device) | manual | high |
| Zig | tiny | very low | safer than C | immature for our needs | full |
| Go | ~2 MB+ | higher (GC) | safe-ish | good, but GC pauses on 512 MB | full |
| Nim/C++ | small | low | mixed | thin | full |

The hard part (raw 802.11 scan/capture/EAPOL/deauth) is **already 2,367 LOC of
Rust** in `pwon_core`. The remaining ~1,636 LOC of Python is orchestration,
subprocess tool-calling and display — all of which Rust does well, and two of
which (`tokio`, `serde_json`) are already dependencies. The biggest efficiency
wins are **language-independent but Rust-native**: drop the Python interpreter +
PIL, merge orchestrator+engine into one process (no subprocess per scan), and
ship one size-optimised static binary.

## What moves, and the mapping (behaviour-preserving)

| Today (Python) | LOC | Becomes (Rust) | Notes |
|---|---|---|---|
| `interface.py` + `src/interface.py` orchestrator | 598 | `pwon_core daemon` subcommand + `daemon` module | engine calls go **in-process**; history via `serde_json`; loop via `tokio` |
| `src/cracker.py` (aircrack/airodump/hcx orchestration) | 590 | `cracker` module (`std::process::Command`) | external tools stay external; only the orchestration ports |
| `pwonagotchi_display.py` (PIL e-ink) | 448 | `display` module (`embedded-graphics` + `epd-waveshare` + `rppal`) | reimplement faces/layout/gauges 1:1; **last Python to go** |

End state: **one cross-compiled aarch64 binary + `config.json`**. No venv, no
pip, no PIL, no on-device build, no subprocess bridge.

## Migration order (each stage shippable; Python stays working until parity)

1. **Orchestrator → Rust** (`daemon` subcommand). Highest value, lowest risk:
   intelligence cycle, seed-target scan (in-process `SSHScanner` etc.), history
   persistence, `wifi_native_pass` recon + whitelist-gated deauth, monitor
   preflight. Python shrinks to the display only.
2. **Cracker → Rust**. Port the capture-window scheduling + tool orchestration.
3. **Display → Rust**. Port the Waveshare 2.13" V3 layout, faces and the new
   CPU/MEM/TEMP gauges to `embedded-graphics`. Removes Python entirely.

## Status (2026-12-27)

- **Stage 1 (orchestrator → Rust): done.** `pwon_core daemon` runs the cycle
  in-process; history is byte-for-byte compatible with the Python file.
- **Stage 2 (cracker → Rust): done.** Ported and wired into the daemon; gated on
  monitor-mode hardware (safe no-op on the onboard chip).
- **Display bridge: done.** Daemon writes `status.json`; `pwon_display_bridge.py`
  renders it on the e-ink screen. **Deployed to the Pi via SD card and confirmed
  driving the real display** (CPU/MEM/TEMP gauges + CRK line) with the Python
  orchestrator retired. Binary: static aarch64 musl, ~802 KB, cross-built with
  cargo-zigbuild.
- **Stage 3 (display → Rust): not started.** The bridge keeps the Python display
  for now; porting it to `embedded-graphics` removes the last Python.

## Not changed by this port (separate tracks)

- **Monitor-mode capture capability** is a firmware/driver problem (nexmon on
  Kali, or a USB adapter) — Rust does not change it. See
  [NEXMON_MONITOR_MODE.md](NEXMON_MONITOR_MODE.md).
- **GPLv3** stays (the display logic derives from jayofelony/pwnagotchi).

## Build profile for size/speed (added when the daemon lands)

```toml
[profile.release]
opt-level = "z"     # size (try "s"/"3" and measure)
lto = true
codegen-units = 1
panic = "abort"
strip = true
```
Cross-compile target: `aarch64-unknown-linux-musl` (static, no glibc dep) on
the laptop; deploy by copying the one binary.

## Parity / don't-break strategy

- The Rust `daemon` is **additive** (new subcommand) — Python keeps running
  until each stage's Rust output is verified against it.
- Reuse the existing engine unit tests; add tests for ported logic (whitelist,
  history cap at 1000, cycle structure) mirroring the Python behaviour.
- Verify the display port by rendering the same frames and diffing the layout.
