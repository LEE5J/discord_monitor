# discord_monitor

Discord Web DOM keyword monitor PoC.

## Setup

```bash
uv sync
uv run playwright install chromium
```

Create `.env` from `.env.example` and fill in:

- `TELEGRAM_BOT_TOKEN`
- `DISCORD_CHANNEL_URL`
- `RECENT_MESSAGE_LIMIT`

Create `monitors.json` from `monitors.json.example`.

Each monitor maps:

- one `chat_id`
- one `discord_channel_url`

Each Telegram chat can send its own keyword to the bot.  
That chat's keyword is applied only to the monitor mapped to the same `chat_id`.

If an unknown chat sends a message, its `chat_id` is captured automatically and stored in `pending_chats.json`.  
You do not need to find the `chat_id` manually.  
If `DISCORD_CHANNEL_URL` is set in `.env`, newly captured chats are automatically linked to that fixed Discord channel.

If a chat has no keyword yet, the monitor uses the default rule:

- detect 4-digit numbers that start with `1` and end with `0`

If a chat sends a number like `1600`, only matched values less than or equal to `1600` trigger an alert for that chat.

## Run

```bash
uv run python main.py
```
