import json
from configparser import ConfigParser

import pytest
import requests

from clients import threads as threads_client
from clients.meta import MetaError
from clients.threads import ThreadsClient, ThreadsError
from platforms import threads as threads_platform

TOKEN = "THAAsecret-threads-token"


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.ok = status < 400
        self._body = body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        pass


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []
    monkeypatch.setattr(threads_client.time, "sleep", recorded.append)
    return recorded


def threads_error(status, message, code=100):
    return FakeResponse(status, {"error": {"message": message, "code": code, "error_subcode": 7, "fbtrace_id": "T9"}})


def test_publish_image_full_flow(sleeps):
    session = FakeSession(
        FakeResponse(body={"id": "c1"}),
        FakeResponse(body={"status": "IN_PROGRESS", "id": "c1"}),
        FakeResponse(body={"status": "FINISHED", "id": "c1"}),
        FakeResponse(body={"id": "post1"}),
    )
    assert ThreadsClient(TOKEN, session=session).publish_image("u1", "https://cdn/map.png", "Caption") == "post1"

    create, _, status, publish = session.calls
    assert create[:2] == ("POST", "https://graph.threads.com/v1.0/u1/threads")
    assert create[2]["data"] == {"media_type": "IMAGE", "image_url": "https://cdn/map.png", "text": "Caption"}
    assert status[2]["params"] == {"fields": "status,error_message"}
    assert publish[:2] == ("POST", "https://graph.threads.com/v1.0/u1/threads_publish")
    assert publish[2]["data"] == {"creation_id": "c1"}
    assert sleeps == [threads_client.CONTAINER_POLL_INTERVAL]


def test_token_is_sent_in_header_for_posting(sleeps):
    session = FakeSession(FakeResponse(body={"id": "c1"}), FakeResponse(body={"status": "FINISHED"}),
                          FakeResponse(body={"id": "p"}))
    client = ThreadsClient(TOKEN, session=session)
    client.publish_image("u1", "https://cdn/map.png", "Caption")
    for _, url, kwargs in session.calls:
        assert kwargs["headers"] == {"Authorization": f"Bearer {TOKEN}"}
        assert TOKEN not in url + json.dumps(kwargs.get("data") or {}) + json.dumps(kwargs.get("params") or {})
    assert TOKEN not in repr(client)


def test_refresh_token(sleeps):
    session = FakeSession(FakeResponse(body={"access_token": "NEW", "token_type": "bearer", "expires_in": 5183944}))
    refreshed = ThreadsClient(TOKEN, session=session).refresh_token()
    assert (refreshed.access_token, refreshed.expires_in) == ("NEW", 5183944)
    method, url, kwargs = session.calls[0]
    assert (method, url) == ("GET", "https://graph.threads.com/refresh_access_token")
    assert kwargs["params"] == {"grant_type": "th_refresh_token", "access_token": TOKEN}
    assert "NEW" not in repr(refreshed)


@pytest.mark.parametrize("status", ["ERROR", "EXPIRED"])
def test_container_failure_stops_waiting(status, sleeps):
    session = FakeSession(FakeResponse(body={"status": status, "error_message": "UNKNOWN"}))
    with pytest.raises(ThreadsError, match=f"{status}: UNKNOWN"):
        ThreadsClient(TOKEN, session=session).wait_for_container("c1")


def test_container_wait_is_bounded(monkeypatch, sleeps):
    clock = iter(range(0, 1000, 70))
    monkeypatch.setattr(threads_client.time, "monotonic", lambda: next(clock))
    session = FakeSession(*[FakeResponse(body={"status": "IN_PROGRESS"})] * 5)
    with pytest.raises(ThreadsError, match="not ready after 120s"):
        ThreadsClient(TOKEN, session=session).wait_for_container("c1")
    assert len(session.calls) <= 3


def test_post_is_not_retried_on_server_error(sleeps):
    session = FakeSession(threads_error(500, "Unknown"), FakeResponse(body={"id": "c1"}))
    with pytest.raises(ThreadsError) as error:
        ThreadsClient(TOKEN, session=session).publish_image("u1", "https://cdn/m.png", "c")
    assert len(session.calls) == 1
    assert (error.value.status, error.value.code, error.value.trace_id) == (500, 100, "T9")


def test_get_retries_connection_errors_without_leaking_token(sleeps):
    session = FakeSession(
        requests.ConnectionError(f"https://graph.threads.com/refresh_access_token?access_token={TOKEN}"),
        FakeResponse(body={"id": "u1", "username": "ucfcrimes"}),
    )
    assert ThreadsClient(TOKEN, session=session).me()["username"] == "ucfcrimes"
    assert len(sleeps) == 1


def test_connection_error_message_hides_token(sleeps):
    session = FakeSession(*[requests.ConnectionError(f"?access_token={TOKEN}")] * 3)
    with pytest.raises(ThreadsError) as error:
        ThreadsClient(TOKEN, session=session).refresh_token()
    assert str(error.value) == "GET /refresh_access_token failed: ConnectionError"


def test_rejects_long_text_before_any_request():
    session = FakeSession()
    with pytest.raises(ValueError, match="bytes"):
        ThreadsClient(TOKEN, session=session).publish_image("u1", "https://cdn/m.png", "🚨" * 126)
    assert session.calls == []


# --- platforms/threads.py ---------------------------------------------------------------

def sections(meta_token="PAGE"):
    config = ConfigParser(interpolation=None)
    config.read_dict({
        "META": {"fb_page_id": "page1", "access_token": meta_token},
        "THREADS": {"user_id": "u1", "access_token": TOKEN},
    })
    return config["THREADS"], config["META"]


class FakeMeta:
    def __init__(self, calls, *, delete_error=None):
        self.calls = calls
        self.delete_error = delete_error

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass

    def post_page_photo(self, page_id, image_path, caption, *, published=True):
        self.calls.append(("upload", page_id, caption, published))
        return "photo1"

    def photo_url(self, photo_id):
        return "https://cdn/photo1.png"

    def delete(self, object_id):
        self.calls.append(("delete", object_id))
        if self.delete_error:
            raise self.delete_error


class FakeThreads:
    def __init__(self, calls, *, error=None):
        self.calls = calls
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass

    def publish_image(self, user_id, image_url, text):
        self.calls.append(("threads", user_id, image_url, text))
        if self.error:
            raise self.error
        return "post1"


def patch_platform(monkeypatch, calls, **kwargs):
    monkeypatch.setattr(threads_platform, "MetaClient",
                        lambda token, **_: FakeMeta(calls, delete_error=kwargs.get("delete_error")))
    monkeypatch.setattr(threads_platform, "ThreadsClient", lambda token: FakeThreads(calls, error=kwargs.get("error")))


def test_platform_hosts_image_posts_and_cleans_up(monkeypatch, tmp_path):
    calls = []
    patch_platform(monkeypatch, calls)
    settings, meta = sections()
    assert threads_platform.publish(settings, tmp_path / "m.png", "Caption", meta_settings=meta) == "post post1"
    assert calls == [
        ("upload", "page1", "", False),
        ("threads", "u1", "https://cdn/photo1.png", "Caption"),
        ("delete", "photo1"),
    ]


def test_platform_cleans_up_when_threads_fails(monkeypatch, tmp_path):
    calls = []
    patch_platform(monkeypatch, calls, error=ThreadsError("boom"))
    settings, meta = sections()
    with pytest.raises(ThreadsError):
        threads_platform.publish(settings, tmp_path / "m.png", "Caption", meta_settings=meta)
    assert calls[-1] == ("delete", "photo1")


def test_platform_survives_failed_cleanup(monkeypatch, tmp_path, caplog):
    calls = []
    patch_platform(monkeypatch, calls, delete_error=MetaError("nope"))
    settings, meta = sections()
    assert threads_platform.publish(settings, tmp_path / "m.png", "Caption", meta_settings=meta) == "post post1"
    assert "not deleted" in caplog.text


def test_platform_needs_meta_credentials(tmp_path):
    settings, meta = sections(meta_token="")
    with pytest.raises(ValueError, match=r"\[META\]"):
        threads_platform.publish(settings, tmp_path / "m.png", "Caption", meta_settings=meta)
    with pytest.raises(ValueError, match=r"\[META\]"):
        threads_platform.publish(settings, tmp_path / "m.png", "Caption", meta_settings=None)
