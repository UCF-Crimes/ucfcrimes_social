"""Publish report photos to Facebook and Instagram."""

from configparser import SectionProxy
from pathlib import Path

from clients.meta import GRAPH_API_VERSION, MetaClient


def publish(settings: SectionProxy, image_path: Path, message: str) -> str:
    """Upload the photo to Facebook and publish the same image on Instagram."""
    version = settings.get("GRAPH_API_VERSION", "").strip() or GRAPH_API_VERSION
    with MetaClient(settings["ACCESS_TOKEN"], api_version=version) as client:
        post = client.publish_photo(settings["FB_PAGE_ID"], settings["IG_USER_ID"], image_path, message)
    return f"Facebook photo {post.facebook_photo_id}, Instagram media {post.instagram_media_id}"
