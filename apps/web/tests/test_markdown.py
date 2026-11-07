import pytest

from apps.files import notes, reading
from apps.files.models import File, Folder
from apps.users.models import User
from apps.web import markdown


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


def note(owner, path, data=b"x"):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    return notes.create_file(owner, folder, name, data, author=owner, ops=[{"op": "import"}])


@pytest.fixture
def render(aaron):
    here = note(aaron, "Projects/Here.md")
    note(aaron, "Projects/Plan.md")
    note(aaron, "Projects/diagram.png", b"\x89PNG")
    note(aaron, "Projects/spec.pdf", b"%PDF")
    note(aaron, "Personal/My note.md")

    def go(text):
        vault = reading.Vault.for_user(aaron)
        return markdown.render(text, markdown.Linker.for_entries(vault.entries.values(), vault.entries[here.id]))

    return go


def url(name):
    file = File.objects.get(name=name)
    kind = "a" if file.kind == File.Kind.ATTACHMENT else "n"
    return f"/{kind}/{file.id}" + ("/" if kind == "n" else "")


def test_raw_html_is_never_rendered(render):
    html = render('<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\nok <b>bold</b>')
    assert "<script>" not in html and "<img src=x" not in html and "<b>" not in html
    assert "&lt;script&gt;" in html


def test_javascript_links_are_dropped(render):
    html = render("[click](javascript:alert(1)) and [[x|<script>]]")
    assert 'href="javascript' not in html  # markdown-it leaves it as text
    assert "<script>" not in html


def test_wikilinks_resolve_for_the_reader(render):
    html = render("[[Plan]], [[Projects/Plan#Goals and more|the goals]], [[Nowhere]] and [[#Top]]")
    assert f'<a class="internal" href="{url("Plan.md")}">Plan</a>' in html
    assert f'<a class="internal" href="{url("Plan.md")}#goals-and-more">the goals</a>' in html
    assert '<span class="unresolved">Nowhere</span>' in html
    assert '<a class="internal" href="#top">Top</a>' in html


def test_embeds(render):
    html = render("![[diagram.png]] ![[diagram.png|300]] ![[spec.pdf]] ![[Plan]]")
    assert f'<img src="{url("diagram.png")}" alt="diagram.png" loading="lazy">' in html
    assert f'<img src="{url("diagram.png")}" alt="diagram.png" width="300" loading="lazy">' in html
    assert f'<a class="internal embed" href="{url("spec.pdf")}">spec.pdf</a>' in html
    assert f'<a class="internal embed" href="{url("Plan.md")}">Plan</a>' in html


def test_relative_markdown_links_and_images(render):
    html = render("[mine](../Personal/My%20note.md) ![d](diagram.png) [gone](Gone.md) [web](https://example.com)")
    assert f'href="{url("My note.md")}"' in html
    assert f'src="{url("diagram.png")}"' in html
    assert '<a class="unresolved">gone</a>' in html
    assert '<a href="https://example.com" rel="noopener noreferrer">web</a>' in html


def test_tags_link_to_tag_search_but_not_headings_or_code(render):
    html = render("# Heading\nSome #idea and #nested/tag, not a#b or #1984.\n\n`#code`\n")
    assert '<a class="tag" href="/search/?tag=idea">#idea</a>' in html
    assert '<a class="tag" href="/search/?tag=nested%2Ftag">#nested/tag</a>' in html
    assert "a#b" in html and "#1984" in html
    assert "<code>#code</code>" in html
    assert '<h1 id="heading">Heading</h1>' in html


def test_wikilinks_in_code_stay_as_written(render):
    html = render("`[[Plan]]`\n\n```\n[[Plan]]\n```\n")
    assert "internal" not in html
    assert html.count("[[Plan]]") == 2


def test_callouts(render):
    html = render("> [!warning] Careful now\n> The body.\n\n> [!note]\n> Untitled.\n\n> plain quote\n")
    assert '<blockquote class="callout callout-warning">\n<p class="callout-title">Careful now</p>' in html
    assert "The body." in html and "[!warning]" not in html
    assert '<p class="callout-title">Note</p>' in html
    assert "<blockquote>\n<p>plain quote</p>" in html


def test_headings_get_unique_ids(render):
    html = render("## Week 1\n## Week 1\n## Ünïcode & stuff")
    assert '<h2 id="week-1">' in html and '<h2 id="week-1-1">' in html
    assert '<h2 id="ünïcode-stuff">' in html


def test_tables_tasks_and_line_breaks(render):
    html = render("| a | b |\n|---|---|\n| 1 | 2 |\n\n- [ ] todo\n- [x] done\n\nline one\nline two\n")
    assert "<table>" in html
    assert 'type="checkbox"' in html and "disabled" in html
    assert "line one<br" in html
