"""Utility functions for domain cleaning, result formatting, etc."""

import re
import os
import gc
import glob
import html
from datetime import datetime

TEMP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tmp")

# Max results to keep in memory per category
MAX_RESULTS_IN_MEMORY = 25


def ensure_tmp_dir():
    """Create tmp directory if it doesn't exist."""
    os.makedirs(TEMP_DIR, exist_ok=True)
    return TEMP_DIR


def clean_domain(line: str) -> str | None:
    """Clean any format to pure domain name."""
    line = line.strip()
    if not line or line.startswith('#'):
        return None
    # Remove protocol
    line = re.sub(r'^https?://', '', line)
    # Remove path
    line = line.split('/')[0]
    # Remove port
    line = line.split(':')[0]
    # Lowercase
    line = line.lower().strip()
    # Basic validation
    if '.' not in line or len(line) < 4:
        return None
    # Remove leading/trailing dots
    line = line.strip('.')
    return line


def get_memory_mb() -> float:
    """Get current process memory usage in MB."""
    try:
        # Linux (Render.com)
        import resource
        usage = resource.getrusage(resource.RUSAGE_SELF)
        return usage.ru_maxrss / 1024  # Linux returns KB
    except (ImportError, AttributeError):
        pass
    try:
        # Windows fallback
        import psutil
        process = psutil.Process(os.getpid())
        return process.memory_info().rss / (1024 * 1024)
    except ImportError:
        return 0.0


def force_gc():
    """Force garbage collection to free memory."""
    gc.collect()


def make_progress_bar(current: int, total: int, width: int = 15) -> str:
    """Create a text progress bar."""
    if total <= 0:
        return "░" * width
    pct = min(current / total, 1.0)
    filled = int(width * pct)
    empty = width - filled
    bar = "█" * filled + "░" * empty
    return bar


def h(text: str) -> str:
    """Escape text for HTML. Short alias for html.escape."""
    if not text:
        return ""
    return html.escape(str(text))


def format_bounty_msg(result: dict) -> str:
    """Format a bounty result for Telegram message — HTML format."""
    domain = h(result.get('domain', 'unknown'))
    sec_url = f"https://{domain}/.well-known/security.txt"

    lines = [
        "🔥🔥🔥 <b>BOUNTY FOUND!</b> 🔥🔥🔥",
        "━━━━━━━━━━━━━━━━━━━━",
        f"🌐 <b>Domain:</b> <code>{domain}</code>",
        f"🔗 <b>URL:</b> {h(sec_url)}",
    ]
    if result.get('contact'):
        lines.append(f"📧 <b>Contact:</b> {h(result['contact'])}")
    if result.get('policy'):
        lines.append(f"📋 <b>Policy:</b> {h(result['policy'])}")
    if result.get('hiring'):
        lines.append(f"💼 <b>Hiring:</b> {h(result['hiring'])}")
    if result.get('expires'):
        lines.append(f"⏰ <b>Expires:</b> {h(result['expires'])}")

    # Show raw security.txt content (truncated to 400 chars)
    raw = result.get('raw', '').strip()
    if raw:
        raw_truncated = raw[:400] + ('...' if len(raw) > 400 else '')
        lines.append(f"\n📄 <b>security.txt:</b>\n<pre>{h(raw_truncated)}</pre>")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


def format_vdp_msg(result: dict) -> str:
    """Format a VDP result for Telegram message — HTML format."""
    domain = h(result.get('domain', 'unknown'))
    sec_url = f"https://{domain}/.well-known/security.txt"

    lines = [
        "✅ <b>VDP Found!</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"🌐 <b>Domain:</b> <code>{domain}</code>",
        f"🔗 <b>URL:</b> {h(sec_url)}",
    ]
    if result.get('contact'):
        lines.append(f"📧 <b>Contact:</b> {h(result['contact'])}")
    if result.get('policy'):
        lines.append(f"📋 <b>Policy:</b> {h(result['policy'])}")

    # Show raw security.txt content (truncated to 300 chars)
    raw = result.get('raw', '').strip()
    if raw:
        raw_truncated = raw[:300] + ('...' if len(raw) > 300 else '')
        lines.append(f"\n📄 <b>security.txt:</b>\n<pre>{h(raw_truncated)}</pre>")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


def format_progress(state: dict) -> str:
    """Format progress status message with visual progress bar — HTML format."""
    total = state.get('total_domains', 0)
    scanned = state.get('scanned', 0)
    pct = (scanned / total * 100) if total > 0 else 0
    elapsed = state.get('elapsed', 0)
    elapsed_str = format_duration(elapsed)

    # Speed calculation
    speed = scanned / max(elapsed, 1)

    # ETA
    if scanned > 0 and total > scanned:
        rate = scanned / max(elapsed, 1)
        remaining = (total - scanned) / max(rate, 0.01)
        eta_str = format_duration(remaining)
    else:
        eta_str = "calculating..."

    # Memory
    mem_mb = get_memory_mb()
    mem_str = f"{mem_mb:.0f}MB" if mem_mb > 0 else "N/A"

    # Progress bar
    bar = make_progress_bar(scanned, total)

    status = state.get('status', 'UNKNOWN').upper()
    status_emoji = {
        'RUNNING': '🟢',
        'DOWNLOADING': '📥',
        'COMPLETED': '✅',
        'ERROR': '❌',
        'STOPPED': '🛑',
        'IDLE': '💤',
    }.get(status, '🔵')

    expired_skipped = state.get('expired_skipped', 0)
    
    return (
        f"{status_emoji} <b>Job Status: {h(status)}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <code>{bar}</code> {pct:.1f}%\n"
        f"📁 Total: {total:,} domains\n"
        f"🔍 Scanned: {scanned:,}\n"
        f"🔥 Bounty: {state.get('bounty_found', 0)}\n"
        f"✅ VDP: {state.get('vdp_found', 0)}\n"
        f"⚠️ Maybe: {state.get('maybe_found', 0)}\n"
        f"⏰ Expired (filtered): {expired_skipped}\n"
        f"⚡ Speed: {speed:.0f} domains/sec\n"
        f"⏱ Elapsed: {h(elapsed_str)}\n"
        f"⏳ ETA: ~{h(eta_str)}\n"
        f"💾 Memory: {h(mem_str)}/512MB\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )


def format_duration(seconds: float) -> str:
    """Format seconds to human readable duration."""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    secs = seconds % 60
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours = minutes // 60
    mins = minutes % 60
    return f"{hours}h {mins}m {secs}s"


def generate_results_file(results: dict, source: str) -> str:
    """Generate the final results .txt file and return its path.
    
    Reads from database (already fetched in results dict).
    """
    ensure_tmp_dir()
    now = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    filepath = os.path.join(TEMP_DIR, f"results_{now}.txt")

    bounty = results.get('bounty', [])
    vdp = results.get('vdp', [])
    maybe = results.get('maybe', [])
    total_scanned = results.get('total_scanned', 0)
    
    # Get actual counts from DB
    bounty_count = results.get('bounty_count', len(bounty))
    vdp_count = results.get('vdp_count', len(vdp))
    maybe_count = results.get('maybe_count', len(maybe))

    with open(filepath, 'w', encoding='utf-8') as f:
        f.write("=" * 55 + "\n")
        f.write("🔥 Security.txt Hunter — Results Report\n")
        f.write(f"📅 Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"📌 Source: {source}\n")
        f.write(f"📁 Total Scanned: {total_scanned:,}\n")
        f.write(f"🔥 Bounty: {bounty_count} | ✅ VDP: {vdp_count} | ⚠️ Maybe: {maybe_count}\n")
        f.write("=" * 55 + "\n\n")

        # Bounty
        f.write(f"🔥 BUG BOUNTY PROGRAMS ({bounty_count} found)\n")
        f.write("=" * 55 + "\n")
        for i, r in enumerate(bounty, 1):
            f.write(f"\n{i}. {r['domain']}\n")
            if r.get('contact'):
                f.write(f"   📧 Contact: {r['contact']}\n")
            if r.get('policy'):
                f.write(f"   📋 Policy: {r['policy']}\n")
            if r.get('hiring'):
                f.write(f"   💼 Hiring: {r['hiring']}\n")
            f.write(f"   🔗 URL: https://{r['domain']}/.well-known/security.txt\n")
            raw = r.get('raw', '').strip()
            if raw:
                f.write(f"   --- security.txt content ---\n")
                for line in raw.split('\n')[:30]:
                    f.write(f"   {line}\n")
                f.write(f"   --- end ---\n")

        f.write("\n\n")

        # VDP
        f.write(f"✅ VDP PROGRAMS ({vdp_count} found)\n")
        f.write("=" * 55 + "\n")
        for i, r in enumerate(vdp, 1):
            f.write(f"\n{i}. {r['domain']}\n")
            if r.get('contact'):
                f.write(f"   📧 Contact: {r['contact']}\n")
            if r.get('policy'):
                f.write(f"   📋 Policy: {r['policy']}\n")
            f.write(f"   🔗 URL: https://{r['domain']}/.well-known/security.txt\n")
            raw = r.get('raw', '').strip()
            if raw:
                f.write(f"   --- security.txt content ---\n")
                for line in raw.split('\n')[:30]:
                    f.write(f"   {line}\n")
                f.write(f"   --- end ---\n")

        f.write("\n\n")

        # Maybe
        f.write(f"⚠️ MAYBE ({maybe_count} found)\n")
        f.write("=" * 55 + "\n")
        for i, r in enumerate(maybe, 1):
            f.write(f"\n{i}. {r['domain']}\n")
            if r.get('contact'):
                f.write(f"   📧 Contact: {r['contact']}\n")
            if r.get('policy'):
                f.write(f"   📋 Policy: {r['policy']}\n")
            f.write(f"   🔗 URL: https://{r['domain']}/.well-known/security.txt\n")

    return filepath


def cleanup_temp_files() -> int:
    """Delete all temp files. Returns count of deleted files."""
    count = 0
    if os.path.exists(TEMP_DIR):
        for f in glob.glob(os.path.join(TEMP_DIR, "*")):
            try:
                os.remove(f)
                count += 1
            except OSError:
                pass
    force_gc()
    return count
