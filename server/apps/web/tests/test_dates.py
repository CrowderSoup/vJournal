"""Dates, said the short way vTodo says them too: "Today", "Yesterday",
"Nov 6", and the year only when it isn't this one."""

import datetime

from django.utils import timezone

from apps.web.templatetags.names import changed


def test_today_and_yesterday_by_name():
    now = timezone.now()
    assert changed(now) == "Today"
    assert changed(now - datetime.timedelta(days=1)) == "Yesterday"
    # In the middle of a sentence: "Edited today".
    assert changed(now, "mid") == "today"
    assert changed(now - datetime.timedelta(days=1), "mid") == "yesterday"


def test_the_year_only_when_it_isnt_this_one():
    today = timezone.localdate()
    earlier = today - datetime.timedelta(days=3)
    if earlier.year == today.year:
        assert changed(earlier) == f"{earlier:%b} {earlier.day}"
    last_year = today.replace(year=today.year - 1, day=min(today.day, 28))
    assert changed(last_year) == f"{last_year:%b} {last_year.day}, {last_year.year}"
    assert changed(None) == ""
