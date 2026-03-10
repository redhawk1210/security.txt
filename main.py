"""
Security.txt Hunter Bot — Main Entry Point
Flask web service + Telegram bot running together on Render.com
"""

import os
import sys
import time
import logging
import threading

# Load .env file for local development (ignored on Render where env vars are set directly)
from dotenv import load_dotenv
load_dotenv()

from flask import Flask, jsonify
from telegram.ext import Application

from bot.handlers import setup_handlers
from bot import tasks

# ─── Logging ───────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("main")

# ─── Flask Web Service ─────────────────────────────────────
flask_app = Flask(__name__)
START_TIME = time.time()


@flask_app.route('/')
def index():
    return 'Security.txt Hunter Bot is alive! 🔥'


@flask_app.route('/health')
def health():
    state = tasks.get_state()
    return jsonify({
        "status": "ok",
        "uptime_seconds": int(time.time() - START_TIME),
        "bot_status": state.get("status", "idle"),
        "scanned": state.get("scanned", 0),
        "bounty_found": state.get("bounty_found", 0),
        "vdp_found": state.get("vdp_found", 0),
        "maybe_found": state.get("maybe_found", 0),
        "expired_skipped": state.get("expired_skipped", 0),
    })


def run_flask():
    """Run Flask in a daemon thread."""
    port = int(os.environ.get('PORT', 4000))
    logger.info(f"Flask web service starting on port {port}")
    flask_app.run(host='0.0.0.0', port=port, use_reloader=False)


# ─── Telegram Bot ──────────────────────────────────────────
async def _post_init(app: Application):
    """Post-initialization callback to set event loop reference."""
    import asyncio
    from bot import handlers
    
    # Get the running event loop (bot's actual loop)
    loop = asyncio.get_running_loop()
    handlers.set_event_loop(loop)


def start_bot():
    """Start the Telegram bot (blocking call)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN environment variable not set!")
        sys.exit(1)

    admin_id = os.environ.get("TELEGRAM_ADMIN_ID")
    if not admin_id:
        logger.warning("TELEGRAM_ADMIN_ID not set — bot will accept all users!")

    logger.info("Starting Telegram bot...")
    app = Application.builder().token(token).post_init(_post_init).build()
    setup_handlers(app)
    
    app.run_polling(drop_pending_updates=True)


# ─── Main ─────────────────────────────────────────────────
if __name__ == '__main__':
    logger.info("=" * 50)
    logger.info("Security.txt Hunter Bot Starting")
    logger.info("=" * 50)

    # Start Flask in background thread
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    # Start Telegram bot in main thread (blocking)
    start_bot()
