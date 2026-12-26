#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pwonagotchi_own root entrypoint with e-ink display integration."""
import asyncio
import sys
import os
import signal
import json
import logging

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger('pwonagotchi')

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.interface import PwonagotchiOrchestrator
from pwonagotchi_display import PwonagotchiDisplay, get_battery_level, get_uptime

def load_config():
    """Load configuration from config.json."""
    config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')
    with open(config_path, 'r') as f:
        return json.load(f)

async def main_daemon():
    """Run Pwonagotchi as a continuous daemon with display."""
    config = load_config()
    
    engine_path = os.path.abspath(config['engine']['rust_binary_path'])
    cycle_interval = config['intelligence']['cycle_interval_seconds']
    seed_targets = config['intelligence']['seed_targets']
    history_file = config['intelligence']['history_file']
    
    logger.info('Pwonagotchi_own — Intelligence Engine Starting (Daemon + Display Mode)')
    logger.info(f'Engine: {engine_path}')
    logger.info(f'Cycle interval: {cycle_interval}s')
    logger.info(f'Seed targets: {seed_targets}')
    
    orchestrator = PwonagotchiOrchestrator(engine_path, history_file, config.get('wifi'))
    await orchestrator.load_intelligence_history()
    
    # Initialize display synchronously BEFORE async loop (avoids thread issues)
    display = PwonagotchiDisplay()
    try:
        display_enabled = await asyncio.wait_for(asyncio.to_thread(display.init), timeout=45)
    except asyncio.TimeoutError:
        logger.warning('Display init timed out - running headless')
        display_enabled = False
    except Exception as e:
        logger.warning(f'Display init error: {e} - running headless')
        display_enabled = False
    
    if display_enabled:
        logger.info('E-Ink display enabled')
    else:
        logger.warning('E-Ink display not available, running headless')
    
    # Handle graceful shutdown
    shutdown_event = asyncio.Event()
    
    def signal_handler(signum, frame):
        logger.info(f'Received signal {signum}, shutting down...')
        shutdown_event.set()
    
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)
    
    cycle_count = 0
    scan_count = 0
    try:
        while not shutdown_event.is_set():
            cycle_count += 1
            logger.info(f'=== Epoch {cycle_count} ===')
            
            # Run intelligence cycle
            await orchestrator.run_intelligence_cycle(seed_targets)
            await orchestrator.save_intelligence_history()
            
            # Update display
            if display_enabled:
                scan_count += 3  # Each epoch does 3 scans
                battery = get_battery_level()
                uptime = get_uptime()
                network_status = 'connected' if orchestrator.active_interface != 'unknown' else 'disconnected'
                
                try:
                    await asyncio.wait_for(asyncio.to_thread(
                        display.update_status, cycle_count, network_status,
                        f'{scan_count} scans', battery, uptime,
                        aps_count=scan_count,
                        crack_info=orchestrator.format_crack_line(),
                        lvl_info=orchestrator.format_lvl_line()), timeout=45)
                except asyncio.TimeoutError:
                    logger.warning('Display update timed out - skipped')
            
            # Wait for next cycle or shutdown signal
            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=cycle_interval)
                break  # Shutdown was signaled
            except asyncio.TimeoutError:
                pass  # Normal timeout, continue to next cycle
                
    except KeyboardInterrupt:
        logger.info('Keyboard interrupt received')
    finally:
        logger.info('Shutting down gracefully...')
        if display_enabled:
            display.shutdown()
        await orchestrator.shutdown()
        logger.info('Pwonagotchi stopped.')

async def main_test():
    """Run a single test cycle with display."""
    config = load_config()
    
    engine_path = os.path.abspath(config['engine']['rust_binary_path'])
    seed_targets = config['intelligence']['seed_targets']
    history_file = config['intelligence']['history_file']
    
    logger.info('Pwonagotchi_own — Running Test Cycle with Display')
    
    orchestrator = PwonagotchiOrchestrator(engine_path, history_file, config.get('wifi'))
    await orchestrator.load_intelligence_history()
    await orchestrator.run_intelligence_cycle(seed_targets)
    await orchestrator.save_intelligence_history()
    
    # Show result on display
    display = PwonagotchiDisplay()
    if display.init():
        battery = get_battery_level()
        uptime = get_uptime()
        display.update_status(
            epoch_count=1,
            network_status='test',
            scan_results='test complete',
            battery_level=battery,
            uptime=uptime
        )
    
    await orchestrator.shutdown()

if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='Pwonagotchi Intelligence Engine')
    parser.add_argument('--test', action='store_true', help='Run a single test cycle instead of daemon mode')
    args = parser.parse_args()
    
    try:
        if args.test:
            asyncio.run(main_test())
        else:
            asyncio.run(main_daemon())
    except KeyboardInterrupt:
        logger.info('\nEmergency shutdown initiated.')
