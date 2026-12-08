import logging
import sys

from app.config import get_settings
from app.logging_setup import SecretMaskingFormatter, mask_secrets


def test_mask_secrets_hides_known_values():
    settings = get_settings()
    secrets = settings.secret_values()
    line = (
        f"token={settings.telegram_bot_token.get_secret_value()} "
        f"key={settings.ai_api_key.get_secret_value()} "
        f"pwd={settings.gmail_app_password.get_secret_value()}"
    )
    masked = mask_secrets(line, secrets)
    for secret in secrets:
        assert secret not in masked


def test_gmail_app_password_spaces_are_removed():
    assert get_settings().gmail_app_password.get_secret_value() == "abcdefghijklmnop"


def test_mask_secrets_catches_unlisted_bot_token_and_mongo_password():
    text = (
        "POST https://api.telegram.org/bot987654321:AAHabcdefghijklmnopqrstuvwxyz012345/getUpdates "
        "mongodb+srv://someone:hunter2@cluster.example.net"
    )
    masked = mask_secrets(text, [])
    assert "AAHabcdefghijklmnopqrstuvwxyz012345" not in masked
    assert "hunter2" not in masked
    assert "someone:***@" in masked


def test_formatter_masks_tracebacks():
    formatter = SecretMaskingFormatter("%(message)s", ["supersecretvalue"])
    try:
        raise RuntimeError("failed with supersecretvalue")
    except RuntimeError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", None, sys.exc_info())
    output = formatter.format(record)
    assert "supersecretvalue" not in output
    assert "RuntimeError" in output
