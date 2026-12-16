"""Publish report photos to Threads.

Threads only fetches images from a public URL, so the map is first uploaded to the
Facebook Page as an unpublished photo (invisible on the Page) using the [META]
credentials. Threads copies the image while the post is processed, after which the
temporary photo is deleted.
"""

import logging
from configparser import SectionProxy
from pathlib import Path

from clients.meta import GRAPH_API_VERSION, MetaClient, MetaError
from clients.threads import ThreadsClient, check_text

logger = logging.getLogger(__name__)


def publish(settings: SectionProxy, image_path: Path, message: str, *, meta_settings: SectionProxy | None) -> str:
    """Host the photo on Facebook, post it with the caption to Threads, then remove the hosted copy."""
    if meta_settings is None or not meta_settings.get("ACCESS_TOKEN", "").strip():
        raise ValueError("Threads needs the [META] Page credentials to host the image")
    check_text(message)
    version = meta_settings.get("GRAPH_API_VERSION", "").strip() or GRAPH_API_VERSION
    with MetaClient(meta_settings["ACCESS_TOKEN"].strip(), api_version=version) as meta:
        photo_id = meta.post_page_photo(meta_settings["FB_PAGE_ID"], image_path, "", published=False)
        try:
            with ThreadsClient(settings["ACCESS_TOKEN"].strip()) as threads:
                post_id = threads.publish_image(settings["USER_ID"].strip(), meta.photo_url(photo_id), message)
        finally:
            try:
                meta.delete(photo_id)
            except MetaError as error:
                logger.warning("Temporary Facebook photo %s for Threads not deleted: %s", photo_id, error)
    return f"post {post_id}"
