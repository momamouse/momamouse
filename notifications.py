import requests

from logger import setup_logger
logger = setup_logger(__name__)

TELEGRAM_API_URL = "https://api.telegram.org/bot{token}/sendMessage"


def send_telegram(text: str, bot_token: str | None = None, chat_id: str | None = None) -> tuple[bool, str]:
    """Sends a Telegram message using the saved settings unless a token & chat ID are passed in"""
    if bot_token is None or chat_id is None:
        from settings import SettingsDB
        app_settings = SettingsDB().get_settings("app")
        bot_token = bot_token if bot_token is not None else app_settings.get("telegram_bot_token")
        chat_id = chat_id if chat_id is not None else app_settings.get("telegram_chat_id")

    bot_token = (bot_token or "").strip()
    chat_id = (chat_id or "").strip()
    if not bot_token or not chat_id:
        return False, "Telegram is not configured"

    try:
        response = requests.post(
            TELEGRAM_API_URL.format(token=bot_token),
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            timeout=10,
        )
        result = response.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        # Don't log the exception, the URL in it has the bot token
        logger.error(f"Telegram notification failed: {type(e).__name__}")
        return False, "Could not reach Telegram"

    if not result.get("ok"):
        error = result.get("description") or f"HTTP {response.status_code}"
        logger.error(f"Telegram notification failed: {error}")
        return False, error

    return True, ""
