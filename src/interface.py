import asyncio
import os
import json
import time
import logging
import subprocess

logger = logging.getLogger("pwonagotchi.interface")


def _looks_like_mac(s):
    """True if s is a MAC/BSSID like aa:bb:cc:dd:ee:ff (case-insensitive)."""
    s = (s or "").strip()
    parts = s.split(":")
    return len(parts) == 6 and all(
        len(p) == 2 and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts
    )


def deauth_target_whitelisted(bssid, ssid, whitelist, assoc_bssid=None, assoc_ssid=None):
    """Return True when an AP must be skipped by the deauth path.

    An AP is skipped when its BSSID or SSID appears in ``whitelist`` (each entry
    is treated as a BSSID when it looks like a MAC, otherwise as an SSID), or
    when it is the AP this host is currently associated with (``assoc_bssid`` /
    ``assoc_ssid``). BSSID matching is case-insensitive; SSID matching is exact.
    """
    b = (bssid or "").strip().lower()
    s = ssid or ""
    wl_bssids = set()
    wl_ssids = set()
    for entry in (whitelist or []):
        e = (entry or "").strip()
        if not e:
            continue
        if _looks_like_mac(e):
            wl_bssids.add(e.lower())
        else:
            wl_ssids.add(e)
    if assoc_bssid:
        wl_bssids.add(assoc_bssid.strip().lower())
    if assoc_ssid:
        wl_ssids.add(assoc_ssid)
    return bool((b and b in wl_bssids) or (s and s in wl_ssids))

class IntelligenceResult:
    """Standardized intelligence observation container."""
    def __init__(self, source_module, target, data, confidence=0.5):
        self.source_module = source_module
        self.target = target
        self.data = data
        self.confidence = confidence

    def to_dict(self):
        return {
            "module": self.source_module,
            "target": self.target,
            "data": self.data,
            "confidence": self.confidence
        }

class PwonagotchiOrchestrator:
    """
    Crash-resilient orchestrator bridging Python intelligence logic with the Rust core engine.
    Implements exponential backoff and subprocess timeouts similar to Oxigotchi/AngryOxide.
    """
    def __init__(self, bin_path: str, history_file: str = "intelligence_accumulated.json", wifi_config: dict = None):
        self.bin_path = os.path.abspath(bin_path)
        self.history_file = history_file
        self.wifi_cfg = wifi_config or {}  # v1.7.0 native 802.11 config
        if not os.path.exists(self.bin_path):
            raise FileNotFoundError(f"Rust engine binary not found at {self.bin_path}")
        
        self.active_interface = "unknown"
        self.intelligence_log = []
        self.crash_count = 0
        self.last_scan = None  # live scan state for the e-ink CRK line
        # Real password cracking (v1.6): time-sliced passive monitor capture +
        # local aircrack-ng (+ optional pwncrack.org cloud via PWN_PWNCRACK_KEY).
        # Honest status only — falls back to the probe line when not ready.
        try:
            from .cracker import CrackerManager   # package context (daemon)
        except ImportError:
            from cracker import CrackerManager    # flat context (direct run)
        self.cracker = CrackerManager(
            iface=os.environ.get('PWN_CRACK_IFACE', 'wlan0'),
            workdir=os.environ.get('PWN_CRACK_DIR', '/home/pi/pwn_crack'),
            wordlist_dir=os.environ.get('PWN_WORDLIST_DIR', '/home/pi/wordlists'),
        )
        self.cracker.load_state()
        logger.info(self.cracker.capability_summary())
        self.backoff_delay = 5  # Start at 5 seconds
        self.max_backoff = 300  # Cap at 5 minutes (Oxigotchi standard)

    async def _execute(self, args: list, timeout: int = 30) -> tuple[bool, str]:
        """Execute Rust engine with timeout and decode output."""
        cmd = [self.bin_path] + args
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
            out = stdout.decode().strip()
            err = stderr.decode().strip()

            if process.returncode == 0:
                self.crash_count = 0  # Reset backoff on success
                self.backoff_delay = 5  # ...and decay the delay itself (was never reset: one miss escalated later scans to 80-300s)
                return True, out
            else:
                return False, f"{err} {out}".strip()
        except asyncio.TimeoutError:
            return False, "Engine subprocess timed out"
        except Exception as e:
            return False, f"Subprocess execution error: {e}"

    async def _get_with_retry(self, args: list, timeout: int = 10) -> tuple[bool, str]:
        """Attempt execution with exponential backoff if the engine is unstable."""
        success, output = await self._execute(args, timeout)
        if not success and self.crash_count < 5:
            self.crash_count += 1
            logger.warning(f"engine failed (attempt {self.crash_count}). waiting {self.backoff_delay}s")
            await asyncio.sleep(self.backoff_delay)
            self.backoff_delay = min(self.backoff_delay * 2, self.max_backoff)
            return await self._execute(args, timeout)
        return success, output

    async def get_network_state(self) -> str:
        success, output = await self._get_with_retry(["network", "wifi"])
        self.active_interface = "wlan0" if success else "eth0"
        return self.active_interface

    async def switch_network(self, mode: str) -> bool:
        logger.info(f"Initiating network switch to [{mode}]...")
        success, output = await self._get_with_retry(["network", mode])
        if success:
            self.active_interface = "wlan0" if mode == "wifi" else "eth0"
            logger.info(f"Network transition successful. Current: {self.active_interface}")
            return True
        else:
            logger.error(f"Network transition failed! -> {output}")
            return False

    async def connectivity_heartbeat(self) -> bool:
        if self.active_interface == "unknown":
            return False
        return True

    async def emergency_fallback(self):
        logger.warning("Emergency Protocol Triggered! Reverting to Safety Loopback (WiFi)...")
        await self.switch_network("wifi")

    async def perform_scan(self, module: str, target: str) -> dict:
        logger.info(f"Scanning {module} on {target}...")
        success, output = await self._get_with_retry([module, target])
        if not success:
            return {"status": "error", "message": output}

        try:
            # pwon_core emits JSON, e.g.:
            # {"latency_ms":0,"success":true,"service_info":"SSH-2.0-OpenSSH_10.6","port":22}
            data = json.loads(output)
            data_payload = {
                "latency_ms": int(data.get("latency_ms", -1)),
                "scanned": bool(data.get("success", False)),
                "service_info": str(data.get("service_info", "")),
                "port": int(data.get("port", 0)),
            }
            if not data_payload["scanned"]:
                self.last_scan = {"target": target, "module": module,
                                  "status": "miss", "service": "", "port": 0}
                return {"status": "miss", "message": output}
            intel = IntelligenceResult(module, target, data_payload, confidence=0.9)
            self.intelligence_log.append(intel.to_dict())
            if len(self.intelligence_log) > 1000:  # cap: keep newest 1000 records
                self.intelligence_log = self.intelligence_log[-1000:]
            self.last_scan = {"target": target, "module": module,
                              "status": "success", "service": data_payload["service_info"],
                              "port": data_payload["port"]}
            return {"status": "success", **intel.to_dict()}
        except (json.JSONDecodeError, ValueError, TypeError, KeyError):
            self.last_scan = {"target": target, "module": module,
                              "status": "error", "service": "", "port": 0}
            return {"status": "error", "message": f"Parse error: {output}"}

    def format_crack_line(self) -> str:
        """Compact live status for the e-ink CRK line (lower-left).

        v1.6: real crack status takes the slot when the cracker is armed
        (tools + wordlists present); otherwise falls back to the legacy
        probe line. Real data only either way — no invented numbers.
        Capped at 22 chars to fit the lower-left zone (8px bold font).
        """
        if getattr(self, 'cracker', None) is not None:
            crk = self.cracker.format_status()
            if crk:
                return crk[:22]
        n = len(self.intelligence_log)
        ls = self.last_scan
        if not ls:
            return ('CRK boot n=%d' % n)[:22]
        t = str(ls.get('target', '?'))
        octets = t.split('.')
        t2 = '.'.join(octets[-2:]) if len(octets) >= 2 else t
        if ls.get('status') == 'success':
            svc = str(ls.get('service', ''))
            if 'SSH' in svc:
                tag = 'SSH-OK'
            elif svc:
                tag = svc.split('-')[0][:6] + '-OK'
            else:
                tag = 'OK'
            return ('CRK %s %s n=%d' % (t2, tag, n))[:22]
        if ls.get('status') == 'miss':
            return ('CRK %s miss n=%d' % (t2, n))[:22]
        return ('CRK %s err n=%d' % (t2, n))[:22]

    async def load_intelligence_history(self):
        logger.info("Loading historical intelligence data...")
        if os.path.exists(self.history_file):
            try:
                with open(self.history_file, 'r') as f:
                    self.intelligence_log = json.load(f)
                logger.info(f"Loaded {len(self.intelligence_log)} historical records.")
            except Exception as e:
                logger.error(f"Failed to load history: {e}")
        else:
            logger.info("No history file found. Starting fresh intelligence state.")

    async def save_intelligence_history(self):
        logger.info(f"Persisting {len(self.intelligence_log)} intelligence records to disk...")
        try:
            with open(self.history_file, 'w') as f:
                json.dump(self.intelligence_log, f, indent=4)
            logger.info("History persistence complete.")
        except Exception as e:
            logger.error(f"Failed to save history: {e}")

    def _associated_ap(self):
        """Best-effort (bssid, ssid) of the AP this host is associated with on
        its uplink (default wlan0), via ``iw dev <iface> link``. Returns
        (None, None) if not associated or ``iw`` is unavailable."""
        iface = os.environ.get("PWN_UPLINK_IFACE", "wlan0")
        try:
            out = subprocess.run(
                ["iw", "dev", iface, "link"],
                capture_output=True, text=True, timeout=5,
            ).stdout
        except Exception:
            return None, None
        bssid = ssid = None
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("Connected to "):
                parts = line.split()
                if len(parts) >= 3:
                    bssid = parts[2]
            elif line.startswith("SSID:"):
                ssid = line[5:].strip()
        return bssid, ssid

    def _phy_has_monitor(self):
        """True if any wiphy advertises monitor mode (nexmon driver active)."""
        try:
            r = subprocess.run(['iw', 'phy'], capture_output=True,
                               text=True, timeout=8)
            return '* monitor' in r.stdout
        except Exception:
            return False

    def _monitor_preflight(self, iface):
        """Verify monitor-mode capability before a native WiFi pass.

        Replaces the old silent no-op: logs loudly (once per distinct
        outcome) so a missing or half-installed nexmon setup is visible in
        the journal. Returns True only when <iface> exists and a phy
        advertises monitor mode. nexutil presence is reported as a nexmon
        indicator. See docs/NEXMON_MONITOR_MODE.md.
        """
        import shutil
        hard = []
        if not os.path.isdir('/sys/class/net/%s' % iface):
            hard.append("iface '%s' absent (run 'airmon-ng start wlan0' or "
                        "check nexmon install)" % iface)
        if not self._phy_has_monitor():
            hard.append("no phy advertises monitor mode — nexmon driver not "
                        "active (apt install brcmfmac-nexmon-dkms firmware-nexmon)")
        have_nexutil = shutil.which('nexutil') is not None
        notes = [] if have_nexutil else ["nexutil missing (nexmon tools)"]
        ok = not hard
        sig = (iface, tuple(hard), tuple(notes))
        if getattr(self, '_mon_pf_sig', None) != sig:
            self._mon_pf_sig = sig
            if ok:
                logger.info("monitor preflight OK: %s monitor-capable "
                            "(nexutil=%s)", iface, have_nexutil)
            else:
                logger.warning("monitor preflight FAILED for '%s': %s%s", iface,
                               '; '.join(hard),
                               '' if not notes else ' (%s)' % notes[0])
        return ok

    async def wifi_native_pass(self):
        """v1.7.0: native 802.11 recon + gated deauth via pwon_core wifi.

        Uses _execute directly (NOT _get_with_retry): IDLE / no-monitor-hardware
        is a normal state on wlan0-only boards and must never count as an engine
        failure. Passive recon runs each cycle; deauth fires for at most one AP
        per cycle and only when wifi.deauth.enabled (default false — home APs
        are never kicked unless explicitly opted in).
        """
        cfg = self.wifi_cfg
        if not cfg.get('enabled', True):
            return
        iface = os.environ.get('PWN_CRACK_IFACE') or cfg.get('monitor_iface') or ''
        if not iface:
            # Loud (once): no monitor iface configured — not a silent no-op.
            if getattr(self, '_mon_pf_sig', None) != ('', ('unconfigured',), ()):
                self._mon_pf_sig = ('', ('unconfigured',), ())
                logger.warning(
                    "wifi.monitor_iface is not set — native WiFi capture/deauth "
                    "disabled. Install nexmon (docs/NEXMON_MONITOR_MODE.md) and "
                    "set monitor_iface to the monitor interface (e.g. 'wlan0mon').")
            return
        if not self._monitor_preflight(iface):
            return  # preflight already logged the reason loudly
        chans = str(cfg.get('channels', '1-13'))
        ok, out = await self._execute(["wifi", "native_scan", iface, chans], timeout=90)
        if ok and out.startswith('IDLE|'):
            logger.info(f"wifi native: {out[:120]}")
            return
        if not ok:
            logger.warning(f"wifi native_scan failed: {out[:160]}")
            return
        aps = []
        for line in out.splitlines():
            if line.startswith('AP|'):
                fields = dict(part.split(':', 1) for part in line.split('|')[1:] if ':' in part)
                aps.append(fields)
        logger.info(f"wifi native recon: {len(aps)} APs on {iface}")
        de = cfg.get('deauth', {})
        if de.get('enabled') and aps:
            thr = int(de.get('rssi_threshold', -60))
            whitelist = de.get('whitelist', []) or []
            assoc_bssid, assoc_ssid = self._associated_ap()
            # Hand the engine an explicit BSSID whitelist (defense in depth):
            # configured BSSIDs, SSID-whitelist entries resolved against this
            # scan, and the AP we're associated with. The engine also auto-skips
            # the uplink on its own, but passing it keeps the guard intact.
            env_bssids = set()
            for entry in whitelist:
                e = (entry or '').strip()
                if _looks_like_mac(e):
                    env_bssids.add(e.lower())
            for ap in aps:
                if ap.get('ssid') and ap.get('ssid') in whitelist and ap.get('bssid'):
                    env_bssids.add(ap['bssid'].lower())
            if assoc_bssid:
                env_bssids.add(assoc_bssid.lower())
            if env_bssids:
                os.environ['PWON_DEAUTH_WHITELIST'] = ','.join(sorted(env_bssids))
            else:
                os.environ.pop('PWON_DEAUTH_WHITELIST', None)
            for ap in aps:
                try:
                    rssi = int(ap.get('signal', -128))
                except (TypeError, ValueError):
                    continue
                if rssi < thr:
                    continue
                bssid = ap.get('bssid', '')
                ssid = ap.get('ssid', '')
                if deauth_target_whitelisted(bssid, ssid, whitelist, assoc_bssid, assoc_ssid):
                    logger.info(f"wifi deauth SKIP {bssid} ({ssid or 'hidden'}): "
                                f"whitelisted or own uplink")
                    continue
                ok2, out2 = await self._execute(
                    ["wifi", "deauth", iface, bssid, "broadcast",
                     str(de.get('count', 4)), str(ap.get('ch', 1)),
                     str(de.get('reason', 3))], timeout=30)
                logger.info(f"wifi deauth {bssid} rssi={rssi}: "
                            f"{'ok' if ok2 else 'FAIL'} {out2[:100]}")
                break  # one non-whitelisted AP per cycle: keep airtime calm

    async def run_intelligence_cycle(self, seed_targets: list[str], iterations: int = 3):
        # Cracker integration: fire a background capture window when due, and
        # skip probes while a window is active (wlan0 sits in monitor mode).
        if getattr(self, 'cracker', None) is not None:
            if self.cracker.maybe_window_due():
                self.cracker.start_window()
            if self.cracker.busy:
                logger.info("Cracker window active — skipping probes this cycle.")
                return
        logger.info("STARTING ADVANCED INTELLIGENCE CYCLE")
        await self.get_network_state()

        for i in range(iterations):
            logger.info(f"Cycle {i+1}/{iterations}: Assessing environment...")
            if not await self.connectivity_heartbeat():
                await self.emergency_fallback()

            target = seed_targets[i % len(seed_targets)]
            result = await self.perform_scan("ssh", target)
            if result["status"] == "success":
                logger.info(f"High-Value Target Detected on {target}")
                if "127.0.0" in target:
                    new_chain = [f"{target}:80", f"{target}:443"]
                    logger.info(f"Chaining new assets: {new_chain}")
                    seed_targets.extend(new_chain)
                await asyncio.sleep(0.5)
            else:
                logger.info("No actionable intelligence found.")

        # ---- v1.7.0 native 802.11 pass (recon + gated deauth) ----
        await self.wifi_native_pass()

        logger.info("INTELLIGENCE CYCLE COMPLETE")


    async def shutdown(self):
        """Gracefully shut down the orchestrator and kill any lingering subprocesses."""
        logger.info("Shutting down PwonagotchiOrchestrator...")
        await self.save_intelligence_history()
        logger.info("Intelligence history saved. Exiting.")


async def main_test():
    """Run a test intelligence cycle. Exposed for root entrypoint."""
    current_dir = os.path.dirname(os.path.abspath(__file__))
    engine_path = os.path.join(current_dir, "..", "rust_engine", "target", "release", "pwon_core")
    engine_path = os.path.abspath(engine_path)

    orchestrator = PwonagotchiOrchestrator(engine_path)
    await orchestrator.load_intelligence_history()
    await orchestrator.run_intelligence_cycle(["127.0.0.1"])
    await orchestrator.save_intelligence_history()


if __name__ == "__main__":
    asyncio.run(main_test())
