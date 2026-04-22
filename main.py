import hashlib
import json
import os
import re
import time
from collections import deque
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from notifier import get_telegram_updates, send_telegram_alert


DISCORD_URL = "https://discord.com/app"
MONITORS_FILE = "monitors.json"
MONITORS_EXAMPLE_FILE = "monitors.json.example"
KEYWORDS_STATE_FILE = "monitor_keywords.json"
PENDING_CHATS_FILE = "pending_chats.json"
DEFAULT_NUMBER_REGEX = r"(?<!\d)(1\d{2}0)(?!\d)"

VISIBLE_TEXT_SCRIPT = """
({ limit, recentMessageLimit }) => {
  const selectors = [
    '[data-list-id="chat-messages"]',
    'main [data-list-id^="chat-messages"]',
    '[role="main"] [role="log"]',
    'main ol[role="list"]',
    'main'
  ];

  const rootEntry =
    selectors
      .map((selector) => [selector, document.querySelector(selector)])
      .find((entry) => entry[1]) || ["document.body", document.body];

  const [matchedSelector, rootElement] = rootEntry;
  if (!rootElement) {
    return { messages: [], selector: "none" };
  }

  const messageElements = Array.from(
    rootElement.querySelectorAll('[id^="chat-messages-"]')
  )
    .filter((element) => element.innerText && element.innerText.trim())
    .slice(-recentMessageLimit);

  if (messageElements.length > 0) {
    const messageTexts = [];
    let totalLength = 0;

    for (const element of messageElements) {
      const text = (element.innerText || "").replace(/\\s+/g, " ").trim();
      if (!text) {
        continue;
      }

      messageTexts.push(text);
      totalLength += text.length + 1;
      if (totalLength >= limit) {
        break;
      }
    }

    return {
      messages: messageTexts,
      selector: `${matchedSelector} -> recent_messages`
    };
  }

  const walker = document.createTreeWalker(rootElement, NodeFilter.SHOW_TEXT);
  const chunks = [];
  let totalLength = 0;

  while (walker.nextNode()) {
    const node = walker.currentNode;
    const parent = node.parentElement;
    if (!parent) {
      continue;
    }

    const style = window.getComputedStyle(parent);
    if (
      style.display === "none" ||
      style.visibility === "hidden" ||
      parent.getAttribute("aria-hidden") === "true"
    ) {
      continue;
    }

    const text = (node.textContent || "").replace(/\\s+/g, " ").trim();
    if (!text) {
      continue;
    }

    chunks.push(text);
    totalLength += text.length + 1;

    if (totalLength >= limit) {
      break;
    }
  }

  return {
    messages: [chunks.join(" ").slice(0, limit)],
    selector: `${matchedSelector} -> fallback_text_walk`
  };
}
"""


def load_settings():
    load_dotenv()
    return {
        "telegram_bot_token": os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        "discord_channel_url": os.getenv("DISCORD_CHANNEL_URL", "").strip(),
        "poll_interval_ms": int(os.getenv("POLL_INTERVAL_MS", "1000")),
        "text_scan_limit": int(os.getenv("TEXT_SCAN_LIMIT", "4000")),
        "recent_message_limit": int(os.getenv("RECENT_MESSAGE_LIMIT", "5")),
        "browser_profile_dir": str(
            Path(os.getenv("BROWSER_PROFILE_DIR", "./user_data")).expanduser().resolve()
        ),
        "default_keyword": os.getenv("MONITOR_KEYWORD", "").strip(),
    }


def load_monitors():
    fixed_url = os.getenv("DISCORD_CHANNEL_URL", "").strip()
    monitors_path = Path(MONITORS_FILE)
    if monitors_path.exists():
        data = json.loads(monitors_path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("monitors.json must contain a JSON array.")

        monitors = []
        for index, item in enumerate(data, start=1):
            chat_id = str(item.get("chat_id", "")).strip()
            url = str(item.get("discord_channel_url", "")).strip()
            name = str(item.get("name", f"monitor-{index}")).strip() or f"monitor-{index}"
            if not chat_id or not url:
                raise ValueError("Each monitor needs chat_id and discord_channel_url.")

            monitors.append(
                {
                    "name": name,
                    "chat_id": chat_id,
                    "discord_channel_url": url,
                }
            )
        return monitors

    legacy_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    legacy_url = fixed_url
    if legacy_chat_id and legacy_url:
        return [
            {
                "name": "default",
                "chat_id": legacy_chat_id,
                "discord_channel_url": legacy_url,
            }
        ]

    if fixed_url:
        return []

    raise FileNotFoundError(
        f"Create {MONITORS_FILE} from {MONITORS_EXAMPLE_FILE}, or set TELEGRAM_CHAT_ID and DISCORD_CHANNEL_URL."
    )


def prompt_monitor_keyword(default_keyword):
    default_label = default_keyword or "default-detection-only"
    entered = input(
        f"Enter keyword threshold for all monitors (press Enter for {default_label}): "
    ).strip()
    return entered or default_keyword


def load_keyword_state(monitors, default_keyword):
    state_path = Path(KEYWORDS_STATE_FILE)
    saved = {}
    if state_path.exists():
        saved = json.loads(state_path.read_text(encoding="utf-8"))

    keyword_by_chat = {}
    for monitor in monitors:
        chat_id = monitor["chat_id"]
        keyword_by_chat[chat_id] = str(saved.get(chat_id, default_keyword)).strip()

    return keyword_by_chat


def save_keyword_state(keyword_by_chat):
    Path(KEYWORDS_STATE_FILE).write_text(
        json.dumps(keyword_by_chat, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def load_pending_chats():
    path = Path(PENDING_CHATS_FILE)
    if not path.exists():
        return {}

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {}
    return data


def save_pending_chats(pending_chats):
    Path(PENDING_CHATS_FILE).write_text(
        json.dumps(pending_chats, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def normalize_text(text):
    return " ".join(str(text or "").split()).strip()


def find_number_matches(text):
    normalized = normalize_text(text)
    matches = re.findall(DEFAULT_NUMBER_REGEX, normalized)
    return sorted({int(match) for match in matches})


def filter_message_matches(message_texts, monitor_keyword):
    try:
        threshold = int(monitor_keyword) if monitor_keyword else None
    except ValueError:
        threshold = None

    results = []
    for message_text in message_texts:
        matches = find_number_matches(message_text)
        if not matches:
            continue

        if threshold is not None:
            matches = [value for value in matches if value <= threshold]
            if not matches:
                continue

        results.append(
            {
                "message_text": message_text,
                "matches": matches,
                "threshold": threshold,
            }
        )

    return results


def build_alert_hash(result, url):
    payload = f"{','.join(str(value) for value in result['matches'])}|{url}|{result['message_text']}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_alert_message(result, title, url, monitor_name):
    return "\n".join(
        [
            f"[discord_monitor] {monitor_name}",
            f"Matches: {', '.join(str(value) for value in result['matches']) or 'none'}",
            f"Title: {title or 'unknown'}",
            f"URL: {url or 'unknown'}",
            "",
            result["message_text"],
        ]
    )


def safe_console_text(value):
    return str(value).encode("cp949", errors="replace").decode("cp949")


def print_detection_result(monitor_name, result, monitor_keyword):
    threshold_label = monitor_keyword or "default"
    matches_label = ", ".join(str(value) for value in result["matches"]) or "none"
    print(f"[{monitor_name}] detected values: {matches_label} | threshold: {threshold_label}")


def prepare_monitors(context, monitors):
    prepared = []
    existing_pages = list(context.pages)

    for index, monitor in enumerate(monitors):
        page = existing_pages[index] if index < len(existing_pages) else context.new_page()
        page.goto(monitor["discord_channel_url"], wait_until="domcontentloaded")
        prepared.append(
            {
                **monitor,
                "page": page,
                "recent_alert_hashes": deque(maxlen=5),
            }
        )

    return prepared


def ensure_prepared_monitors(context, prepared_monitors, monitors):
    prepared_by_chat = {monitor["chat_id"]: monitor for monitor in prepared_monitors}
    existing_pages = [monitor["page"] for monitor in prepared_monitors]

    for monitor in monitors:
        if monitor["chat_id"] in prepared_by_chat:
            continue

        page = context.new_page()
        page.goto(monitor["discord_channel_url"], wait_until="domcontentloaded")
        prepared_monitors.append(
            {
                **monitor,
                "page": page,
                "recent_alert_hashes": deque(maxlen=5),
            }
        )

    return prepared_monitors


def apply_telegram_keywords(
    bot_token, fixed_discord_channel_url, monitors, monitors_by_chat, keyword_by_chat, pending_chats, updates_offset
):
    updates = get_telegram_updates(bot_token, offset=updates_offset, timeout=0)
    next_offset = updates_offset

    for update in updates:
        next_offset = max(next_offset, update["update_id"] + 1)
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        text = str(message.get("text", "")).strip()
        chat_id = str(chat.get("id", "")).strip()

        if not chat_id or not text:
            continue

        if chat_id not in monitors_by_chat:
            if chat_id not in pending_chats:
                pending_chats[chat_id] = {
                    "title": str(chat.get("title", "")).strip(),
                    "username": str(chat.get("username", "")).strip(),
                    "first_text": text,
                }
                save_pending_chats(pending_chats)
                if fixed_discord_channel_url:
                    monitor = {
                        "name": f"chat-{chat_id}",
                        "chat_id": chat_id,
                        "discord_channel_url": fixed_discord_channel_url,
                    }
                    monitors.append(monitor)
                    Path(MONITORS_FILE).write_text(
                        json.dumps(monitors, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    keyword_by_chat[chat_id] = text
                    save_keyword_state(keyword_by_chat)
                    send_telegram_alert(
                        bot_token,
                        chat_id,
                        f"chat_id was auto-registered and linked to the fixed Discord channel.\nKeyword updated to: {text}",
                    )
                    print(f"[auto-register] chat_id={chat_id} linked to fixed URL with keyword={text}")
                    return next_offset

                send_telegram_alert(
                    bot_token,
                    chat_id,
                    "chat_id was auto-registered. Add this chat_id to monitors.json with a discord_channel_url to start monitoring.",
                )
                print(f"[pending-chat] captured chat_id={chat_id}")
            continue

        keyword_by_chat[chat_id] = text
        save_keyword_state(keyword_by_chat)
        monitor_name = monitors_by_chat[chat_id]["name"]
        send_telegram_alert(
            bot_token,
            chat_id,
            f"[discord_monitor] {monitor_name}\nKeyword updated to: {text}",
        )
        print(f"[{monitor_name}] keyword updated from Telegram chat: {text}")

    return next_offset


def main():
    settings = load_settings()
    monitors = load_monitors()
    if settings["default_keyword"]:
        print("Startup keyword prompt is ignored when per-chat Telegram keywords are used.")

    if not settings["telegram_bot_token"]:
        print("Telegram bot token is not configured.")

    print(f"Configured monitors: {len(monitors)}")
    print("Each chat can set its own keyword by sending a message to the bot.")

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=settings["browser_profile_dir"],
            headless=False,
        )
        prepared_monitors = prepare_monitors(context, monitors)
        monitors_by_chat = {monitor["chat_id"]: monitor for monitor in prepared_monitors}
        keyword_by_chat = load_keyword_state(prepared_monitors, settings["default_keyword"])
        pending_chats = load_pending_chats()
        updates_offset = 0

        try:
            while True:
                updates_offset = apply_telegram_keywords(
                    settings["telegram_bot_token"],
                    settings["discord_channel_url"],
                    monitors,
                    monitors_by_chat,
                    keyword_by_chat,
                    pending_chats,
                    updates_offset,
                )
                prepared_monitors = ensure_prepared_monitors(context, prepared_monitors, monitors)
                monitors_by_chat = {monitor["chat_id"]: monitor for monitor in prepared_monitors}

                for monitor in prepared_monitors:
                    page = monitor["page"]
                    monitor_keyword = keyword_by_chat.get(monitor["chat_id"], "")

                    try:
                        payload = page.evaluate(
                            VISIBLE_TEXT_SCRIPT,
                            {
                                "limit": settings["text_scan_limit"],
                                "recentMessageLimit": settings["recent_message_limit"],
                            },
                        )
                    except PlaywrightTimeoutError:
                        print(f"[{monitor['name']}] timed out while reading DOM. Retrying...")
                        continue

                    message_texts = payload.get("messages", [])
                    selector = payload.get("selector", "unknown")
                    title = page.title()
                    url = page.url or monitor["discord_channel_url"] or DISCORD_URL

                    filtered_results = filter_message_matches(message_texts, monitor_keyword)
                    for result in filtered_results:
                        alert_hash = build_alert_hash(result, url)
                        if alert_hash in monitor["recent_alert_hashes"]:
                            continue

                        print_detection_result(monitor["name"], result, monitor_keyword)
                        print(f"[{monitor['name']}] scope: {selector}")
                        send_telegram_alert(
                            settings["telegram_bot_token"],
                            monitor["chat_id"],
                            build_alert_message(result, title, url, monitor["name"]),
                        )
                        monitor["recent_alert_hashes"].append(alert_hash)
                        print(
                            f"[{monitor['name']}] alert processed for: {safe_console_text(title)}"
                        )

                time.sleep(settings["poll_interval_ms"] / 1000)
        except KeyboardInterrupt:
            print("Stopping Discord monitor...")
        finally:
            context.close()


if __name__ == "__main__":
    main()
