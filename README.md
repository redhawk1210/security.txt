# 🔥 Security.txt Hunter Bot

Telegram bot that discovers **Bug Bounty** and **VDP** (Vulnerability Disclosure Policy) programs by mass-scanning `/.well-known/security.txt` files across the internet.

## Architecture

- **Go Analyzer** — Concurrent HTTP fetcher with 200 goroutines for blazing speed
- **Python Bot** — Telegram bot with real-time notifications + Flask web service
- **Docker** — Multi-stage build, deployable on Render.com free tier

## Quick Start

### 1. Environment Variables

```bash
export TELEGRAM_BOT_TOKEN="your-bot-token"
export TELEGRAM_ADMIN_ID="your-telegram-user-id"
```

### 2. Local Development

```bash
# Build Go analyzer
cd analyzer && go build -o ../bin/analyzer . && cd ..

# Install Python deps
pip install -r requirements.txt

# Run
python main.py
```

### 3. Deploy to Render.com

1. Push to GitHub
2. Create **New Web Service** on Render
3. Connect GitHub repo
4. **Environment**: Docker
5. **Plan**: Free
6. Set env vars: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_ID`
7. Deploy!
8. Set up [UptimeRobot](https://uptimerobot.com) to ping `/health` every 10 min

## Bot Commands

| Command | Description |
|---------|-------------|
| `/start` | Welcome + usage |
| `/hunt <url>` | Scan domains from Tranco list URL |
| `/upload` | Upload custom domains.txt file |
| `/status` | Show scan progress |
| `/stop` | Stop current scan |
| `/results` | Get latest results file |
| `/memory` | Check memory usage |
| `/dbstats` | Show database statistics |
| `/cleardb` | Clear database (manual cleanup) |
| `/cleanup` | Delete temp files + clear database |

## Classification

| Tier | Criteria |
|------|----------|
| 🔥 **Bounty** | Contains bounty keywords or platform URLs (HackerOne, Bugcrowd, etc.) |
| ✅ **VDP** | Contains responsible disclosure keywords + Policy/Contact field |
| ⚠️ **Maybe** | Has Contact + Policy but unclear program type |
| 🗑️ **Trash** | HTML pages, empty, skip keywords, no useful content |

## Input Formats

The bot handles any domain format:
- `example.com`
- `https://example.com`
- `http://example.com/some/path`
- `EXAMPLE.COM` (case insensitive)
