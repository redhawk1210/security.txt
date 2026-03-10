"""Telegram bot command handlers — HTML format, auto-pin, fast response."""

import os
import logging

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

from bot import tasks
from bot.utils import (
    format_progress, cleanup_temp_files, h, ensure_tmp_dir,
    get_memory_mb
)

logger = logging.getLogger(__name__)

ADMIN_ID = int(os.environ.get("TELEGRAM_ADMIN_ID", "0"))


def admin_only(func):
    """Decorator to restrict commands to admin user only."""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if ADMIN_ID and user_id != ADMIN_ID:
            await update.message.reply_text("⛔ Unauthorized. This bot is private.")
            return
        return await func(update, context)
    return wrapper


# Store the bot application reference for sending messages from tasks
_app_ref = None
_chat_id = None
_event_loop = None  # Store event loop reference


def set_event_loop(loop):
    """Set the event loop reference for thread-safe messaging."""
    global _event_loop
    _event_loop = loop
    logger.info("Event loop reference set for thread-safe messaging")


def _send_from_task(text: str, parse_mode: str = "HTML", edit_msg_id: int = None, delete_msg_id: int = None):
    """Callback used by tasks.py to send messages to Telegram.
    Uses HTML format — no more MarkdownV2 escaping nightmares.
    Supports editing existing messages for live status updates.
    Supports deleting messages for clean workflow.
    Thread-safe implementation for background tasks.
    """
    import asyncio

    if not _app_ref or not _chat_id:
        logger.warning("No bot reference or chat_id set")
        return None

    async def _do_send():
        try:
            if delete_msg_id:
                # Delete a message
                try:
                    await _app_ref.bot.delete_message(
                        chat_id=_chat_id,
                        message_id=delete_msg_id
                    )
                except Exception as e:
                    logger.warning(f"Failed to delete message {delete_msg_id}: {e}")
                return None
            elif parse_mode == "file" and text.startswith("__FILE__"):
                file_path = text.replace("__FILE__", "")
                if os.path.exists(file_path):
                    with open(file_path, 'rb') as f:
                        await _app_ref.bot.send_document(
                            chat_id=_chat_id,
                            document=f,
                            caption="📄 Security.txt Hunter — Results Report 🔥"
                        )
                return None
            elif edit_msg_id:
                # Edit existing message (for live status updates)
                msg = await _app_ref.bot.edit_message_text(
                    chat_id=_chat_id,
                    message_id=edit_msg_id,
                    text=text,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
                return msg.message_id if msg else None
            else:
                # Send new message
                msg = await _app_ref.bot.send_message(
                    chat_id=_chat_id,
                    text=text,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
                return msg.message_id if msg else None
        except Exception as e:
            logger.error(f"Failed to send/edit message: {e}")
            # Fallback: send as plain text if HTML fails
            if parse_mode != "file" and parse_mode is not None and not edit_msg_id and not delete_msg_id:
                try:
                    import re
                    clean = re.sub(r'<[^>]+>', '', text)
                    msg = await _app_ref.bot.send_message(
                        chat_id=_chat_id,
                        text=clean,
                        disable_web_page_preview=True,
                    )
                    return msg.message_id if msg else None
                except Exception as e2:
                    logger.error(f"Plain text fallback also failed: {e2}")
            return None

    # Thread-safe event loop handling
    try:
        # Use stored event loop reference
        loop = _event_loop
        
        if loop and not loop.is_closed():
            # Schedule in the bot's event loop (thread-safe)
            future = asyncio.run_coroutine_threadsafe(_do_send(), loop)
            try:
                return future.result(timeout=10)
            except Exception as e:
                logger.error(f"Future result error: {e}")
                return None
        else:
            # No valid loop - log and skip
            logger.warning("No valid event loop available, skipping message")
            return None
            
    except Exception as e:
        logger.error(f"Event loop error: {e}")
        return None


async def _pin_message(msg):
    """Pin a message silently (no notification)."""
    try:
        await msg.pin(disable_notification=True)
    except Exception as e:
        logger.warning(f"Failed to pin message: {e}")


@admin_only
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /start command."""
    global _chat_id
    _chat_id = update.effective_chat.id

    await update.message.reply_text(
        "🔥 <b>Security.txt Hunter Bot</b> 🔥\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🎯 <b>Find Bug Bounty &amp; VDP programs</b> by scanning\n"
        "<code>security.txt</code> files across the internet.\n\n"
        "⚡ <b>Features:</b>\n"
        "• Scans 100K+ domains at blazing speed\n"
        "• Smart classification (Bounty/VDP/Maybe)\n"
        "• Live status updates (auto-refresh)\n"
        "• Duplicate domain filtering\n"
        "• Memory-optimized for free hosting\n\n"
        "📌 <b>Commands:</b>\n"
        "┏━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "┃ /hunt <code>&lt;url&gt;</code> — Scan Tranco list\n"
        "┃ /upload — Upload custom domains\n"
        "┃ /status — Check scan progress\n"
        "┃ /stop — Stop current scan\n"
        "┃ /results — Get latest results\n"
        "┃ /memory — Check memory usage\n"
        "┃ /cleanup — Clean temp files\n"
        "┃ /help — Show this message\n"
        "┗━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🚀 <b>Quick Start:</b>\n"
        "<code>/hunt https://tranco-list.eu/download/X54JW/10000</code>",
        parse_mode="HTML"
    )


@admin_only
async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /help command."""
    await start_cmd(update, context)


@admin_only
async def hunt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /hunt <url> command."""
    global _chat_id
    _chat_id = update.effective_chat.id

    if not context.args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b>\n"
            "<code>/hunt &lt;tranco_list_url&gt;</code>\n\n"
            "📌 <b>Example:</b>\n"
            "<code>/hunt https://tranco-list.eu/download/X54JW/10000</code>\n\n"
            "💡 Get Tranco lists from: tranco-list.eu",
            parse_mode="HTML"
        )
        return

    if tasks.is_running():
        await update.message.reply_text("⚠️ A job is already running! Use /stop first.")
        return

    url = context.args[0]

    # Validate URL
    if not url.startswith("http"):
        await update.message.reply_text("⚠️ Please provide a valid URL starting with http:// or https://")
        return

    # Set message callback
    tasks.set_message_callback(_send_from_task)

    # Start the job
    tasks.start_hunt_job(url)


@admin_only
async def upload_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /upload command."""
    global _chat_id
    _chat_id = update.effective_chat.id

    if tasks.is_running():
        await update.message.reply_text("⚠️ A job is already running! Use /stop first.")
        return

    await update.message.reply_text(
        "📎 <b>Upload a domains file</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "Send me a <code>.txt</code> file with one domain per line.\n\n"
        "✅ <b>Supported formats:</b>\n"
        "• <code>example.com</code>\n"
        "• <code>https://example.com</code>\n"
        "• <code>http://example.com/path</code>\n\n"
        "🔄 All formats cleaned &amp; deduplicated automatically!",
        parse_mode="HTML"
    )


@admin_only
async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle uploaded document files."""
    global _chat_id
    _chat_id = update.effective_chat.id

    if tasks.is_running():
        await update.message.reply_text("⚠️ A job is already running! Use /stop first.")
        return

    document = update.message.document
    if not document:
        return

    # Download the file
    ensure_tmp_dir()
    file = await context.bot.get_file(document.file_id)
    file_path = os.path.join(ensure_tmp_dir(), "uploaded_domains.txt")
    await file.download_to_drive(file_path)

    # Send temporary "File received" message (will be deleted)
    temp_msg = await update.message.reply_text(
        f"📥 <b>File received:</b> <code>{h(document.file_name)}</code>\n"
        f"📦 Size: {document.file_size:,} bytes",
        parse_mode="HTML"
    )

    # Set message callback
    tasks.set_message_callback(_send_from_task)

    # Start the job (pass temp message ID for deletion)
    tasks.start_upload_job(file_path, temp_msg.message_id)


@admin_only
async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /status command — auto-pins the response."""
    state = tasks.get_state()

    if state["status"] == "idle":
        await update.message.reply_text(
            "💤 <b>No job running</b>\n\n"
            "Use /hunt or /upload to start scanning!",
            parse_mode="HTML"
        )
        return

    # If job is running and live status message exists, don't spam
    if tasks._status_message_id and state["status"] in ("running", "downloading"):
        await update.message.reply_text(
            "ℹ️ <b>Status message is already live-updating!</b>\n\n"
            "Check the pinned message above for real-time progress.\n"
            "It auto-updates every 10 seconds.",
            parse_mode="HTML"
        )
        return

    import time
    if state["started_at"]:
        state["elapsed"] = time.time() - state["started_at"]

    msg = await update.message.reply_text(
        format_progress(state),
        parse_mode="HTML"
    )

    # Auto-pin status message so it stays visible
    await _pin_message(msg)


@admin_only
async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /stop command."""
    if not tasks.is_running():
        await update.message.reply_text("💤 No job is currently running.")
        return

    tasks.stop_job()
    await update.message.reply_text(
        "🛑 <b>Stopping current job...</b>\n"
        "Results collected so far will be saved.",
        parse_mode="HTML"
    )


@admin_only
async def results_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /results command."""
    state = tasks.get_state()
    results = tasks.get_results()

    bounty_count = results.get('bounty_count', 0)
    vdp_count = results.get('vdp_count', 0)
    maybe_count = results.get('maybe_count', 0)
    
    if bounty_count == 0 and vdp_count == 0 and maybe_count == 0:
        await update.message.reply_text(
            "📭 <b>No results yet</b>\n\n"
            "Start a hunt with /hunt or /upload",
            parse_mode="HTML"
        )
        return

    total = results.get('total_scanned', 0)

    # Summary
    summary = (
        f"📊 <b>Results Summary</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🔥 Bug Bounty: <b>{bounty_count}</b>\n"
        f"✅ VDP: <b>{vdp_count}</b>\n"
        f"⚠️ Maybe: <b>{maybe_count}</b>\n"
        f"📁 Total Scanned: {total:,}\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )
    msg = await update.message.reply_text(summary, parse_mode="HTML")
    await _pin_message(msg)

    # Send file if it exists
    results_file = state.get("results_file")
    if results_file and os.path.exists(results_file):
        with open(results_file, 'rb') as f:
            await update.message.reply_document(
                document=f,
                caption="📄 Security.txt Hunter — Results Report 🔥"
            )
    else:
        # Generate a new one
        from bot.utils import generate_results_file
        source = state.get("source", "Unknown")
        results_file = generate_results_file(results, source)
        with open(results_file, 'rb') as f:
            await update.message.reply_document(
                document=f,
                caption="📄 Security.txt Hunter — Results Report 🔥"
            )


@admin_only
async def memory_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /memory command — show current memory usage."""
    mem = get_memory_mb()
    results = tasks.get_results()

    bounty_count = results.get('bounty_count', 0)
    vdp_count = results.get('vdp_count', 0)
    maybe_count = results.get('maybe_count', 0)

    if mem > 0:
        bar_width = 20
        pct = min(mem / 512, 1.0)
        filled = int(bar_width * pct)
        empty = bar_width - filled
        bar = "█" * filled + "░" * empty

        status = "🟢 OK" if mem < 300 else ("🟡 Warning" if mem < 400 else "🔴 Critical")

        await update.message.reply_text(
            f"💾 <b>Memory Usage</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<code>{bar}</code> {pct*100:.0f}%\n"
            f"📊 Used: {mem:.0f}MB / 512MB\n"
            f"📌 Status: {status}\n\n"
            f"<b>Results Found:</b>\n"
            f"🔥 Bounty: {bounty_count}\n"
            f"✅ VDP: {vdp_count}\n"
            f"⚠️ Maybe: {maybe_count}\n"
            f"━━━━━━━━━━━━━━━━━━━━",
            parse_mode="HTML"
        )
    else:
        await update.message.reply_text(
            "💾 Memory tracking not available on this platform.",
        )


@admin_only
async def cleanup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /cleanup command."""
    if tasks.is_running():
        await update.message.reply_text("⚠️ Cannot clean up while a job is running. Use /stop first.")
        return

    # Cleanup temp files
    count = cleanup_temp_files()
    
    mem = get_memory_mb()
    mem_str = f"{mem:.0f}MB" if mem > 0 else "N/A"

    await update.message.reply_text(
        f"🧹 <b>Cleanup Complete!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🗑 Temp files deleted: {count}\n"
        f"💾 Memory: {h(mem_str)}",
        parse_mode="HTML"
    )



def setup_handlers(app: Application):
    """Register all handlers with the application."""
    global _app_ref, _event_loop
    _app_ref = app
    
    # Event loop will be set via set_event_loop() after bot starts
    logger.info("Handlers registered, event loop will be set after bot starts")

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("hunt", hunt_cmd))
    app.add_handler(CommandHandler("upload", upload_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler("results", results_cmd))
    app.add_handler(CommandHandler("memory", memory_cmd))
    app.add_handler(CommandHandler("cleanup", cleanup_cmd))

    # Handle document uploads
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))


