import requests


def send_telegram_alert(bot_token, chat_id, message):
    if not bot_token or not chat_id:
        return

    response = requests.post(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": message,
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    response.raise_for_status()


def get_telegram_updates(bot_token, offset=None, timeout=0):
    if not bot_token:
        return []

    params = {"timeout": timeout}
    if offset is not None:
        params["offset"] = offset

    response = requests.get(
        f"https://api.telegram.org/bot{bot_token}/getUpdates",
        params=params,
        timeout=timeout + 15,
    )
    response.raise_for_status()
    payload = response.json()
    return payload.get("result", [])
