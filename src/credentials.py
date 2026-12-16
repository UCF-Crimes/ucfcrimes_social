"""Keep the Meta and Threads tokens alive, and set or inspect them from the command line.

Both tokens last 60 days and can be exchanged for a fresh 60-day token before then:

- [META] system_user_token is an expiring System User token. Refreshing it needs the app's
  app_id and app_secret; each refresh also re-derives the Page token (access_token) the
  publisher posts with.
- [THREADS] access_token is a long-lived Threads token. Refreshing needs only the token,
  which must be at least a day old.

``refresh_credentials()`` runs before each nightly publish. A token is refreshed once it
has fewer than ``REFRESH_BELOW_DAYS`` days left (so about every ten days), and the new
expiry is written to ``token_expires``. Problems are logged as warnings while there is
time to fix them and as errors once a token is close to expiry, invalid or missing what
it needs; an error makes the run exit with status 1.

    uv run src credentials status          # validity and expiry of every token
    uv run src credentials refresh         # refresh now, whatever the age
    uv run src credentials set meta        # paste a System User or Page token (hidden)
    uv run src credentials set meta-secret # paste the Meta app secret (hidden)
    uv run src credentials set threads     # paste a Threads long-lived token (hidden)

Token values are never printed or logged.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import re
import sys
import tempfile
from configparser import ConfigParser, SectionProxy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from clients.meta import GRAPH_API_VERSION, MetaClient, MetaError
from clients.threads import ThreadsClient, ThreadsError

logger = logging.getLogger(__name__)

TOKEN_LIFETIME = timedelta(days=60)
REFRESH_BELOW_DAYS = 50
WARN_BELOW_DAYS = 14
ERROR_BELOW_DAYS = 3


def refresh_credentials(config: ConfigParser, config_path: Path, *, force: bool = False,
                        now: datetime | None = None) -> bool:
    """Refresh tokens that are due. Returns False if an enabled platform's token needs attention."""
    now = now or datetime.now(timezone.utc)
    ok = True
    if _section(config, "META") is not None:
        ok &= _refresh_meta(config, config_path, force=force, now=now)
    if _section(config, "THREADS") is not None:
        ok &= _refresh_threads(config, config_path, force=force, now=now)
    return ok


def _refresh_meta(config: ConfigParser, path: Path, *, force: bool, now: datetime) -> bool:
    settings = _section(config, "META")
    enabled = settings.getboolean("ENABLE", fallback=False)
    system_token = settings.get("SYSTEM_USER_TOKEN", "").strip()
    if not system_token:
        # A Page token from a personal login: nothing to refresh, but it dies with that login.
        logger.debug("[META] has no system_user_token; the Page token is not refreshed")
        return True
    app_id, app_secret = settings.get("APP_ID", "").strip(), settings.get("APP_SECRET", "").strip()
    version = settings.get("GRAPH_API_VERSION", "").strip() or GRAPH_API_VERSION
    expires = _expiry(settings)
    if expires is None and app_id and app_secret:
        expires = _meta_expiry(app_id, app_secret, system_token, version)

    due = force or expires is None or _days_left(expires, now) < REFRESH_BELOW_DAYS
    if due and not (app_id and app_secret):
        logger.warning("[META] System User token can't be refreshed: set app_id and app_secret "
                       "(uv run src credentials set meta-secret)")
    elif due:
        try:
            with MetaClient(system_token, api_version=version) as meta:
                fresh = meta.refresh_system_user_token(app_id, app_secret)
            with MetaClient(fresh.access_token, api_version=version) as meta:
                page_token = meta.page_access_token(settings["FB_PAGE_ID"])
        except (MetaError, KeyError) as error:
            _log(enabled, logging.WARNING, "[META] token refresh failed: %s", error)
        else:
            expires = now + timedelta(seconds=fresh.expires_in) if fresh.expires_in else now + TOKEN_LIFETIME
            _store(config, path, "META", {
                "system_user_token": fresh.access_token,
                "access_token": page_token,
                "token_expires": _format(expires),
            })
            logger.info("[META] System User token refreshed; expires %s", _format(expires))
    return _check_expiry("META", expires, now, enabled)


def _refresh_threads(config: ConfigParser, path: Path, *, force: bool, now: datetime) -> bool:
    settings = _section(config, "THREADS")
    enabled = settings.getboolean("ENABLE", fallback=False)
    token = settings.get("ACCESS_TOKEN", "").strip()
    if not token:
        if enabled:
            logger.error("[THREADS] is enabled but has no access_token (uv run src credentials set threads)")
        return not enabled
    expires = _expiry(settings)
    due = force or expires is None or _days_left(expires, now) < REFRESH_BELOW_DAYS
    if due:
        try:
            with ThreadsClient(token) as threads:
                fresh = threads.refresh_token()
        except ThreadsError as error:
            # A token under a day old can't be refreshed yet; the next run tries again.
            _log(enabled, logging.WARNING, "[THREADS] token refresh failed: %s", error)
        else:
            expires = now + timedelta(seconds=fresh.expires_in) if fresh.expires_in else now + TOKEN_LIFETIME
            _store(config, path, "THREADS", {"access_token": fresh.access_token, "token_expires": _format(expires)})
            logger.info("[THREADS] token refreshed; expires %s", _format(expires))
    return _check_expiry("THREADS", expires, now, enabled)


def _check_expiry(name: str, expires: datetime | None, now: datetime, enabled: bool) -> bool:
    """Log how close a token is to expiry. Returns False when an enabled platform is at risk."""
    if expires is None:
        _log(enabled, logging.WARNING, "[%s] token expiry unknown; it will be recorded at the next refresh", name)
        return True
    days = _days_left(expires, now)
    if days <= 0:
        _log(enabled, logging.ERROR, "[%s] token expired on %s; set a new one (uv run src credentials set %s)",
             name, _format(expires), name.lower())
        return not enabled
    if days < ERROR_BELOW_DAYS:
        _log(enabled, logging.ERROR, "[%s] token expires in %.1f days (%s) and refreshing hasn't worked",
             name, days, _format(expires))
        return not enabled
    if days < WARN_BELOW_DAYS:
        _log(enabled, logging.WARNING, "[%s] token expires in %.0f days (%s); refreshing hasn't worked",
             name, days, _format(expires))
    return True


def _meta_expiry(app_id: str, app_secret: str, token: str, version: str) -> datetime | None:
    try:
        with MetaClient(f"{app_id}|{app_secret}", api_version=version) as app:
            data = app.debug_token(token)
    except MetaError as error:
        logger.warning("[META] couldn't look up the System User token's expiry: %s", error)
        return None
    if not data.get("is_valid", True):
        logger.error("[META] System User token is no longer valid; set a new one (uv run src credentials set meta)")
    expires_at = data.get("expires_at") or 0
    return datetime.fromtimestamp(expires_at, timezone.utc) if expires_at else None


# --- config.ini -------------------------------------------------------------------------

def _section(config: ConfigParser, name: str) -> SectionProxy | None:
    for candidate in (name, name.lower()):
        if config.has_section(candidate):
            return config[candidate]
    return None


def _store(config: ConfigParser, path: Path, section: str, values: dict[str, str]) -> None:
    update_config_file(path, section, values)
    if not config.has_section(section):
        config.add_section(section)
    for key, value in values.items():
        config.set(section, key, value)


def update_config_file(path: Path, section: str, values: dict[str, str]) -> None:
    """Set ``key = value`` lines in one section of an INI file, keeping everything else as written.

    The file is replaced atomically and keeps its permissions, so a crash never leaves a
    half-written config holding the only copy of a token.
    """
    path = Path(path)
    text = set_keys(path.read_text(encoding="utf-8"), section, values)
    mode = path.stat().st_mode & 0o777
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def set_keys(text: str, section: str, values: dict[str, str]) -> str:
    """Set keys inside ``[section]`` (matched case-insensitively), adding the section or keys if missing."""
    match = re.search(rf"(?ims)^\[{re.escape(section)}\][ \t]*$\n?(.*?)(?=^\[|\Z)", text)
    if not match:
        block = "".join(f"{key} = {value}\n" for key, value in values.items())
        return f"{text.rstrip()}\n\n[{section}]\n{block}"
    body = match.group(1)
    for key, value in values.items():
        line = f"{key} = {value}"
        pattern = rf"(?im)^{re.escape(key)}[ \t]*=.*$"
        if re.search(pattern, body):
            body = re.sub(pattern, lambda _: line, body, count=1)
        else:
            stripped = body.rstrip("\n")
            trailing = body[len(stripped):]
            body = f"{stripped}\n{line}{trailing or chr(10)}" if stripped else f"{line}\n{trailing}"
    return text[:match.start(1)] + body + text[match.end(1):]


def _expiry(settings: SectionProxy) -> datetime | None:
    value = settings.get("TOKEN_EXPIRES", "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        logger.warning("Ignoring unreadable token_expires %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _format(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _days_left(expires: datetime, now: datetime) -> float:
    return (expires - now).total_seconds() / 86400


def _log(enabled: bool, level: int, message: str, *args) -> None:
    """Problems with a disabled platform are only warnings."""
    logger.log(level if enabled else min(level, logging.WARNING), message, *args)


# --- command line -----------------------------------------------------------------------

def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="src credentials", description="Inspect, refresh or set the platform tokens.")
    parser.add_argument("--config", type=Path, default=Path("config.ini"), help="Path to the INI configuration")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Show whether each token works and when it expires")
    commands.add_parser("refresh", help="Refresh every token now")
    setter = commands.add_parser("set", help="Paste a new token or secret (hidden input)")
    setter.add_argument("what", choices=("meta", "meta-secret", "threads"))
    options = parser.parse_args(argv)

    config = ConfigParser(interpolation=None)
    with options.config.open(encoding="utf-8") as config_file:
        config.read_file(config_file)

    if options.command == "status":
        return status(config)
    if options.command == "refresh":
        ok = refresh_credentials(config, options.config, force=True)
        return 0 if ok else 1
    try:
        {"meta": set_meta, "meta-secret": set_meta_secret, "threads": set_threads}[options.what](config, options.config)
    except (MetaError, ThreadsError) as error:
        print(f"Rejected by the API, nothing changed: {error}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"{error} Nothing changed.", file=sys.stderr)
        return 1
    return 0


def status(config: ConfigParser) -> int:
    now = datetime.now(timezone.utc)
    healthy = True
    meta = _section(config, "META")
    if meta is not None:
        version = meta.get("GRAPH_API_VERSION", "").strip() or GRAPH_API_VERSION
        try:
            with MetaClient(meta["ACCESS_TOKEN"], api_version=version) as client:
                page = client.get("me", "id,name")
                app = client.get("app", "id,name")
            print(f"META     Page {page.get('name')} ({page.get('id')}) via app {app.get('name')} ({app.get('id')})")
        except (MetaError, KeyError) as error:
            healthy = False
            print(f"META     Page token not working: {error}")
        app_id, app_secret = meta.get("APP_ID", "").strip(), meta.get("APP_SECRET", "").strip()
        if meta.get("SYSTEM_USER_TOKEN", "").strip():
            expires = _expiry(meta)
            if expires is None and app_id and app_secret:
                expires = _meta_expiry(app_id, app_secret, meta["SYSTEM_USER_TOKEN"].strip(), version)
            print(f"         System User token expires {_describe(expires, now)}; "
                  f"refresh {'ready' if app_id and app_secret else 'NOT possible: app_secret missing'}")
        else:
            print("         no system_user_token: the Page token is tied to a personal login")
    threads = _section(config, "THREADS")
    if threads is not None and threads.get("ACCESS_TOKEN", "").strip():
        try:
            with ThreadsClient(threads["ACCESS_TOKEN"].strip()) as client:
                me = client.me()
            mismatch = "" if me.get("id") == threads.get("USER_ID", "").strip() else " (user_id in config differs!)"
            print(f"THREADS  @{me.get('username')} ({me.get('id')}){mismatch}; "
                  f"token expires {_describe(_expiry(threads), now)}")
        except ThreadsError as error:
            healthy = False
            print(f"THREADS  token not working: {error}")
    return 0 if healthy else 1


def _describe(expires: datetime | None, now: datetime) -> str:
    return "at an unknown date" if expires is None else f"{_format(expires)} ({_days_left(expires, now):.0f} days)"


def set_meta(config: ConfigParser, path: Path) -> None:
    """Accept a System User token (preferred) or a Page token and store what the publisher needs."""
    meta = _section(config, "META")
    if meta is None or not meta.get("FB_PAGE_ID", "").strip():
        raise ValueError("[META] needs fb_page_id first.")
    page_id = meta["FB_PAGE_ID"].strip()
    version = meta.get("GRAPH_API_VERSION", "").strip() or GRAPH_API_VERSION
    token = _prompt("Meta System User or Page token")
    values: dict[str, str] = {}
    with MetaClient(token, api_version=version) as client:
        me = client.get("me", "id,name")
        if me.get("id") != page_id:
            values["system_user_token"] = token
            token = client.page_access_token(page_id)
    with MetaClient(token, api_version=version) as client:
        page = client.get("me", "id,name")
        app = client.get("app", "id,name")
    if page.get("id") != page_id:
        raise ValueError(f"That token can't act as Page {page_id}.")
    values.update(access_token=token, app_id=app["id"])
    if "system_user_token" in values:
        app_secret = meta.get("APP_SECRET", "").strip()
        expires = _meta_expiry(app["id"], app_secret, values["system_user_token"], version) if app_secret else None
        values["token_expires"] = _format(expires or datetime.now(timezone.utc) + TOKEN_LIFETIME)
    _store(config, path, "META", values)
    print(f"OK: Page {page.get('name')} ({page_id}) via app {app.get('name')} ({app['id']}); saved to {path}")
    if "system_user_token" not in values:
        print("Note: a Page token from a personal login dies if that login is reset; a System User token doesn't.")
    elif not meta.get("APP_SECRET", "").strip():
        print("Next: uv run src credentials set meta-secret, so the token can be refreshed.")


def set_meta_secret(config: ConfigParser, path: Path) -> None:
    meta = _section(config, "META")
    app_id = meta.get("APP_ID", "").strip() if meta is not None else ""
    if not app_id:
        raise ValueError("[META] needs app_id first (set meta saves it).")
    secret = _prompt(f"App secret for app {app_id}")
    version = meta.get("GRAPH_API_VERSION", "").strip() or GRAPH_API_VERSION
    # An app token (id|secret) is only accepted when the secret is right.
    with MetaClient(f"{app_id}|{secret}", api_version=version) as app:
        details = app.get(app_id, "id,name")
    _store(config, path, "META", {"app_secret": secret})
    print(f"OK: secret matches app {details.get('name')} ({app_id}); saved to {path}")


def set_threads(config: ConfigParser, path: Path) -> None:
    token = _prompt("Threads long-lived token")
    with ThreadsClient(token) as client:
        me = client.me()
    # The User Token Generator and the OAuth exchange both issue 60-day tokens.
    expires = datetime.now(timezone.utc) + TOKEN_LIFETIME
    _store(config, path, "THREADS", {"user_id": me["id"], "access_token": token, "token_expires": _format(expires)})
    print(f"OK: Threads @{me.get('username')} ({me['id']}); saved to {path}")


def _prompt(what: str) -> str:
    value = getpass.getpass(f"{what} (hidden): ").strip()
    if not value:
        raise ValueError("Nothing entered.")
    return value
