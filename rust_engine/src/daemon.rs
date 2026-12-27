//! Native intelligence daemon — the Rust port of the Python orchestrator
//! (`src/interface.py` + `interface.py`).
//!
//! Stage 1 of the single-binary migration (see docs/ARCHITECTURE_RUST_PORT.md).
//! It reproduces the Python intelligence cycle *in-process* — no subprocess
//! bridge — while staying read-compatible with the existing
//! `intelligence_accumulated.json` history file so the two can be swapped
//! without data loss. Cracker scheduling and the e-ink display remain in
//! Python for now (Stages 2 and 3).

use std::time::Duration;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::Scanner;
use crate::Target;
use crate::ssh_scanner::SSHScanner;
use crate::cracker::CrackerManager;
use crate::wifi80211::{deauth, effective_deauth_whitelist, parse_channels, parse_mac, recon};

const MAX_RECORDS: usize = 1000; // keep newest 1000, matching the Python cap
const ITERATIONS: usize = 3; // scans per cycle, matching run_intelligence_cycle

// ---- config.json (only the fields the daemon needs) ----

#[derive(Debug, Deserialize, Default)]
struct Config {
    #[serde(default)]
    intelligence: IntelCfg,
    #[serde(default)]
    scanners: ScannersCfg,
    #[serde(default)]
    wifi: WifiCfg,
}

#[derive(Debug, Deserialize)]
struct IntelCfg {
    #[serde(default = "d_interval")]
    cycle_interval_seconds: u64,
    #[serde(default = "d_history")]
    history_file: String,
    #[serde(default)]
    seed_targets: Vec<String>,
}
impl Default for IntelCfg {
    fn default() -> Self {
        Self { cycle_interval_seconds: d_interval(), history_file: d_history(), seed_targets: Vec::new() }
    }
}

#[derive(Debug, Deserialize, Default)]
struct ScannersCfg {
    #[serde(default)]
    ssh: ScannerCred,
}

#[derive(Debug, Deserialize, Default)]
struct ScannerCred {
    #[serde(default)]
    username: String,
    #[serde(default)]
    password: String,
}

#[derive(Debug, Deserialize)]
struct WifiCfg {
    #[serde(default)]
    enabled: bool,
    #[serde(default)]
    monitor_iface: String,
    #[serde(default = "d_channels")]
    channels: String,
    #[serde(default)]
    deauth: DeauthCfg,
}
impl Default for WifiCfg {
    fn default() -> Self {
        Self { enabled: false, monitor_iface: String::new(), channels: d_channels(), deauth: DeauthCfg::default() }
    }
}

#[derive(Debug, Deserialize)]
struct DeauthCfg {
    #[serde(default)]
    enabled: bool,
    #[serde(default = "d_rssi")]
    rssi_threshold: i32,
    #[serde(default = "d_count")]
    count: u32,
    #[serde(default = "d_reason")]
    reason: u16,
    #[serde(default)]
    whitelist: Vec<String>,
}
impl Default for DeauthCfg {
    fn default() -> Self {
        Self { enabled: false, rssi_threshold: d_rssi(), count: d_count(), reason: d_reason(), whitelist: Vec::new() }
    }
}

fn d_interval() -> u64 { 5 }
fn d_history() -> String { "intelligence_accumulated.json".to_string() }
fn d_channels() -> String { "1-13".to_string() }
fn d_rssi() -> i32 { -60 }
fn d_count() -> u32 { 4 }
fn d_reason() -> u16 { 3 }

// ---- intelligence record (same JSON shape as IntelligenceResult.to_dict) ----

#[derive(Debug, Serialize, Deserialize)]
struct IntelligenceRecord {
    module: String,
    target: String,
    data: Value,
    confidence: f64,
}

fn log(msg: impl AsRef<str>) {
    println!("{} [daemon] {}", chrono::Local::now().format("%Y-%m-%d %H:%M:%S"), msg.as_ref());
}

fn load_config(path: &str) -> Option<Config> {
    let raw = match std::fs::read_to_string(path) {
        Ok(s) => s,
        Err(e) => { log(format!("ERROR cannot read config {}: {}", path, e)); return None; }
    };
    match serde_json::from_str::<Config>(&raw) {
        Ok(c) => Some(c),
        Err(e) => { log(format!("ERROR cannot parse config {}: {}", path, e)); None }
    }
}

fn load_history(path: &str) -> Vec<IntelligenceRecord> {
    match std::fs::read_to_string(path) {
        Ok(s) => match serde_json::from_str::<Vec<IntelligenceRecord>>(&s) {
            Ok(v) => { log(format!("Loaded {} historical records.", v.len())); v }
            Err(e) => { log(format!("WARN could not parse history ({}); starting fresh", e)); Vec::new() }
        },
        Err(_) => { log("No history file found. Starting fresh intelligence state."); Vec::new() }
    }
}

fn save_history(path: &str, history: &[IntelligenceRecord]) {
    match serde_json::to_string_pretty(history) {
        Ok(s) => {
            if let Err(e) = std::fs::write(path, s) {
                log(format!("ERROR failed to save history: {}", e));
            }
        }
        Err(e) => log(format!("ERROR failed to serialize history: {}", e)),
    }
}

/// In-process SSH probe. Returns a record only on a successful SSH detection,
/// mirroring perform_scan("ssh", ...): confidence 0.9, data = {latency_ms,
/// scanned, service_info, port}.
struct ScanOutcome {
    record: Option<IntelligenceRecord>,
    target: String,
    status: &'static str, // "success" | "miss" | "error"
    service: String,
}

async fn ssh_scan(cfg: &Config, target_raw: &str) -> ScanOutcome {
    let target = match Target::parse(target_raw) {
        Ok(t) => t,
        Err(e) => {
            log(format!("WARN bad target {}: {}", target_raw, e));
            return ScanOutcome { record: None, target: target_raw.to_string(), status: "error", service: String::new() };
        }
    };
    let scanner = SSHScanner::new(&cfg.scanners.ssh.username, &cfg.scanners.ssh.password);
    match scanner.scan(&target).await {
        Ok(r) if r.success => {
            let service = r.service_info.clone().unwrap_or_default();
            ScanOutcome {
                record: Some(IntelligenceRecord {
                    module: "ssh".to_string(),
                    target: target_raw.to_string(),
                    data: json!({
                        "latency_ms": r.latency_ms,
                        "scanned": true,
                        "service_info": service.clone(),
                        "port": r.port.unwrap_or(0),
                    }),
                    confidence: 0.9,
                }),
                target: target_raw.to_string(),
                status: "success",
                service,
            }
        }
        Ok(_) => ScanOutcome { record: None, target: target_raw.to_string(), status: "miss", service: String::new() },
        Err(e) => {
            log(format!("WARN ssh scan {} failed: {}", target_raw, e));
            ScanOutcome { record: None, target: target_raw.to_string(), status: "error", service: String::new() }
        }
    }
}

struct LastScan {
    target: String,
    status: &'static str,
    service: String,
}

fn cut22(s: &str) -> String { s.chars().take(22).collect() }

/// CRK display line: cracker status if armed, else the probe fallback — matches
/// the Python format_crack_line exactly.
fn crack_line(cracker: &CrackerManager, last_scan: &Option<LastScan>, n: usize) -> String {
    if let Some(s) = cracker.format_status() { return s; }
    match last_scan {
        None => cut22(&format!("CRK boot n={}", n)),
        Some(ls) => {
            let octets: Vec<&str> = ls.target.split('.').collect();
            let t2 = if octets.len() >= 2 { octets[octets.len() - 2..].join(".") } else { ls.target.clone() };
            match ls.status {
                "success" => {
                    let tag = if ls.service.contains("SSH") { "SSH-OK".to_string() }
                        else if !ls.service.is_empty() {
                            format!("{}-OK", ls.service.split('-').next().unwrap_or("").chars().take(6).collect::<String>())
                        } else { "OK".to_string() };
                    cut22(&format!("CRK {} {} n={}", t2, tag, n))
                }
                "miss" => cut22(&format!("CRK {} miss n={}", t2, n)),
                _ => cut22(&format!("CRK {} err n={}", t2, n)),
            }
        }
    }
}

#[derive(Serialize)]
struct StatusOut {
    epoch: u64,
    network_status: String,
    scan_results: String,
    aps_count: usize,
    crack_info: String,
}

/// Atomically write the display status file (tmp + rename) so the bridge reader
/// never sees a half-written JSON.
fn write_status(path: &str, s: &StatusOut) {
    if let Ok(j) = serde_json::to_string(s) {
        let tmp = format!("{}.tmp", path);
        if std::fs::write(&tmp, j).is_ok() {
            let _ = std::fs::rename(&tmp, path);
        }
    }
}

/// Native 802.11 recon + whitelist-gated deauth, mirroring wifi_native_pass.
/// Blocking (raw sockets); called synchronously within the cycle.
fn wifi_native_pass(cfg: &Config) -> usize {
    let w = &cfg.wifi;
    if !w.enabled { return 0; }
    if w.monitor_iface.trim().is_empty() {
        log("WARN wifi.enabled but monitor_iface is empty — skipping native pass \
             (set monitor_iface to a monitor-capable interface; see docs/NEXMON_MONITOR_MODE.md)");
        return 0;
    }
    let iface = w.monitor_iface.trim();
    let channels = match parse_channels(&w.channels) {
        Ok(c) => c,
        Err(e) => { log(format!("WARN bad wifi.channels '{}': {}", w.channels, e)); return 0; }
    };
    let report = match recon(iface, &channels, Duration::from_millis(120)) {
        Ok(r) => r,
        Err(e) if e.idle => { log(format!("recon idle: {}", e.msg)); return 0; }
        Err(e) => { log(format!("WARN recon failed on {}: {}", iface, e.msg)); return 0; }
    };
    log(format!("recon: {} AP(s) on {}", report.count, iface));

    let de = &w.deauth;
    if !de.enabled || report.aps.is_empty() { return report.count; }

    // Build the explicit BSSID whitelist (defense in depth): configured MAC-like
    // entries, SSID-whitelist entries resolved against this scan, and (added by
    // effective_deauth_whitelist) the AP we're associated with.
    let mut extra: Vec<[u8; 6]> = Vec::new();
    for entry in &de.whitelist {
        if let Some(mac) = parse_mac(entry.trim()) { extra.push(mac); }
    }
    for ap in &report.aps {
        if !ap.ssid.is_empty() && de.whitelist.iter().any(|e| e == &ap.ssid) {
            if let Some(mac) = parse_mac(&ap.bssid) { extra.push(mac); }
        }
    }
    let whitelist = effective_deauth_whitelist(&extra);

    for ap in &report.aps {
        let rssi = ap.signal_dbm.map(|s| s as i32).unwrap_or(-128);
        if rssi < de.rssi_threshold { continue; }
        let bssid = match parse_mac(&ap.bssid) { Some(b) => b, None => continue };
        match deauth(iface, &bssid, None, de.count, ap.channel, de.reason, &whitelist) {
            Ok(rep) if rep.skipped => {
                log(format!("wifi deauth SKIP {} ({}): whitelisted or own uplink",
                            ap.bssid, if ap.ssid.is_empty() { "hidden" } else { &ap.ssid }));
                continue;
            }
            Ok(rep) => {
                log(format!("wifi deauth {} rssi={}: ok sent={}", ap.bssid, rssi, rep.sent));
                break; // one non-whitelisted AP per cycle: keep airtime calm
            }
            Err(e) => log(format!("wifi deauth {} rssi={}: FAIL {}", ap.bssid, rssi, e.msg)),
        }
    }
    report.count
}

/// Keep only the newest `max` records, matching the Python cap.
fn cap_history(history: &mut Vec<IntelligenceRecord>, max: usize) {
    if history.len() > max {
        let drop = history.len() - max;
        history.drain(0..drop);
    }
}

async fn run_cycle(
    cfg: &Config,
    history: &mut Vec<IntelligenceRecord>,
    epoch: &mut u64,
    cracker: &mut CrackerManager,
    last_scan: &mut Option<LastScan>,
) -> usize {
    *epoch += 1;
    // Cracker: when a capture window is due, run it and skip probes this cycle
    // (monitor mode occupies the radio), mirroring run_intelligence_cycle.
    if cracker.maybe_window_due().await {
        log("crack window due — running capture/crack, skipping probes this cycle");
        cracker.run_window().await;
        return 0;
    }
    log(format!("STARTING INTELLIGENCE CYCLE (epoch {})", epoch));
    let seeds = &cfg.intelligence.seed_targets;
    if !seeds.is_empty() {
        for i in 0..ITERATIONS {
            let target = seeds[i % seeds.len()].clone();
            log(format!("Cycle {}/{}: scanning ssh on {}", i + 1, ITERATIONS, target));
            let out = ssh_scan(cfg, &target).await;
            *last_scan = Some(LastScan { target: out.target.clone(), status: out.status, service: out.service.clone() });
            match out.record {
                Some(r) => {
                    log(format!("High-value target detected on {}", target));
                    history.push(r);
                    cap_history(history, MAX_RECORDS);
                }
                None => log("No actionable intelligence found."),
            }
        }
    }
    // Native 802.11 pass (recon + gated deauth).
    let aps = wifi_native_pass(cfg);
    log("INTELLIGENCE CYCLE COMPLETE");
    aps
}

async fn shutdown_signal() {
    use tokio::signal::unix::{signal, SignalKind};
    let mut term = signal(SignalKind::terminate()).expect("install SIGTERM handler");
    tokio::select! {
        _ = tokio::signal::ctrl_c() => {}
        _ = term.recv() => {}
    }
}

/// Entry point for the `daemon` subcommand. Returns a process exit code.
pub async fn run(config_path: &str) -> i32 {
    let cfg = match load_config(config_path) {
        Some(c) => c,
        None => return 1,
    };
    let history_file = cfg.intelligence.history_file.clone();
    let interval = Duration::from_secs(cfg.intelligence.cycle_interval_seconds.max(1));
    let mut history = load_history(&history_file);
    let mut epoch: u64 = 0;
    log(format!("daemon starting (interval {}s, {} seed target(s))",
                interval.as_secs(), cfg.intelligence.seed_targets.len()));

    // Cracker: capture/crack windows, gated on monitor-mode hardware.
    let mut cracker = CrackerManager::new(
        &std::env::var("PWN_CRACK_IFACE").unwrap_or_else(|_| "wlan0".into()),
        &std::env::var("PWN_CRACK_DIR").unwrap_or_else(|_| "/home/pi/pwn_crack".into()),
        &std::env::var("PWN_WORDLIST_DIR").unwrap_or_else(|_| "/home/pi/wordlists".into()),
    );
    cracker.load_state();
    log(cracker.capability_summary().await);

    let status_file = std::env::var("PWN_STATUS_FILE").unwrap_or_else(|_| "status.json".into());
    let mut last_scan: Option<LastScan> = None;

    loop {
        let aps = run_cycle(&cfg, &mut history, &mut epoch, &mut cracker, &mut last_scan).await;
        save_history(&history_file, &history);
        let status = StatusOut {
            epoch,
            network_status: "online".to_string(),
            scan_results: format!("{} records", history.len()),
            aps_count: aps,
            crack_info: crack_line(&cracker, &last_scan, history.len()),
        };
        write_status(&status_file, &status);
        tokio::select! {
            _ = shutdown_signal() => { log("shutdown signal received"); break; }
            _ = tokio::time::sleep(interval) => {}
        }
    }
    save_history(&history_file, &history);
    log("daemon stopped — history saved");
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_applies_python_defaults() {
        // Only intelligence.seed_targets given; everything else defaults.
        let c: Config = serde_json::from_str(
            r#"{"intelligence":{"seed_targets":["10.0.0.1"]}}"#,
        ).unwrap();
        assert_eq!(c.intelligence.cycle_interval_seconds, 5);
        assert_eq!(c.intelligence.history_file, "intelligence_accumulated.json");
        assert_eq!(c.intelligence.seed_targets, vec!["10.0.0.1"]);
        assert_eq!(c.wifi.channels, "1-13");
        assert!(!c.wifi.enabled);
        assert_eq!(c.wifi.deauth.rssi_threshold, -60);
        assert_eq!(c.wifi.deauth.count, 4);
        assert_eq!(c.wifi.deauth.reason, 3);
    }

    #[test]
    fn record_json_shape_matches_python() {
        let r = IntelligenceRecord {
            module: "ssh".into(),
            target: "127.0.0.1:22".into(),
            data: json!({"latency_ms": 3, "scanned": true, "service_info": "SSH-2.0", "port": 22}),
            confidence: 0.9,
        };
        let v: Value = serde_json::to_value(&r).unwrap();
        // Same top-level keys as IntelligenceResult.to_dict()
        let obj = v.as_object().unwrap();
        let mut keys: Vec<_> = obj.keys().cloned().collect();
        keys.sort();
        assert_eq!(keys, vec!["confidence", "data", "module", "target"]);
        let mut dkeys: Vec<_> = obj["data"].as_object().unwrap().keys().cloned().collect();
        dkeys.sort();
        assert_eq!(dkeys, vec!["latency_ms", "port", "scanned", "service_info"]);
        assert_eq!(obj["confidence"], json!(0.9));
    }

    #[test]
    fn history_caps_to_newest() {
        let mk = |n: usize| IntelligenceRecord {
            module: "ssh".into(), target: format!("t{}", n), data: json!({}), confidence: 0.9,
        };
        let mut h: Vec<IntelligenceRecord> = (0..1005).map(mk).collect();
        cap_history(&mut h, MAX_RECORDS);
        assert_eq!(h.len(), MAX_RECORDS);
        // oldest dropped, newest kept
        assert_eq!(h.first().unwrap().target, "t5");
        assert_eq!(h.last().unwrap().target, "t1004");
    }
}
