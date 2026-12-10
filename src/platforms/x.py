"""Publish report photos to X."""

from configparser import SectionProxy
from pathlib import Path

from clients.x import XClient, XCredentials


def publish(settings: SectionProxy, image_path: Path, message: str, *, place: str) -> str:
    """Upload the photo with alt text and attach it to a post."""
    credentials = XCredentials(
        consumer_key=settings["CONSUMER_KEY"],
        consumer_secret=settings["CONSUMER_SECRET"],
        access_token=settings["ACCESS_TOKEN"],
        access_token_secret=settings["ACCESS_TOKEN_SECRET"],
    )
    with XClient(credentials) as client:
        post_id = client.post(message, images=[(image_path, f"Map image over {place}")])
    return f"post {post_id}"
