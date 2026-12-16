"""Publish the previous day's UCF crime reports.

    uv run src [--config config.ini]                 # refresh tokens, then publish
    uv run src credentials status|refresh|set ...    # see credentials.py
"""

import argparse
import logging
import sys
from configparser import ConfigParser
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

import credentials
from logging_setup import setup_logging
from notify_case import notify_crime
from string_adjustments import set_title_words

logger = logging.getLogger("ucfcrimes_social")

# Each case with its coordinates and the text to show for its location, from the geocoder's view
# (central-florida-geocoder), which owns every location and fallback rule. emojis_for() and its
# crime_emojis rules come from ucfcrimes_db.
REPORTS_QUERY = """
    SELECT case_id, title, emojis_for(title) AS emojis, disposition, campus, address,
           report_dt, start_dt, end_dt, place, lat, lng
    FROM ucf_crimes_geo
    WHERE report_dt::date = %s
    ORDER BY report_dt, case_id
"""


def read_reports(config: ConfigParser, report_date: date):
    """The day's reports. Also loads the title-casing words (title_words) used to format them."""
    db = config["POSTGRESQL"] if config.has_section("POSTGRESQL") else config["postgresql"]
    with closing(psycopg2.connect(
        host=db["host"],
        port=db.getint("port", fallback=None),
        dbname=db["database"],
        user=db["user"],
        password=db.get("password", ""),
        connect_timeout=15,
    )) as connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(REPORTS_QUERY, (report_date,))
        reports = cursor.fetchall()
        cursor.execute("SELECT word, written FROM title_words")
        set_title_words({row["word"]: row["written"] for row in cursor.fetchall()})
        return reports


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["credentials"]:
        setup_logging()
        return credentials.main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("config.ini"), help="Path to the INI configuration")
    options = parser.parse_args(argv)
    setup_logging()
    config = ConfigParser(interpolation=None)
    with options.config.open(encoding="utf-8") as config_file:
        config.read_file(config_file)

    # Before posting, so a refreshed Page token is used straight away. A failure here
    # never stops the run: the current tokens usually still have weeks left.
    try:
        credentials_ok = credentials.refresh_credentials(config, options.config)
    except Exception:
        logger.exception("Token refresh failed unexpectedly; posting with the current tokens")
        credentials_ok = False

    yesterday = date.today() - timedelta(days=1)
    reports = read_reports(config, yesterday)
    logger.info("%d reports for %s", len(reports), yesterday.isoformat())

    failures = 0
    for report in reports:
        try:
            if not notify_crime(report, config):
                failures += 1
        except Exception:
            logger.exception("Case %s could not be prepared", report["case_id"])
            failures += 1
    if failures:
        logger.error("%d of %d cases were not posted everywhere", failures, len(reports))
    return 1 if failures or not credentials_ok else 0


if __name__ == "__main__":
    raise SystemExit(main())
