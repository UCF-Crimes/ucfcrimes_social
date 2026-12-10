"""Publish the previous day's UCF crime reports."""

import argparse
import logging
from configparser import ConfigParser
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

from logging_setup import setup_logging
from notify_case import notify_crime

logger = logging.getLogger("ucfcrimes_social")

# Coordinates and place names come from the geocoder's ucf_locations table. Until it places every
# campus lot and building, cases it couldn't place fall back to what's stored on crimes.
REPORTS_QUERY = """
    SELECT c.case_id, c.title, c.disposition, c.campus, c.address, c.report_dt, c.start_dt, c.end_dt,
           COALESCE(l.place, c.place, l.display, c.address) AS place,
           COALESCE(l.lat, c.lat) AS lat, COALESCE(l.lng, c.lng) AS lng
    FROM crimes c
    LEFT JOIN ucf_locations l ON l.location = c.address
    WHERE c.report_dt::date = %s
    ORDER BY c.report_dt, c.case_id
"""


def read_reports(config: ConfigParser, report_date: date):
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
        return cursor.fetchall()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.ini"), help="Path to the INI configuration")
    options = parser.parse_args(argv)
    setup_logging()
    config = ConfigParser(interpolation=None)
    with options.config.open(encoding="utf-8") as config_file:
        config.read_file(config_file)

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
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
