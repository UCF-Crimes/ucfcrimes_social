"""Publish report photos to Telegram."""

from configparser import SectionProxy
from pathlib import Path

from clients.telegram import TelegramClient


def publish(settings: SectionProxy, image_path: Path, message: str) -> str:
    """Publish a photo and caption to the configured Telegram chat."""
    with TelegramClient(settings["BOT_TOKEN"]) as client:
        message_id = client.send_photo(settings["ROOM_ID"], image_path, caption=message)
    return f"message {message_id}"
