# Learning log

This project is a **learning project** — the point is as much the journey as the
device. This log records the engineering lessons, honestly, including the dead
ends. Companion docs: [NEXMON_MONITOR_MODE.md](NEXMON_MONITOR_MODE.md) (Wi-Fi
monitor-mode feasibility) and [ARCHITECTURE_RUST_PORT.md](ARCHITECTURE_RUST_PORT.md)
(language choice + port plan).

## Hardware: the 512 MB Pi Zero 2 W changes everything

- **Compiling Rust on-device OOMs/swap-thrashes.** `cargo build` on 512 MB needs
  `CARGO_BUILD_JOBS=1` + ~1 GB swap, and still takes 10-20 min. Lesson:
  **cross-compile on a real machine and copy the binary.** On-device builds are a trap.
- **"ping works but SSH hangs" ≈ out of memory.** The kernel answers ICMP while
  the system is swap-thrashing, but `sshd` can't `fork()` a session — so you get
  TCP + auth, then a hang (or even the banner stalls). A clean ping does **not**
  mean a healthy host. When a long-lived daemon wedges the box, suspect RAM, not
  the network.
- This is the core reason to port Python → Rust: **drop the interpreter + PIL
  and the per-scan subprocess**, which is where the footprint goes.

## NetworkManager: how "connected but unreachable" really happens

Debugging the Pi offline from its SD card turned up three real, separate bugs:

- **Keyfile permissions must be `0600`, owned `root:root`.** NM **silently
  ignores** `*.nmconnection` files that are group/world-readable (`0644`). Two of
  three profiles were `0644` → ignored → non-deterministic Wi-Fi.
- **`method=ignore` under `[ipv6]` is normal**; it does *not* mean "no IP". Don't
  misread the IPv6 block as the IPv4 one (a mistake made and corrected here).
- **Duplicate profiles for one SSID** make association non-deterministic — NM may
  pick either. Keep exactly one correct profile per network.
- Three network managers installed at once (NetworkManager + systemd-networkd +
  dhcpcd) is a boot-race waiting to happen; keep one.

## Offline SD-card recovery is the reliable lever

When SSH is dead, you can still fix almost anything by pulling the SD, mounting
`rootfs` on another machine, and editing configs directly: NM profiles, PAM,
`sshd_config.d`, systemd unit symlinks, even deploying code. Flaky USB card
readers re-enumerate (`sda`→`sdb`) mid-session — **target devices by label**
(`/dev/disk/by-label/rootfs`), not a fixed node, and `fsck` after an ungraceful pull.

## Logging: persistent journald won't save you from a hard power-off

Setting `Storage=persistent` isn't enough if you can only ever **hard power-off**
the Pi (no clean shutdown because SSH is down): the journal buffer is lost before
it's flushed. Add `SyncIntervalSec=5s` and fix `/var/log/journal` ownership
(`root:systemd-journal`, `2755`) so logs actually survive. A catch-22 worth knowing.

## Wi-Fi monitor mode: the onboard chip is the wall

- The Pi Zero 2 W's **BCM43436s** advertises only `IBSS/managed/AP/P2P` on stock
  Raspberry Pi OS — **no monitor mode**, so no handshake capture without help.
- **nexmon** can patch it, but upstream is **pinned to kernel 5.10** and fails on
  current 6.x. Kali's **`brcmfmac-nexmon-dkms`** rebuilds against the running
  kernel — the one viable path — but **injection crashes after ~50-200 packets**,
  so onboard deauth is unreliable. Passive capture is the realistic win.
- Lesson: **monitor-mode capability is a firmware/driver problem, not a software
  one.** No amount of Rust changes it; it's a separate track (nexmon/Kali or a
  USB adapter).

## Git hygiene: one person can look like a crowd

- Commits made under **different git identities** (a typo'd email, a Pi's default
  `pi@host.local`, the correct email) show as **separate "ghost" contributors**.
  Set `user.name`/`user.email` consistently on every machine.
- A GitHub repo's "contributors" count also includes **`Co-Authored-By` trailers**
  and can **lag** real history while stats recompute. The git log is the truth.
- Unifying history needs a rewrite + force-push — safe on a solo repo (0 forks),
  but take a `git bundle` backup first.

## Licensing: ported code sets the license

The project ships display code **ported from `jayofelony/pwnagotchi` (GPLv3)**, so
the whole thing is **GPLv3** — an MIT `LICENSE` would be incorrect. If you copy
GPL code, you inherit GPL. (Fixed here: MIT→GPLv3 with proper attribution.)

## The SSH login-hang is an OS session fault, not load

After porting the daemon to a lean static Rust binary (~802 KB) and deploying it,
the Pi's e-ink display works perfectly but **SSH still authenticates then hangs
before the shell starts** — exactly as it did under the heavy Python stack. Since
the running workload is now a fraction of the RAM, this rules out memory pressure
as the cause and points at a wedged login session (logind/dbus/PAM) at boot. The
device is fully functional headless; SSH is a separate, still-open OS fix (next
step: read the persistent journal offline for the real cause). Lesson: when a
symptom survives a big change to the thing you blamed, you blamed the wrong thing.

## Meta-lesson

**Separate capability from efficiency.** Two independent tracks run through this
project: *can the hardware do the thing at all* (monitor mode → firmware) and
*is the software lean enough to run well* (Python → Rust). Conflating them wastes
time. Name which problem you're solving before you start.
