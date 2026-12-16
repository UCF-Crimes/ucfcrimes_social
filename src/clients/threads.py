"""Publish image posts to Threads and keep its long-lived token fresh.

    with ThreadsClient(access_token) as threads:
        post_id = threads.publish_image(user_id, "https://cdn.example/map.png", "Caption")
        refreshed = threads.refresh_token()   # a new 60-day token

Threads can't take an upload: it fetches the image from a public URL, so the caller
has to host it first (platforms/threads.py uses an unpublished Facebook Page photo).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)

GRAPH_URL = "https://graph.threads.com"
API_VERSION = "v1.0"
# (connect, read) seconds. The read timeout limits each wait for data, not the whole response.
REQUEST_TIMEOUT = (10, 30)
MAX_ATTEMPTS = 3
RETRY_DELAY = 5
# Meta suggests about 30 seconds before publishing; images are usually ready sooner.
CONTAINER_POLL_INTERVAL = 5
CONTAINER_TIMEOUT = 120
# Threads counts emoji by their UTF-8 length, so the byte length is the safe measure.
MAX_TEXT_BYTES = 500


class ThreadsError(Exception):
    """A Threads API request failed. The message never contains the access token."""

    def __init__(self, message: str, *, status: int | None = None, code: int | None = None,
                 subcode: int | None = None, trace_id: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.subcode = subcode
        self.trace_id = trace_id


@dataclass(frozen=True)
class RefreshedToken:
    access_token: str
    expires_in: int

    def __repr__(self) -> str:
        return f"RefreshedToken(<redacted>, expires_in={self.expires_in})"


class ThreadsClient:
    """Minimal Threads API client for single-image posts.

    Bounded by design: every request has a timeout, each call is tried at most
    ``MAX_ATTEMPTS`` times, and waiting for a container is capped at ``CONTAINER_TIMEOUT``.
    """

    def __init__(
        self,
        access_token: str,
        *,
        session: requests.Session | None = None,
        timeout: float | tuple[float, float] = REQUEST_TIMEOUT,
    ):
        self._token = access_token
        self._headers = {"Authorization": f"Bearer {access_token}"}
        self._session = session or requests.Session()
        self._timeout = timeout

    def __repr__(self) -> str:
        return "ThreadsClient(<redacted>)"

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> ThreadsClient:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def me(self) -> dict:
        """The account the token belongs to: ``{"id": ..., "username": ...}``."""
        return self._request("GET", f"/{API_VERSION}/me", params={"fields": "id,username"})

    def publish_image(self, user_id: str, image_url: str, text: str) -> str:
        """Create an image container, wait until Threads has fetched it, and publish it. Returns the post ID."""
        check_text(text)
        container_id = self._request(
            "POST",
            f"/{API_VERSION}/{user_id}/threads",
            data={"media_type": "IMAGE", "image_url": image_url, "text": text},
        )["id"]
        self.wait_for_container(container_id)
        return self._request("POST", f"/{API_VERSION}/{user_id}/threads_publish", data={"creation_id": container_id})["id"]

    def wait_for_container(self, container_id: str, *, timeout: float = CONTAINER_TIMEOUT) -> None:
        """Wait until a container is FINISHED; publishing earlier fails."""
        deadline = time.monotonic() + timeout
        while True:
            body = self._request("GET", f"/{API_VERSION}/{container_id}", params={"fields": "status,error_message"})
            status = body.get("status")
            if status in ("FINISHED", "PUBLISHED"):
                return
            logger.debug("Threads container %s status %s", container_id, status)
            if status in ("ERROR", "EXPIRED"):
                detail = f": {body['error_message']}" if body.get("error_message") else ""
                raise ThreadsError(f"Threads container {container_id} status {status}{detail}")
            if time.monotonic() >= deadline:
                raise ThreadsError(f"Threads container {container_id} not ready after {timeout:g}s (status {status})")
            time.sleep(CONTAINER_POLL_INTERVAL)

    def refresh_token(self) -> RefreshedToken:
        """Exchange the long-lived token for a new one valid 60 more days.

        The token must be at least 24 hours old and not yet expired. This endpoint only
        reads the token from the query string; it is never logged.
        """
        body = self._request(
            "GET",
            "/refresh_access_token",
            params={"grant_type": "th_refresh_token", "access_token": self._token},
        )
        return RefreshedToken(access_token=body["access_token"], expires_in=int(body.get("expires_in") or 0))

    def _request(self, method: str, path: str, **kwargs) -> dict:
        """Send a request and return its JSON body.

        Retried: GETs after connection errors or 5xx (safe to repeat), and any request
        answered 429 (not processed). A failed POST is otherwise never repeated, because
        it may already have published.
        """
        url = f"{GRAPH_URL}{path}"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            try:
                response = self._session.request(method, url, headers=self._headers, timeout=self._timeout, **kwargs)
            except requests.RequestException as error:
                if not last and method == "GET":
                    logger.warning("%s %s: %s; retrying in %ds (attempt %d of %d)",
                                   method, path, type(error).__name__, RETRY_DELAY, attempt, MAX_ATTEMPTS)
                    time.sleep(RETRY_DELAY)
                    continue
                raise ThreadsError(f"{method} {path} failed: {type(error).__name__}") from None

            if response.ok:
                return response.json()

            retryable = response.status_code == 429 or (method == "GET" and response.status_code >= 500)
            if not last and retryable:
                logger.warning("%s %s: HTTP %d; retrying in %ds (attempt %d of %d)",
                               method, path, response.status_code, RETRY_DELAY, attempt, MAX_ATTEMPTS)
                time.sleep(RETRY_DELAY)
                continue
            raise _error_from(method, path, response)
        raise AssertionError("unreachable")


def check_text(text: str) -> None:
    length = len(text.encode("utf-8"))
    if length > MAX_TEXT_BYTES:
        raise ValueError(f"Threads text is {length} bytes; Threads allows {MAX_TEXT_BYTES}")


def _error_from(method: str, path: str, response: requests.Response) -> ThreadsError:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        error = {}
    detail = error.get("error_user_msg") or error.get("message") or response.text[:300]
    return ThreadsError(
        f"{method} {path} -> {response.status_code}: {detail}",
        status=response.status_code,
        code=error.get("code"),
        subcode=error.get("error_subcode"),
        trace_id=error.get("fbtrace_id"),
    )
