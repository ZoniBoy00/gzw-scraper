#!/usr/bin/env python3
"""Decide whether a scheduled scrape is needed, so backup cron triggers do not scrape needlessly.

GitHub drops or delays scheduled workflows. The scrape workflow therefore has extra backup
triggers and asks this script first: scrape unless the published data is fresh or a data
pull request from a recent scrape is still waiting for review. Manual runs skip this check.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Optional

API_VERSION_URL = "https://gzw-data.dev/api/v1/version"
PULLS_URL = "https://api.github.com/repos/ZoniBoy00/gzw-data/pulls?state=open&head=ZoniBoy00:scrape/data-update"


def parse_time(value: object) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def decide(last_scrape: Optional[datetime], pending_pr_created: Optional[datetime], now: datetime, max_age: timedelta) -> tuple[bool, str]:
    """Return ``(scrape, reason)``. Unknown inputs never block a scrape."""
    if last_scrape is not None and now - last_scrape < max_age:
        return False, f"published data is fresh (last full scrape {last_scrape.isoformat()})"
    if pending_pr_created is not None and now - pending_pr_created < max_age:
        return False, f"a data pull request from {pending_pr_created.isoformat()} is waiting for review"
    return True, "published data is stale or unknown and no recent data pull request is waiting"


def fetch_json(url: str, token: Optional[str] = None) -> object:
    headers = {"Accept": "application/json", "User-Agent": "gzw-scraper-schedule-guard"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
        return json.load(response)


def lookup() -> tuple[Optional[datetime], Optional[datetime]]:
    last_scrape = pending = None
    try:
        data = fetch_json(API_VERSION_URL)
        last_scrape = parse_time(data.get("data", {}).get("lastFullScrapeAt")) if isinstance(data, dict) else None
    except (OSError, ValueError) as exc:
        print(f"Could not read the published scrape time: {exc}", file=sys.stderr)
    try:
        pulls = fetch_json(PULLS_URL, os.environ.get("GITHUB_TOKEN"))
        if isinstance(pulls, list) and pulls:
            pending = parse_time(pulls[0].get("created_at"))
    except (OSError, ValueError) as exc:
        print(f"Could not read the open data pull request: {exc}", file=sys.stderr)
    return last_scrape, pending


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-age-days", type=float, default=6.0)
    args = parser.parse_args()
    scrape, reason = decide(*lookup(), now=datetime.now(timezone.utc), max_age=timedelta(days=args.max_age_days))
    print(f"scrape={'true' if scrape else 'false'}\nreason={reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"scrape={'true' if scrape else 'false'}\nreason={reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
