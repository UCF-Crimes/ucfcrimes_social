"""Format a database report and publish it to the enabled social platforms."""

import logging
from configparser import ConfigParser
from datetime import datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from image import generate_image
from platforms import meta, telegram, threads, x
from clients.meta import MetaError
from clients.telegram import TelegramError
from clients.threads import ThreadsError
from clients.x import XError
from string_adjustments import titlize

logger = logging.getLogger(__name__)

# Failures the clients report on purpose; anything else is logged with a traceback.
EXPECTED_ERRORS = (MetaError, TelegramError, ThreadsError, XError, ValueError, OSError)


def format_datetime(value: datetime | str) -> str:
    """Format a report timestamp for the post caption."""
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return parsed.strftime("%m/%d/%y %I:%M %p")


def format_report(crime) -> str:
    """Build the caption shared by the platform integrations."""
    return "\n".join((
        crime["title"] + (crime.get("emojis") or ""),
        f"Occurred at {titlize(crime['campus'])}, {crime['place']}",
        f"Case: {crime['case_id']}",
        f"Reported on {format_datetime(crime['report_dt'])}",
        f"Between {format_datetime(crime['start_dt'])} - {format_datetime(crime['end_dt'])}",
        f"Status: {crime['disposition'].title()}",
    ))


def notify_crime(crime, config: ConfigParser) -> bool:
    """Return whether every enabled platform published the report."""
    publishers = (
        ("META", meta.publish),
        ("TELEGRAM", telegram.publish),
        ("X", partial(x.publish, place=crime["place"])),
        ("THREADS", partial(threads.publish, meta_settings=config["META"] if config.has_section("META") else None)),
    )
    enabled = [
        (section, publish)
        for section, publish in publishers
        if config.getboolean(section, "ENABLE", fallback=False)
    ]
    if not enabled:
        return True

    case_id = crime["case_id"]
    message = format_report(crime)
    logger.info("Posting case %s: %s", case_id, crime["title"])
    logger.debug("Caption for case %s:\n%s", case_id, message)
    succeeded = True
    with TemporaryDirectory(prefix="ucfcrimes-social-") as temporary:
        image = Path(temporary) / "caseout.png"
        generate_image(crime, image, config)
        for section, publish in enabled:
            try:
                result = publish(config[section], image, message)
            except EXPECTED_ERRORS as error:
                logger.error("Case %s not posted to %s: %s", case_id, section, error)
                succeeded = False
            except Exception:
                logger.exception("Case %s not posted to %s: unexpected error", case_id, section)
                succeeded = False
            else:
                logger.info("Case %s posted to %s (%s)", case_id, section, result)

    return succeeded
