"""Rendering a note's Markdown for the web UI.

CommonMark (markdown-it-py) with tables, strikethrough, task lists, and
footnotes, plus what Obsidian vaults lean on:

- [[wikilinks]], [[Note#Heading]], [[Note|alias]], resolved for the reader
  the way Obsidian resolves them (apps.files.notes.LinkResolver), among the
  notes and attachments they can open. One that points at nothing they can
  open renders as plain text, so it doesn't reveal what else exists.
- ![[embeds]]: images show inline (![[photo.png|300]] sets the width);
  anything else is a link. Notes aren't transcluded.
- Relative Markdown links and images ([x](Other%20note.md), ![](a.png))
  resolve the same way.
- #tags link to the notes with that tag.
- Callouts (> [!warning] Title) get a class and a title line.
- Headings get ids, so [[Note#Heading]] lands on the heading.
- Line breaks are kept, as Obsidian shows them by default.

Raw HTML in a note is never rendered (html=False): it shows as text. That
keeps a pasted <script> or <iframe> from running in vJournal's origin.
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from dataclasses import dataclass, field

from django.urls import reverse
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.tasklists import tasklists_plugin

from apps.files.models import File
from apps.files.notes import LinkResolver, content_type_for

_WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
_TAG = re.compile(r"#([^\s!\"#$%&'()*+,.:;<=>?@\[\\\]^`{|}~]+)")
_CALLOUT = re.compile(r"\[!([\w-]+)\]([+-]?)[ \t]*([^\n]*)\n?")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_WIDTH = re.compile(r"^(\d{1,4})(?:x\d{1,4})?$")


@dataclass
class Linker:
    """Where a link in one note goes, for one reader."""

    resolver: LinkResolver
    source_path: str  # the note's path as the reader sees it
    note_id: object = None
    slugs: dict = field(default_factory=dict)

    @classmethod
    def for_entries(cls, entries, source) -> Linker:
        return cls(LinkResolver([(e.file, e.path) for e in entries]), source.path, source.file.id)

    def resolve(self, target: str) -> File | None:
        return self.resolver.resolve(target, self.source_path)

    def url(self, file: File, subpath: str = "") -> str:
        if file.kind == File.Kind.ATTACHMENT:
            return reverse("attachment", args=[file.id])
        if file.kind == File.Kind.LIST:
            return reverse("list", args=[file.id])
        url = reverse("note", args=[file.id])
        return url + _fragment(subpath)

    def tag_url(self, name: str) -> str:
        return reverse("search") + "?" + urllib.parse.urlencode({"tag": name})


def render(text: str, linker: Linker) -> str:
    return _md.render(text, {"linker": linker})


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"[\s_-]+", "-", text).strip("-") or "section"


def _fragment(subpath: str) -> str:
    heading = subpath.split("#")[-1].strip() if subpath else ""
    if not heading or heading.startswith("^"):  # block references have no anchor here
        return ""
    return "#" + slugify(heading)


def is_image(file: File) -> bool:
    return content_type_for(file).startswith("image/")


# --- parsing --------------------------------------------------------------------------


def _wikilink_rule(state, silent: bool) -> bool:
    if state.src[state.pos] not in "![":
        return False
    m = _WIKILINK.match(state.src, state.pos)
    if not m:
        return False
    if not silent:
        inner = m.group(2).replace("\\|", "|")
        target_part, _, alias = inner.partition("|")
        target, _, subpath = target_part.partition("#")
        token = state.push("wikilink", "", 0)
        token.meta = {"embed": bool(m.group(1)), "target": target.strip(), "subpath": subpath.strip(), "alias": alias.strip()}
    state.pos = m.end()
    return True


def _tag_rule(state, silent: bool) -> bool:
    pos = state.pos
    if state.src[pos] != "#" or (pos > 0 and not state.src[pos - 1].isspace()):
        return False
    m = _TAG.match(state.src, pos)
    if not m or m.group(1).isdigit():
        return False
    if not silent:
        token = state.push("tag", "", 0)
        token.meta = {"name": m.group(1)}
    state.pos = m.end()
    return True


def _callouts(state) -> None:
    """> [!type] Title: mark the blockquote and lift the title out of its text."""
    tokens = state.tokens
    for i, token in enumerate(tokens):
        if token.type != "blockquote_open" or i + 2 >= len(tokens) or tokens[i + 2].type != "inline":
            continue
        inline = tokens[i + 2]
        m = _CALLOUT.match(inline.content)
        if not m:
            continue
        kind = m.group(1).lower()
        token.attrSet("class", f"callout callout-{kind}")
        token.meta = {"callout_title": m.group(3).strip() or kind.capitalize()}
        inline.content = inline.content[m.end() :]


def _heading_ids(state) -> None:
    seen: dict[str, int] = {}
    tokens = state.tokens
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or i + 1 >= len(tokens):
            continue
        text = "".join(c.content for c in tokens[i + 1].children or [] if c.type in ("text", "code_inline"))
        slug = slugify(text)
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        token.attrSet("id", slug if not count else f"{slug}-{count}")


# --- rendering ------------------------------------------------------------------------


def _render_wikilink(self, tokens, idx, options, env) -> str:
    meta = tokens[idx].meta
    linker: Linker = env["linker"]
    target, subpath, alias = meta["target"], meta["subpath"], meta["alias"]
    label = alias or (f"{target} › {subpath}" if target and subpath else target or subpath)

    if not target:  # [[#Heading]]: this note
        return f'<a class="internal" href="{_fragment(subpath) or "#"}">{escapeHtml(label)}</a>'
    file = linker.resolve(target)
    if file is None:
        return f'<span class="unresolved">{escapeHtml(label)}</span>'
    url = escapeHtml(linker.url(file, subpath))
    if meta["embed"] and file.kind == File.Kind.ATTACHMENT and is_image(file):
        width = _WIDTH.match(alias)
        size = f' width="{width.group(1)}"' if width else ""
        alt = escapeHtml(target if width else (alias or target))
        return f'<img src="{url}" alt="{alt}"{size} loading="lazy">'
    css = "internal embed" if meta["embed"] else "internal"
    return f'<a class="{css}" href="{url}">{escapeHtml(label)}</a>'


def _render_tag(self, tokens, idx, options, env) -> str:
    name = tokens[idx].meta["name"]
    return f'<a class="tag" href="{escapeHtml(env["linker"].tag_url(name))}">#{escapeHtml(name)}</a>'


def _local(href: str) -> str | None:
    """A relative link or image source, as a vault path, or None."""
    if not href or href.startswith(("#", "/")) or _SCHEME.match(href):
        return None
    return urllib.parse.unquote(href.split("#", 1)[0])


def _render_link_open(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    href = token.attrGet("href") or ""
    if (path := _local(href)) is not None:
        file = env["linker"].resolve(path)
        if file is not None:
            subpath = urllib.parse.unquote(href.partition("#")[2])
            token.attrSet("href", env["linker"].url(file, subpath))
            token.attrSet("class", "internal")
        else:
            token.attrs.pop("href", None)
            token.attrSet("class", "unresolved")
    elif _SCHEME.match(href):
        token.attrSet("rel", "noopener noreferrer")
    return self.renderToken(tokens, idx, options, env)


def _render_image(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    if (path := _local(token.attrGet("src") or "")) is not None:
        file = env["linker"].resolve(path)
        token.attrSet("src", env["linker"].url(file) if file is not None else "")
    token.attrSet("loading", "lazy")
    return self.image(tokens, idx, options, env)


def _render_blockquote_open(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    html = self.renderToken(tokens, idx, options, env)
    if token.meta and "callout_title" in token.meta:
        html += f'<p class="callout-title">{escapeHtml(token.meta["callout_title"])}</p>\n'
    return html


def _build() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": False})
    md.enable(["table", "strikethrough"])
    md.use(tasklists_plugin)
    md.use(footnote_plugin)
    md.inline.ruler.before("link", "wikilink", _wikilink_rule)
    md.inline.ruler.before("link", "tag", _tag_rule)
    md.core.ruler.after("block", "callouts", _callouts)
    md.core.ruler.push("heading_ids", _heading_ids)
    md.add_render_rule("wikilink", _render_wikilink)
    md.add_render_rule("tag", _render_tag)
    md.add_render_rule("link_open", _render_link_open)
    md.add_render_rule("image", _render_image)
    md.add_render_rule("blockquote_open", _render_blockquote_open)
    return md


_md = _build()
