"""Background task runner for security.txt scanning jobs."""

import json
import os
import re
import subprocess
import threading
import time
import logging
import requests

from bot.utils import (
    ensure_tmp_dir, clean_domain, generate_results_file, TEMP_DIR,
    get_memory_mb, force_gc, h
)

logger = logging.getLogger(__name__)

# Global job state
job_state = {
    "status": "idle",       # idle | downloading | running | completed | error | stopped
    "started_at": None,
    "total_domains": 0,
    "scanned": 0,
    "bounty_found": 0,
    "vdp_found": 0,
    "maybe_found": 0,
    "expired_skipped": 0,
    "elapsed": 0,
    "source": "",
    "results_file": None,
    "error": None,
}

# Current subprocess
_current_process = None
_job_thread = None
_stop_event = threading.Event()

# Callback function to send messages to Telegram
_message_callback = None

# Live status message tracking
_status_message_id = None
_last_status_update = 0
_temp_message_ids = []  # Track temporary messages to delete

# Incremental results file handle
_incremental_file = None
_incremental_lock = threading.Lock()

# Job start lock to prevent race conditions
_job_start_lock = threading.Lock()


def set_message_callback(callback):
    """Set the callback function for sending Telegram messages."""
    global _message_callback
    _message_callback = callback


def set_status_message_id(msg_id):
    """Set the status message ID for live updates."""
    global _status_message_id
    _status_message_id = msg_id


def add_temp_message_id(msg_id):
    """Add a temporary message ID to be deleted later."""
    global _temp_message_ids
    if msg_id:
        _temp_message_ids.append(msg_id)


def get_state() -> dict:
    """Get current job state with computed elapsed time."""
    state = job_state.copy()
    if state["started_at"] and state["status"] == "running":
        state["elapsed"] = time.time() - state["started_at"]
    return state


def get_results() -> dict:
    """Get collected results from incremental file."""
    inc_file = os.path.join(TEMP_DIR, "results_incremental.jsonl")
    
    bounty = []
    vdp = []
    maybe = []
    
    if os.path.exists(inc_file):
        # Lock file access to prevent race with writer
        with _incremental_lock:
            try:
                with open(inc_file, 'r', encoding='utf-8') as f:
                    for line in f:
                        try:
                            item = json.loads(line.strip())
                            tier = item.get('_tier', 'trash')
                            if tier == 'bounty':
                                bounty.append(item)
                            elif tier == 'vdp':
                                vdp.append(item)
                            elif tier == 'maybe':
                                maybe.append(item)
                        except json.JSONDecodeError:
                            continue
            except Exception as e:
                logger.error(f"Failed to read incremental file: {e}")
    
    return {
        "bounty": bounty,
        "vdp": vdp,
        "maybe": maybe,
        "total_scanned": job_state.get("scanned", 0),
        "bounty_count": len(bounty),
        "vdp_count": len(vdp),
        "maybe_count": len(maybe),
    }


def is_running() -> bool:
    """Check if a job is currently running."""
    return job_state["status"] in ("running", "downloading")


def stop_job():
    """Stop the current running job."""
    global _current_process
    _stop_event.set()
    if _current_process and _current_process.poll() is None:
        try:
            _current_process.terminate()
            _current_process.wait(timeout=5)
        except Exception:
            try:
                _current_process.kill()
            except Exception:
                pass
    job_state["status"] = "stopped"
    _close_incremental_file()


def _reset_state():
    """Reset all state for a new job."""
    global _current_process, _status_message_id, _temp_message_ids
    _stop_event.clear()
    _current_process = None
    _status_message_id = None
    _temp_message_ids = []
    
    job_state.update({
        "status": "idle",
        "started_at": None,
        "total_domains": 0,
        "scanned": 0,
        "bounty_found": 0,
        "vdp_found": 0,
        "maybe_found": 0,
        "expired_skipped": 0,
        "elapsed": 0,
        "source": "",
        "results_file": None,
        "error": None,
    })
    
    # Remove old incremental file
    inc_file = os.path.join(TEMP_DIR, "results_incremental.jsonl")
    try:
        if os.path.exists(inc_file):
            os.remove(inc_file)
    except OSError:
        pass
    
    # Force GC
    force_gc()


def _open_incremental_file():
    """Open incremental results file for writing."""
    global _incremental_file
    ensure_tmp_dir()
    inc_path = os.path.join(TEMP_DIR, "results_incremental.jsonl")
    _incremental_file = open(inc_path, 'a', encoding='utf-8')


def _close_incremental_file():
    """Close incremental results file."""
    global _incremental_file
    if _incremental_file:
        try:
            _incremental_file.close()
        except Exception:
            pass
        _incremental_file = None


def _write_result_to_disk(result: dict, tier: str):
    """Write a result to the incremental file on disk."""
    with _incremental_lock:
        if _incremental_file:
            try:
                item = result.copy()
                item['_tier'] = tier
                _incremental_file.write(json.dumps(item, ensure_ascii=False) + '\n')
                _incremental_file.flush()
            except Exception as e:
                logger.error(f"Failed to write incremental result: {e}")


def _send_msg(text: str, parse_mode: str = "HTML"):
    """Queue a message to be sent via Telegram."""
    if _message_callback:
        try:
            return _message_callback(text, parse_mode)
        except Exception as e:
            logger.error(f"Failed to send message: {e}")
            return None


def _delete_msg(msg_id: int):
    """Delete a message via Telegram."""
    if _message_callback and msg_id:
        try:
            _message_callback("", "HTML", delete_msg_id=msg_id)
        except Exception as e:
            logger.error(f"Failed to delete message {msg_id}: {e}")


def _update_status_msg(text: str):
    """Update the live status message (edit existing message) with rate limit handling."""
    if _message_callback and _status_message_id:
        try:
            _message_callback(text, "HTML", edit_msg_id=_status_message_id)
        except Exception as e:
            error_str = str(e).lower()
            if "flood" in error_str or "retry" in error_str or "too many requests" in error_str:
                # Rate limited - skip this update, will try next time
                logger.warning(f"Telegram rate limit hit, skipping status update: {e}")
            else:
                logger.error(f"Failed to update status message: {e}")


def _cleanup_messages():
    """Delete temporary messages and status message for clean workflow."""
    global _temp_message_ids, _status_message_id
    
    # Delete all temporary messages
    for msg_id in _temp_message_ids:
        _delete_msg(msg_id)
    _temp_message_ids = []
    
    # Delete status message
    if _status_message_id:
        _delete_msg(_status_message_id)
        _status_message_id = None


def _download_tranco(url: str) -> str | None:
    """Download Tranco list and extract domains. Streams directly to file."""
    ensure_tmp_dir()
    temp_file = os.path.join(TEMP_DIR, "domains_temp.txt")
    domains_file = os.path.join(TEMP_DIR, "domains.txt")

    try:
        logger.info(f"Downloading Tranco list from {url}")
        resp = requests.get(url, timeout=120, stream=True)
        resp.raise_for_status()

        count = 0

        # Stream directly to temp file — NO in-memory dedup (Go analyzer handles it)
        with open(temp_file, 'w', encoding='utf-8') as f:
            for line in resp.iter_lines(decode_unicode=True):
                if _stop_event.is_set():
                    logger.info("Download stopped by user")
                    try:
                        os.remove(temp_file)
                    except:
                        pass
                    return None  # Return None on stop
                
                if not line:
                    continue
                # Tranco format: rank,domain
                parts = line.strip().split(',')
                if len(parts) >= 2:
                    domain = clean_domain(parts[1])
                else:
                    domain = clean_domain(parts[0])

                if not domain:
                    continue

                f.write(domain + '\n')
                count += 1

        # Atomic rename (only if complete)
        os.rename(temp_file, domains_file)
        force_gc()

        job_state["total_domains"] = count
        logger.info(f"Downloaded {count} domains (streamed to file)")
        return domains_file

    except Exception as e:
        logger.error(f"Failed to download Tranco list: {e}")
        try:
            os.remove(temp_file)
        except:
            pass
        job_state["error"] = str(e)
        return None


def _process_custom_file(file_path: str) -> str | None:
    """Process a custom domains file, clean domains, return path."""
    ensure_tmp_dir()
    temp_file = os.path.join(TEMP_DIR, "domains_temp.txt")
    clean_file = os.path.join(TEMP_DIR, "domains.txt")

    try:
        count = 0

        # Stream processing — NO in-memory dedup (Go analyzer handles it)
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as fin, \
             open(temp_file, 'w', encoding='utf-8') as fout:
            for line in fin:
                if _stop_event.is_set():
                    logger.info("File processing stopped by user")
                    try:
                        os.remove(temp_file)
                    except:
                        pass
                    return None
                
                domain = clean_domain(line)
                if not domain:
                    continue
                fout.write(domain + '\n')
                count += 1

        # Atomic rename (only if complete)
        os.rename(temp_file, clean_file)
        force_gc()

        job_state["total_domains"] = count
        logger.info(f"Processed {count} domains from custom file")
        return clean_file

    except Exception as e:
        logger.error(f"Failed to process custom file: {e}")
        try:
            os.remove(temp_file)
        except:
            pass
        job_state["error"] = str(e)
        return None


def _run_analyzer(domains_file: str):
    """Run the Go analyzer subprocess and process results."""
    global _current_process, _last_status_update

    # Find the analyzer binary
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    analyzer_path = os.path.join(base_dir, "bin", "analyzer")

    # Also check current directory
    if not os.path.exists(analyzer_path):
        analyzer_path = os.path.join(base_dir, "analyzer", "analyzer")
    if not os.path.exists(analyzer_path):
        # Try without path (might be in PATH)
        analyzer_path = "analyzer"

    # Reduced workers for 512MB Render free tier
    cmd = [analyzer_path, "-workers", "25", "-timeout", "5"]

    # Open incremental file for results
    _open_incremental_file()

    try:
        with open(domains_file, 'r') as stdin_file:
            _current_process = subprocess.Popen(
                cmd,
                stdin=stdin_file,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1,
                universal_newlines=True
            )

        # Read stderr in separate thread for progress
        def _read_stderr():
            try:
                for line in _current_process.stderr:
                    if _stop_event.is_set():
                        break
                    line = line.strip()
                    if line.startswith("[PROGRESS]"):
                        # Parse: [PROGRESS] 500/10000 scanned | ...
                        match = re.search(r'(\d+)/(\d+)\s+scanned', line)
                        if match:
                            job_state["scanned"] = int(match.group(1))
                            job_state["total_domains"] = max(
                                job_state["total_domains"], int(match.group(2))
                            )
                        # Parse bounty/vdp/maybe/expired counts
                        b_match = re.search(r'bounty:(\d+)', line)
                        v_match = re.search(r'vdp:(\d+)', line)
                        m_match = re.search(r'maybe:(\d+)', line)
                        e_match = re.search(r'expired:(\d+)', line)
                        if b_match:
                            job_state["bounty_found"] = int(b_match.group(1))
                        if v_match:
                            job_state["vdp_found"] = int(v_match.group(1))
                        if m_match:
                            job_state["maybe_found"] = int(m_match.group(1))
                        if e_match:
                            job_state["expired_skipped"] = int(e_match.group(1))
                    elif line.startswith("[DONE]"):
                        match = re.search(r'(\d+)\s+scanned', line)
                        if match:
                            job_state["scanned"] = int(match.group(1))
            except Exception as e:
                logger.error(f"Error reading stderr: {e}")

        stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
        stderr_thread.start()

        # Read stdout for JSON results
        last_gc_time = time.time()
        _last_status_update = time.time()

        for line in _current_process.stdout:
            if _stop_event.is_set():
                break

            line = line.strip()
            if not line:
                continue

            try:
                result = json.loads(line)
            except json.JSONDecodeError:
                continue

            tier = result.get("tier", "trash")

            # Write ALL results to disk (no filtering, no memory storage)
            _write_result_to_disk(result, tier)

            # Update live status message every 10 seconds (faster updates)
            now = time.time()
            if now - _last_status_update >= 10:
                _last_status_update = now
                from bot.utils import format_progress
                state = get_state()
                state["elapsed"] = now - (job_state.get("started_at") or now)
                _update_status_msg(format_progress(state))

            # Periodic GC every 30 seconds to keep memory in check
            if now - last_gc_time > 30:
                last_gc_time = now
                force_gc()
                mem = get_memory_mb()
                if mem > 0:
                    logger.info(f"Memory usage: {mem:.0f}MB")

        # Wait for process to finish
        _current_process.wait()
        stderr_thread.join(timeout=10)

        # Close incremental file
        _close_incremental_file()

    except FileNotFoundError:
        error_msg = (
            "Go analyzer binary not found! "
            "Make sure it's built and placed at bin/analyzer"
        )
        logger.error(error_msg)
        job_state["error"] = error_msg
        _close_incremental_file()
        raise
    except Exception as e:
        logger.error(f"Analyzer error: {e}")
        job_state["error"] = str(e)
        _close_incremental_file()
        raise


def start_hunt_job(url: str):
    """Start a hunting job with Tranco URL in background thread."""
    global _job_thread

    # Atomic check-and-start with lock to prevent race conditions
    with _job_start_lock:
        if is_running():
            _send_msg("⚠️ A job is already running! Use /stop first.")
            return
        # Set status immediately while holding lock
        job_state["status"] = "downloading"

    def _run():
        _reset_state()
        job_state["status"] = "downloading"
        job_state["started_at"] = time.time()
        job_state["source"] = url

        # Send initial "Downloading" message (will be deleted)
        downloading_msg_id = _send_msg(
            "📥 <b>Downloading domain list...</b>\n"
            f"🔗 Source: Tranco List\n"
            "⏳ Please wait..."
        )
        if downloading_msg_id:
            add_temp_message_id(downloading_msg_id)

        domains_file = _download_tranco(url)
        if not domains_file:
            job_state["status"] = "error" if not _stop_event.is_set() else "stopped"
            # Delete temp messages
            _cleanup_messages()
            if _stop_event.is_set():
                _send_msg("🛑 Job stopped during download.")
            else:
                _send_msg(f"❌ Failed to download: {h(job_state.get('error', 'Unknown error'))}")
            return

        total = job_state["total_domains"]
        
        # Delete temp messages and send live status message (pinned)
        _cleanup_messages()
        
        status_msg_id = _send_msg(
            f"✅ <b>Download Complete!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📁 {total:,} domains loaded\n"
            f"🔍 Starting security.txt scan...\n"
            f"⚡ Workers: 25 concurrent\n"
            f"⏱ This may take a while."
        )
        if status_msg_id:
            set_status_message_id(status_msg_id)

        job_state["status"] = "running"

        try:
            _run_analyzer(domains_file)
        except Exception as e:
            if not _stop_event.is_set():
                job_state["status"] = "error"
                _update_status_msg(f"❌ Error: {h(str(e))}")
                return

        if _stop_event.is_set():
            job_state["status"] = "stopped"
            # Delete status message
            _cleanup_messages()
            # Send results file
            results_file = generate_results_file(get_results(), f"Tranco (stopped)")
            if _message_callback:
                _message_callback(f"__FILE__{results_file}", "file")
            # Auto-cleanup temp files
            from bot.utils import cleanup_temp_files
            cleanup_temp_files()
            force_gc()
            return

        # Generate results file from incremental file
        job_state["status"] = "completed"
        job_state["elapsed"] = time.time() - job_state["started_at"]

        results_file = generate_results_file(get_results(), f"Tranco ({url})")
        job_state["results_file"] = results_file

        # Delete status message
        _cleanup_messages()

        # Send results file
        if _message_callback:
            _message_callback(f"__FILE__{results_file}", "file")

        # Auto-cleanup temp files after sending
        from bot.utils import cleanup_temp_files
        cleanup_temp_files()
        
        force_gc()

    _job_thread = threading.Thread(target=_run, daemon=True)
    _job_thread.start()


def start_upload_job(file_path: str, temp_msg_id: int = None):
    """Start a hunting job with custom domains file."""
    global _job_thread

    # Atomic check-and-start with lock to prevent race conditions
    with _job_start_lock:
        if is_running():
            _send_msg("⚠️ A job is already running! Use /stop first.")
            return
        # Set status immediately while holding lock
        job_state["status"] = "downloading"

    def _run():
        _reset_state()
        job_state["status"] = "downloading"
        job_state["started_at"] = time.time()
        job_state["source"] = "Custom file upload"

        # Track temp message for deletion
        if temp_msg_id:
            add_temp_message_id(temp_msg_id)

        # Send initial "Processing" message (will be deleted)
        processing_msg_id = _send_msg(
            "📋 <b>Processing uploaded file...</b>\n"
            "🔍 Cleaning &amp; deduplicating domains..."
        )
        if processing_msg_id:
            add_temp_message_id(processing_msg_id)

        domains_file = _process_custom_file(file_path)
        if not domains_file:
            job_state["status"] = "error" if not _stop_event.is_set() else "stopped"
            # Delete temp messages
            _cleanup_messages()
            if _stop_event.is_set():
                _send_msg("🛑 Job stopped during file processing.")
            else:
                _send_msg(f"❌ Failed to process file: {h(job_state.get('error', 'Unknown'))}")
            return

        total = job_state["total_domains"]
        
        # Delete temp messages and send live status message (pinned)
        _cleanup_messages()
        
        status_msg_id = _send_msg(
            f"✅ <b>File Processed!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📁 {total:,} domains found\n"
            f"🔍 Starting security.txt scan...\n"
            f"⚡ Workers: 25 concurrent\n"
            f"⏱ This may take a while."
        )
        if status_msg_id:
            set_status_message_id(status_msg_id)

        job_state["status"] = "running"

        try:
            _run_analyzer(domains_file)
        except Exception as e:
            if not _stop_event.is_set():
                job_state["status"] = "error"
                _update_status_msg(f"❌ Error: {h(str(e))}")
                return

        if _stop_event.is_set():
            job_state["status"] = "stopped"
            # Delete status message
            _cleanup_messages()
            # Send results file
            results_file = generate_results_file(get_results(), "Custom file upload (stopped)")
            if _message_callback:
                _message_callback(f"__FILE__{results_file}", "file")
            # Auto-cleanup temp files
            from bot.utils import cleanup_temp_files
            cleanup_temp_files()
            force_gc()
            return

        # Generate results file from incremental file
        job_state["status"] = "completed"
        job_state["elapsed"] = time.time() - job_state["started_at"]

        results_file = generate_results_file(get_results(), "Custom file upload")
        job_state["results_file"] = results_file

        # Delete status message
        _cleanup_messages()

        # Send results file
        if _message_callback:
            _message_callback(f"__FILE__{results_file}", "file")

        # Auto-cleanup temp files after sending
        from bot.utils import cleanup_temp_files
        cleanup_temp_files()
        
        force_gc()

    _job_thread = threading.Thread(target=_run, daemon=True)
    _job_thread.start()
