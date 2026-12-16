import logging
import stat
from configparser import ConfigParser
from datetime import datetime, timedelta, timezone

import pytest

import credentials
from clients.meta import MetaError, RefreshedToken as MetaRefreshed
from clients.threads import RefreshedToken as ThreadsRefreshed, ThreadsError

NOW = datetime(2026, 12, 17, 5, 10, tzinfo=timezone.utc)

BASE = """# publisher settings
[POSTGRESQL]
host = localhost

[META]
ENABLE = True
FB_PAGE_ID = page1
ACCESS_TOKEN = page-old
SYSTEM_USER_TOKEN = system-old
APP_ID = app1
APP_SECRET = secret1
{meta_extra}
[THREADS]
enable = {threads_enabled}
user_id = u1
access_token = threads-old
{threads_extra}
[CARTO]
carto_api_key =
"""


def write_config(tmp_path, *, meta_extra="", threads_extra="", threads_enabled="true"):
    path = tmp_path / "config.ini"
    path.write_text(BASE.format(meta_extra=meta_extra, threads_extra=threads_extra, threads_enabled=threads_enabled))
    path.chmod(0o600)
    config = ConfigParser(interpolation=None)
    config.read(path)
    return path, config


def expires_in(days):
    return f"token_expires = {(NOW + timedelta(days=days)).isoformat()}\n"


class FakeMeta:
    """Stands in for MetaClient; records which token each instance was made with."""

    calls = []
    refresh_error = None
    debug = {"is_valid": True, "expires_at": int((NOW + timedelta(days=55)).timestamp())}

    def __init__(self, token, **_):
        self.token = token

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass

    def refresh_system_user_token(self, app_id, app_secret):
        FakeMeta.calls.append(("refresh", self.token, app_id, app_secret))
        if FakeMeta.refresh_error:
            raise FakeMeta.refresh_error
        return MetaRefreshed(access_token="system-new", expires_in=60 * 86400)

    def page_access_token(self, page_id):
        FakeMeta.calls.append(("page_token", self.token, page_id))
        return "page-new"

    def debug_token(self, token):
        FakeMeta.calls.append(("debug", self.token, token))
        return FakeMeta.debug


class FakeThreads:
    calls = []
    error = None

    def __init__(self, token):
        self.token = token

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass

    def refresh_token(self):
        FakeThreads.calls.append(("refresh", self.token))
        if FakeThreads.error:
            raise FakeThreads.error
        return ThreadsRefreshed(access_token="threads-new", expires_in=60 * 86400)


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    FakeMeta.calls, FakeMeta.refresh_error = [], None
    FakeMeta.debug = {"is_valid": True, "expires_at": int((NOW + timedelta(days=55)).timestamp())}
    FakeThreads.calls, FakeThreads.error = [], None
    monkeypatch.setattr(credentials, "MetaClient", FakeMeta)
    monkeypatch.setattr(credentials, "ThreadsClient", FakeThreads)


def test_tokens_with_time_left_are_left_alone(tmp_path):
    path, config = write_config(tmp_path, meta_extra=expires_in(55), threads_extra=expires_in(55))
    before = path.read_text()
    assert credentials.refresh_credentials(config, path, now=NOW)
    assert FakeMeta.calls == [] and FakeThreads.calls == []
    assert path.read_text() == before


def test_due_tokens_are_refreshed_and_written_back(tmp_path):
    path, config = write_config(tmp_path, meta_extra=expires_in(40), threads_extra=expires_in(40))
    assert credentials.refresh_credentials(config, path, now=NOW)

    assert ("refresh", "system-old", "app1", "secret1") in FakeMeta.calls
    assert ("page_token", "system-new", "page1") in FakeMeta.calls
    assert FakeThreads.calls == [("refresh", "threads-old")]
    reread = ConfigParser(interpolation=None)
    reread.read(path)
    new_expiry = (NOW + timedelta(days=60)).isoformat()
    assert reread["META"]["system_user_token"] == "system-new"
    assert reread["META"]["access_token"] == "page-new"
    assert reread["META"]["token_expires"] == new_expiry
    assert reread["THREADS"]["access_token"] == "threads-new"
    assert reread["THREADS"]["token_expires"] == new_expiry
    # The running config sees the new Page token too.
    assert config["META"]["access_token"] == "page-new"
    text = path.read_text()
    assert text.startswith("# publisher settings\n") and "[CARTO]\ncarto_api_key =" in text
    assert "ACCESS_TOKEN = page-old" not in text and text.count("[META]") == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_unknown_meta_expiry_is_looked_up_with_the_app_token(tmp_path):
    path, config = write_config(tmp_path, threads_extra=expires_in(55))
    assert credentials.refresh_credentials(config, path, now=NOW)
    assert FakeMeta.calls == [("debug", "app1|secret1", "system-old")]  # 55 days left: not due


def test_force_refreshes_everything(tmp_path):
    path, config = write_config(tmp_path, meta_extra=expires_in(59), threads_extra=expires_in(59))
    assert credentials.refresh_credentials(config, path, force=True, now=NOW)
    assert any(call[0] == "refresh" for call in FakeMeta.calls) and FakeThreads.calls


def test_failed_refresh_with_time_left_is_a_warning(tmp_path, caplog):
    FakeThreads.error = ThreadsError("token too new")
    path, config = write_config(tmp_path, meta_extra=expires_in(55), threads_extra=expires_in(30))
    with caplog.at_level(logging.WARNING):
        assert credentials.refresh_credentials(config, path, now=NOW)
    assert "[THREADS] token refresh failed: token too new" in caplog.text
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert ConfigParser(interpolation=None).read(path) and "threads-old" in path.read_text()


def test_close_to_expiry_warns_then_errors(tmp_path, caplog):
    FakeMeta.refresh_error = MetaError("bad secret")
    path, config = write_config(tmp_path, meta_extra=expires_in(10), threads_extra=expires_in(55))
    with caplog.at_level(logging.WARNING):
        assert credentials.refresh_credentials(config, path, now=NOW)
    assert "expires in 10 days" in caplog.text

    caplog.clear()
    path, config = write_config(tmp_path, meta_extra=expires_in(2), threads_extra=expires_in(55))
    with caplog.at_level(logging.WARNING):
        assert not credentials.refresh_credentials(config, path, now=NOW)
    assert any(r.levelno == logging.ERROR and "expires in 2.0 days" in r.getMessage() for r in caplog.records)


def test_expired_token_of_enabled_platform_fails_the_run(tmp_path, caplog):
    FakeThreads.error = ThreadsError("expired")
    path, config = write_config(tmp_path, meta_extra=expires_in(55), threads_extra=expires_in(-1))
    assert not credentials.refresh_credentials(config, path, now=NOW)
    assert "[THREADS] token expired" in caplog.text


def test_disabled_platform_only_warns(tmp_path, caplog):
    FakeThreads.error = ThreadsError("expired")
    path, config = write_config(tmp_path, meta_extra=expires_in(55), threads_extra=expires_in(-1),
                                threads_enabled="false")
    assert credentials.refresh_credentials(config, path, now=NOW)
    assert all(r.levelno <= logging.WARNING for r in caplog.records)


def test_missing_app_secret_is_reported(tmp_path, caplog):
    path, config = write_config(tmp_path, threads_extra=expires_in(55))
    config.remove_option("META", "app_secret")
    assert credentials.refresh_credentials(config, path, now=NOW)
    assert "set app_id and app_secret" in caplog.text
    assert FakeMeta.calls == []


def test_page_token_without_system_user_is_not_refreshed(tmp_path):
    path, config = write_config(tmp_path, threads_extra=expires_in(55))
    config.remove_option("META", "system_user_token")
    assert credentials.refresh_credentials(config, path, now=NOW)
    assert FakeMeta.calls == []


def test_unreadable_expiry_is_ignored(tmp_path, caplog):
    path, config = write_config(tmp_path, meta_extra="token_expires = soon\n", threads_extra=expires_in(55))
    assert credentials.refresh_credentials(config, path, now=NOW)
    assert "unreadable token_expires" in caplog.text


# --- set_keys ---------------------------------------------------------------------------

def test_set_keys_replaces_case_insensitively_and_only_in_its_section():
    text = "[A]\nTOKEN = 1\n\n[B]\ntoken = 2\n"
    assert credentials.set_keys(text, "B", {"token": "9"}) == "[A]\nTOKEN = 1\n\n[B]\ntoken = 9\n"
    assert credentials.set_keys(text, "A", {"token": "9"}) == "[A]\ntoken = 9\n\n[B]\ntoken = 2\n"


def test_set_keys_appends_missing_keys_inside_the_section():
    text = "[A]\nx = 1\n\n[B]\ny = 2\n"
    assert credentials.set_keys(text, "A", {"z": "3"}) == "[A]\nx = 1\nz = 3\n\n[B]\ny = 2\n"
    assert credentials.set_keys("[A]\nx = 1", "A", {"z": "3"}) == "[A]\nx = 1\nz = 3\n"


def test_set_keys_adds_missing_section():
    assert credentials.set_keys("[A]\nx = 1\n", "THREADS", {"user_id": "u", "access_token": "t"}) == (
        "[A]\nx = 1\n\n[THREADS]\nuser_id = u\naccess_token = t\n"
    )


def test_set_keys_value_is_literal():
    assert credentials.set_keys("[A]\nk = old\n", "A", {"k": r"a\1b$&"}) == "[A]\nk = a\\1b$&\n"
