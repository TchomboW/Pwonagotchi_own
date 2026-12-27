use pwon_core::network_manager::NetworkService;
use pwon_core::WifiScanner;
use pwon_core::Scanner;

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 {
        eprintln!("Usage: pwon_core <module> [args...]");
        eprintln!("Modules: network, wifi, scan, ssh, ftp, smb, sql, daemon");
        std::process::exit(1);
    }

    let module_name = &args[1];
    let timeout_str = std::env::var("PWN_TIMEOUT_SECS").unwrap_or_else(|_| "30".to_string());
    let timeout_secs: u64 = timeout_str.parse().unwrap_or(30);

    match module_name.as_str() {
        // ---- Network module ----
        "network" => {
            if args.len() < 3 {
                eprintln!("Usage: pwon_core network <wifi|eth>");
                std::process::exit(1);
            }
            let mode = &args[2];
            let nm = pwon_core::network_manager::NetworkManager::new();

            match mode.as_str() {
                "wifi" => {
                    if let Err(e) = nm.switch_to_wifi().await {
                        eprintln!("FAILURE|error:{}", e);
                        std::process::exit(1);
                    }
                    println!("SUCCESS|status:wifi_up");
                }
                "eth" => {
                    if let Err(e) = nm.switch_to_ethernet().await {
                        eprintln!("FAILURE|error:{}", e);
                        std::process::exit(1);
                    }
                    println!("SUCCESS|status:eth_up");
                }
                "stats" => {
                    if let Ok(iface) = nm.get_active_interface().await {
                        println!("SUCCESS|active_interface:{}", iface);
                    } else {
                        eprintln!("FAILURE|error:could not determine interface");
                        std::process::exit(1);
                    }
                }
                _ => {
                    eprintln!("Unknown network mode: {}", mode);
                    std::process::exit(1);
                }
            }
        }

        // ---- WiFi module ----
        "wifi" => {
            if args.len() < 3 {
                eprintln!("Usage: pwon_core wifi <scan|monitor_on|monitor_off|capture|stats|native_scan|deauth|native_capture> [args...]");
                std::process::exit(1);
            }
            let subcmd = &args[2];
            let iface = args.get(3).map(|s| s.as_str()).unwrap_or("wlan0");

            match subcmd.as_str() {
                "scan" => {
                    // Scan 2.4GHz channels: 1-11
                    let channels: [u8; 11] = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];
                    let wsc = pwon_core::wifi_scanner::WifiScanner::new();

                    match wsc.scan_aps(iface, &channels).await {
                        Ok(aps) => {
                            println!("SUCCESS|aps_detected:{}", aps.len());
                            for ap in &aps {
                                println!(
                                    "AP|bssid:{}|ssid:{}|ch:{}|signal:{}|enc:{}",
                                    ap.bssid, ap.ssid, ap.channel, ap.signal_dbm, ap.encryption
                                );
                            }
                        }
                        Err(e) => {
                            eprintln!("FAILURE|error:{}", e);
                            std::process::exit(1);
                        }
                    }
                }
                "monitor_on" => {
                    let wsc = pwon_core::wifi_scanner::WifiScanner::new();
                    match wsc.set_monitor_mode(iface, true).await {
                        Ok(_) => println!("SUCCESS|monitor:{}_on", iface),
                        Err(e) => {
                            eprintln!("FAILURE|error:{}", e);
                            std::process::exit(1);
                        }
                    }
                }
                "monitor_off" => {
                    let wsc = pwon_core::wifi_scanner::WifiScanner::new();
                    match wsc.set_monitor_mode(iface, false).await {
                        Ok(_) => println!("SUCCESS|monitor:{}_off", iface),
                        Err(e) => {
                            eprintln!("FAILURE|error:{}", e);
                            std::process::exit(1);
                        }
                    }
                }
                "capture" => {
                    // Usage: pwon_core wifi capture <iface> <bssid> [timeout]
                    if args.len() < 5 {
                        eprintln!("Usage: pwon_core wifi capture <iface> <bssid> [timeout_s]");
                        std::process::exit(1);
                    }
                    let target_bssid = &args[4];
                    let cap_timeout: u64 = args.get(5)
                        .and_then(|s| s.parse().ok())
                        .unwrap_or(timeout_secs);

                    let wsc = pwon_core::wifi_scanner::WifiScanner::new();
                    match wsc.capture_handshake(iface, target_bssid, cap_timeout).await {
                        Ok(Some(capture)) => {
                            println!("SUCCESS|handshake_captured:true");
                            println!("CAPTURE|bssid:{}|essid:{}|type:{}|file:{}",
                                capture.bssid, capture.essid, capture.handshake_type, capture.pcap_file);
                        }
                        Ok(None) => {
                            println!("SUCCESS|handshake_captured:false|note:no_eapol_frames");
                        }
                        Err(e) => {
                            eprintln!("FAILURE|error:{}", e);
                            std::process::exit(1);
                        }
                    }
                }
                "stats" => {
                    let wsc = pwon_core::wifi_scanner::WifiScanner::new();
                    match wsc.wifi_stats(iface).await {
                        Ok(stats) => println!("SUCCESS|stats:{}", stats),
                        Err(e) => {
                            eprintln!("FAILURE|error:{}", e);
                            std::process::exit(1);
                        }
                    }
                }
                // ---- v1.7.0 native 802.11 data plane (AF_PACKET, monitor ifaces) ----
                "native_scan" => {
                    let chan_spec = args.get(4).map(|s| s.as_str()).unwrap_or("1-13");
                    let channels = match pwon_core::wifi80211::parse_channels(chan_spec) {
                        Ok(c) => c,
                        Err(e) => { eprintln!("FAILURE|error:{}", e); std::process::exit(1); }
                    };
                    match pwon_core::wifi80211::recon(iface, &channels, std::time::Duration::from_millis(120)) {
                        Ok(report) => {
                            println!("SUCCESS|aps_detected:{}", report.count);
                            for ap in &report.aps {
                                println!(
                                    "AP|bssid:{}|ssid:{}|ch:{}|signal:{}|enc:{}",
                                    ap.bssid, ap.ssid, ap.channel,
                                    ap.signal_dbm.map(|s| s.to_string()).unwrap_or_else(|| "?".to_string()),
                                    ap.encryption
                                );
                            }
                        }
                        Err(e) if e.idle => { println!("IDLE|reason:{}", e.msg); }
                        Err(e) => { eprintln!("FAILURE|error:{}", e.msg); std::process::exit(1); }
                    }
                }
                "deauth" => {
                    if args.len() < 5 {
                        eprintln!("Usage: pwon_core wifi deauth <iface> <bssid> [client_mac|broadcast] [count] [channel] [reason]");
                        std::process::exit(1);
                    }
                    let bssid = match pwon_core::wifi80211::parse_mac(&args[4]) {
                        Some(b) => b,
                        None => { eprintln!("FAILURE|error:invalid BSSID {}", args[4]); std::process::exit(1); }
                    };
                    let client = match args.get(5) {
                        Some(c) if c != "broadcast" => match pwon_core::wifi80211::parse_mac(c) {
                            Some(m) => Some(m),
                            None => { eprintln!("FAILURE|error:invalid client MAC {}", c); std::process::exit(1); }
                        },
                        _ => None,
                    };
                    let count: u32 = args.get(6).and_then(|s| s.parse().ok()).unwrap_or(4);
                    let channel: u16 = args.get(7).and_then(|s| s.parse().ok()).unwrap_or(1);
                    let reason: u16 = args.get(8).and_then(|s| s.parse().ok()).unwrap_or(3);
                    let whitelist = pwon_core::wifi80211::effective_deauth_whitelist(&[]);
                    match pwon_core::wifi80211::deauth(iface, &bssid, client.as_ref(), count, channel, reason, &whitelist) {
                        Ok(rep) if rep.skipped => println!("SKIP|deauth:{}|reason:whitelisted-or-own-uplink", rep.bssid),
                        Ok(rep) => println!("SUCCESS|deauth:{}|target:{}|sent:{}|channel:{}|reason:{}",
                            rep.bssid, rep.target, rep.sent, rep.channel, rep.reason),
                        Err(e) if e.idle => { println!("IDLE|reason:{}", e.msg); }
                        Err(e) => { eprintln!("FAILURE|error:{}", e.msg); std::process::exit(1); }
                    }
                }
                "native_capture" => {
                    if args.len() < 7 {
                        eprintln!("Usage: pwon_core wifi native_capture <iface> <bssid> <channel> <seconds> [client_mac|broadcast] [deauth_count] [reason] [outdir]");
                        std::process::exit(1);
                    }
                    let bssid = match pwon_core::wifi80211::parse_mac(&args[4]) {
                        Some(b) => b,
                        None => { eprintln!("FAILURE|error:invalid BSSID {}", args[4]); std::process::exit(1); }
                    };
                    let channel: u16 = args.get(5).and_then(|s| s.parse().ok()).unwrap_or(1);
                    let seconds: u64 = args.get(6).and_then(|s| s.parse().ok()).unwrap_or(30);
                    let client = match args.get(7) {
                        Some(c) if c != "broadcast" => match pwon_core::wifi80211::parse_mac(c) {
                            Some(m) => Some(m),
                            None => { eprintln!("FAILURE|error:invalid client MAC {}", c); std::process::exit(1); }
                        },
                        _ => None,
                    };
                    let deauth_count: u32 = args.get(8).and_then(|s| s.parse().ok()).unwrap_or(0);
                    let reason: u16 = args.get(9).and_then(|s| s.parse().ok()).unwrap_or(3);
                    let outdir = args.get(10).map(|s| s.as_str()).unwrap_or("/tmp");
                    let whitelist = pwon_core::wifi80211::effective_deauth_whitelist(&[]);
                    match pwon_core::wifi80211::capture(iface, Some(&bssid), client.as_ref(), channel, seconds,
                                                         deauth_count > 0, deauth_count, reason, outdir, &whitelist) {
                        Ok(rep) => {
                            let got = rep.handshake_complete || rep.eapol_frames > 0;
                            println!("SUCCESS|handshake_captured:{}", got);
                            println!("CAPTURE|bssid:{}|file:{}|keys:{}|eapol:{}|deauth:{}|complete:{}",
                                rep.bssid.as_deref().unwrap_or("?"),
                                rep.pcap.as_deref().unwrap_or("none"),
                                rep.keys_seen.iter().map(|k| k.to_string()).collect::<Vec<_>>().join(""),
                                rep.eapol_frames, rep.deauth_sent, rep.handshake_complete);
                        }
                        Err(e) if e.idle => { println!("IDLE|reason:{}", e.msg); }
                        Err(e) => { eprintln!("FAILURE|error:{}", e.msg); std::process::exit(1); }
                    }
                }
                _ => {
                    eprintln!("Unknown wifi subcommand: {}", subcmd);
                    std::process::exit(1);
                }
            }
        }

        // ---- Scanner modules (ssh/ftp/smb/sql) ----
        "ssh" | "ftp" | "smb" | "sql" => {
            if args.len() < 3 {
                eprintln!("Usage: pwon_core <module> <target:port>");
                std::process::exit(1);
            }
            let target_raw = &args[2];
            let target = match pwon_core::Target::parse(target_raw) {
                Ok(t) => t,
                Err(e) => {
                    eprintln!("Error parsing target: {}", e);
                    std::process::exit(1);
                },
            };

            // Read credentials from environment variables
            let env_prefix = match module_name.as_str() {
                "ssh" => "SSH",
                "ftp" => "FTP",
                "smb" => "SMB",
                "sql" => "SQL",
                _ => "UNKNOWN",
            };
            let user_env = format!("PWN_{}_USER", env_prefix);
            let pass_env = format!("PWN_{}_PASS", env_prefix);
            let user = std::env::var(&user_env).unwrap_or_else(|_| String::new());
            let pass = std::env::var(&pass_env).unwrap_or_else(|_| String::new());

            match module_name.as_str() {
                "ssh" => {
                    let scanner = pwon_core::ssh_scanner::SSHScanner::new(&user, &pass);
                    let result = scanner.scan(&target).await.unwrap_or_else(|e| {
                        pwon_core::ScanResult {
                            latency_ms: 0, success: false,
                            service_info: Some(format!("error:{}", e)), port: None,
                        }
                    });
                    println!("{}", pwon_core::result_to_json(&result));
                }
                "ftp" => {
                    let scanner = pwon_core::ftp_scanner::FTPScanner::new(&user, &pass);
                    let result = scanner.scan(&target).await.unwrap_or_else(|e| {
                        pwon_core::ScanResult {
                            latency_ms: 0, success: false,
                            service_info: Some(format!("error:{}", e)), port: None,
                        }
                    });
                    println!("{}", pwon_core::result_to_json(&result));
                }
                "smb" => {
                    let scanner = pwon_core::smb_scanner::SMBScanner::new();
                    let result = scanner.scan(&target).await.unwrap_or_else(|e| {
                        pwon_core::ScanResult {
                            latency_ms: 0, success: false,
                            service_info: Some(format!("error:{}", e)), port: None,
                        }
                    });
                    println!("{}", pwon_core::result_to_json(&result));
                }
                "sql" => {
                    let scanner = pwon_core::sql_scanner::SQLScanner::new();
                    let result = scanner.scan(&target).await.unwrap_or_else(|e| {
                        pwon_core::ScanResult {
                            latency_ms: 0, success: false,
                            service_info: Some(format!("error:{}", e)), port: None,
                        }
                    });
                    println!("{}", pwon_core::result_to_json(&result));
                }
                _ => unreachable!(),
            }
        }

        // ---- Native intelligence daemon (Rust port of the Python orchestrator) ----
        "daemon" => {
            let config_path = args.get(2).map(|s| s.as_str()).unwrap_or("config.json");
            std::process::exit(pwon_core::daemon::run(config_path).await);
        }

        _ => {
            eprintln!("Unknown module: {}", module_name);
            eprintln!("Available: network, wifi, ssh, ftp, smb, sql");
            std::process::exit(1);
        }
    }
}
