from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError

from apps.files import daily, editing
from apps.users.models import User

DENVER = ZoneInfo("America/Denver")
NOW = datetime(2026, 11, 7, 14, 5, 9, tzinfo=DENVER)


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.mark.parametrize(
    "fmt, expected",
    [
        ("YYYY-MM-DD", "2026-11-07"),
        ("YYYY/MM/DD", "2026/11/07"),
        ("dddd [the] Do", "Saturday the 7th"),
        ("ddd, MMM D YY", "Sat, Nov 7 26"),
        ("MMMM Mo", "November 11th"),
        ("HH:mm:ss", "14:05:09"),
        ("h:mm A", "2:05 PM"),
        ("[YYYY is] YYYY", "YYYY is 2026"),
        ("DDDD d", "311 6"),
    ],
)
def test_moment_formats(fmt, expected):
    assert daily.format_moment(NOW, fmt) == expected


@pytest.mark.parametrize("day, suffix", [(1, "1st"), (2, "2nd"), (3, "3rd"), (11, "11th"), (12, "12th"), (13, "13th"), (21, "21st"), (22, "22nd"), (30, "30th")])
def test_ordinals(day, suffix):
    assert daily.format_moment(NOW.replace(day=day), "Do") == suffix


def test_render_fills_obsidian_placeholders():
    template = (
        '---\ncreated: "{{date:YYYY-MM-DD}}"\n---\n# {{title}}\n{{date}} {{time}} {{ time:h A }}\n'
        "Date: [[Daily/{{date:YYYY}}/{{date:MM}}/{{date:DD}}|{{date:YYYY-MM-DD}}]]\n<% tp.date.now() %>\n"
    )
    assert daily.render(template, title="Shed", now=NOW) == (
        '---\ncreated: "2026-11-07"\n---\n# Shed\n2026-11-07 14:05 2 PM\n'
        "Date: [[Daily/2026/11/07|2026-11-07]]\n<% tp.date.now() %>\n"
    )


def test_daily_path(settings):
    assert daily.daily_path(date(2026, 1, 5)) == "Daily/2026-01-05.md"
    settings.DAILY_NOTES_FOLDER, settings.DAILY_NOTES_FORMAT = "/Journal/", "YYYY/MM/DD"
    assert daily.daily_path(date(2026, 1, 5)) == "Journal/2026/01/05.md"


def test_daily_note_is_found_or_made(aaron):
    editing.create_note(aaron, "_Templates/daily", "# {{date:dddd [the] Do}}\n")
    made, created = daily.daily_note(aaron, date(2026, 11, 8))
    assert created and made.path == "Daily/2026-11-08.md"
    assert editing._read(made) == "# Sunday the 8th\n"
    again, created = daily.daily_note(aaron, date(2026, 11, 8))
    assert (again.id, created) == (made.id, False)


def test_daily_note_without_a_template_starts_empty(aaron):
    made, _ = daily.daily_note(aaron, date(2026, 11, 8))
    assert editing._read(made) == ""


def test_someone_elses_daily_note_isnt_yours(aaron):
    avery = User.objects.create_user("avery")
    theirs = editing.create_note(avery, "Daily/2026/11/08", "theirs")
    from apps.files import sharing

    sharing.share(avery, theirs.file.folder.parent.parent, "aaron", "edit")
    made, created = daily.daily_note(aaron, date(2026, 11, 8))
    assert created and made.owner == aaron


def test_templates_and_create_from_template(aaron):
    editing.create_note(aaron, "_Templates/project", "# {{title}}\n")
    editing.create_note(aaron, "_Templates/person", "# {{title}}\n")
    editing.create_note(aaron, "Projects/project", "not a template")
    assert daily.templates(aaron) == ["person", "project"]
    state = daily.create_from_template(aaron, "_Templates/project.md", "Projects/Shed")
    assert state.text == "# Shed\n"
    with pytest.raises(ValidationError):
        daily.create_from_template(aaron, "nope", "X")
