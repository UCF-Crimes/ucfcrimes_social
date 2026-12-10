"""Publish report photos to Telegram."""

from configparser import SectionProxy
from pathlib import Path

from clients.telegram import TelegramClient


def publish(settings: SectionProxy, image_path: Path, message: str) -> None:
    """Publish a photo and caption to the configured Telegram chat."""
    with TelegramClient(settings["BOT_TOKEN"]) as client:
        client.send_photo(settings["ROOM_ID"], image_path, caption=message)
