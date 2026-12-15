from datetime import datetime, timedelta, timezone

from scripts.should_scrape import decide, parse_time

NOW = datetime(2026, 12, 16, 6, 17, tzinfo=timezone.utc)
WEEK = timedelta(days=6)


def test_fresh_published_data_skips_the_scrape():
    scrape, reason = decide(NOW - timedelta(days=2), None, NOW, WEEK)
    assert scrape is False
    assert "fresh" in reason


def test_stale_data_scrapes():
    assert decide(NOW - timedelta(days=8), None, NOW, WEEK)[0] is True


def test_recent_pending_pull_request_skips_the_scrape():
    scrape, reason = decide(NOW - timedelta(days=11), NOW - timedelta(days=1), NOW, WEEK)
    assert scrape is False
    assert "pull request" in reason


def test_old_pending_pull_request_does_not_block():
    assert decide(NOW - timedelta(days=11), NOW - timedelta(days=9), NOW, WEEK)[0] is True


def test_unknown_inputs_never_block_a_scrape():
    assert decide(None, None, NOW, WEEK)[0] is True


def test_boundary_is_exclusive():
    assert decide(NOW - WEEK, None, NOW, WEEK)[0] is True


def test_parse_time_handles_z_suffix_naive_and_junk():
    assert parse_time("2026-12-15T00:02:45.051051Z") == datetime(2026, 12, 15, 0, 2, 45, 51051, tzinfo=timezone.utc)
    assert parse_time("2026-12-15T00:02:45").tzinfo is timezone.utc
    assert parse_time("not a date") is None
    assert parse_time(None) is None
