from apps.files import notefmt


def links(text):
    return [(link.target, link.subpath, link.alias, link.embed) for link in notefmt.parse(text).links]


def tags(text):
    return {tag.name: (tag.in_frontmatter, tag.in_body) for tag in notefmt.parse(text).tags}


# --- links -----------------------------------------------------------------------


def test_plain_link():
    assert links("See [[Plan]].") == [("Plan", "", "", False)]


def test_alias():
    assert links("[[Projects/Plan|the plan]]") == [("Projects/Plan", "", "the plan", False)]


def test_heading_with_alias_and_nested_heading():
    assert links("[[Plan#Week 1#Monday|monday]]") == [("Plan", "Week 1#Monday", "monday", False)]


def test_block_reference():
    assert links("[[Plan#^a1b2c3]]") == [("Plan", "^a1b2c3", "", False)]


def test_heading_in_the_same_note():
    assert links("[[#Goals]]") == [("", "Goals", "", False)]


def test_embeds():
    assert links("![[photo.png]] and ![[Plan#Goals|g]]") == [
        ("photo.png", "", "", True),
        ("Plan", "Goals", "g", True),
    ]


def test_escaped_pipe_in_a_table():
    assert links("| [[Plan\\|plan]] | due |") == [("Plan", "", "plan", False)]


def test_positions_point_at_the_link():
    parsed = notefmt.parse("ab [[X]] ![[Y]]")
    assert [link.position for link in parsed.links] == [3, 9]


def test_empty_links_are_ignored():
    assert links("[[]] [[ ]] [[|x]] [[#]]") == []


def test_links_in_frontmatter_count():
    assert links('---\nrelated: "[[Other]]"\n---\nBody [[Plan]]') == [("Other", "", "", False), ("Plan", "", "", False)]


# --- code ------------------------------------------------------------------------


def test_nothing_in_code_counts():
    text = "```\n[[A]] #a\n```\n`[[B]] #b` [[C]] #c\n~~~md\n#d [[D]]\n~~~\n"
    assert links(text) == [("C", "", "", False)]
    assert tags(text) == {"c": (False, True)}


def test_an_unclosed_fence_runs_to_the_end():
    assert tags("#before\n```\n#a\n[[A]]\n") == {"before": (False, True)}


def test_fence_closes_only_with_enough_markers():
    assert tags("````\n```\n#inside\n````\n#after") == {"after": (False, True)}


def test_one_line_triple_backticks_are_inline_code():
    assert tags("```js #inline``` #real") == {"real": (False, True)}


def test_indented_fence_and_fence_in_a_callout():
    text = "- item\n    ```\n    #a\n    ```\n> [!note] Title\n> ```\n> #b\n> ```\n> #c\n"
    assert tags(text) == {"c": (False, True)}


def test_double_backtick_inline_code():
    assert tags("``a ` #x`` #y") == {"y": (False, True)}


def test_a_lone_backtick_is_just_a_backtick():
    assert tags("it's a ` lone backtick #tag") == {"tag": (False, True)}


def test_inline_code_does_not_cross_a_blank_line():
    assert tags("a ` b\n\n#tag `c`") == {"tag": (False, True)}


def test_dataview_block_tags_dont_count():
    assert tags('```dataview\nTABLE file.tags\nWHERE contains(tags, "#x")\n```\n') == {}


# --- tags ------------------------------------------------------------------------


def test_tag_rules():
    text = (
        "#idea at the start, mid #project/sub, end #todo.\n"
        "not tags: a#b, #1984, # heading, [[Note#Heading]], https://x.com/#frag, \\#escaped\n"
        "#y1984 #café"
    )
    assert set(tags(text)) == {"idea", "project/sub", "todo", "y1984", "café"}


def test_headings_are_not_tags():
    assert tags("# Title\n## Sub\n###### Deep") == {}


def test_tags_are_one_per_note_ignoring_case():
    parsed = notefmt.parse("#Idea and #idea and #IDEA")
    assert [(t.name, t.key) for t in parsed.tags] == [("Idea", "idea")]


def test_frontmatter_tags_as_a_block_list():
    text = "---\ntags:\n  - one\n  - '#two'\n---\nbody #three"
    assert tags(text) == {"one": (True, False), "two": (True, False), "three": (False, True)}


def test_frontmatter_tags_as_a_list_at_key_indent():
    assert tags("---\ntags:\n- one\n- two\n---\n") == {"one": (True, False), "two": (True, False)}


def test_frontmatter_tags_as_a_flow_list():
    assert tags("---\ntags: [a, nested/b]\n---\n") == {"a": (True, False), "nested/b": (True, False)}


def test_frontmatter_tags_as_a_string():
    assert set(tags("---\ntags: a, b c\n---\n")) == {"a", "b", "c"}
    assert tags("---\ntag: solo\n---\n") == {"solo": (True, False)}


def test_a_tag_in_both_places():
    assert tags("---\ntags: [x]\n---\n#X") == {"x": (True, True)}


def test_hash_in_frontmatter_is_not_a_body_tag():
    parsed = notefmt.parse("---\ntitle: a #b\ncolor: '#fff'\ntags: #c\n---\nBody")
    assert parsed.tags == []
    assert parsed.frontmatter == {"title": "a", "color": "#fff", "tags": None}


# --- frontmatter -----------------------------------------------------------------


def test_frontmatter_values():
    text = (
        "---\n"
        'title: "Plan: 2025"\n'
        'aliases: [Plan, "The Plan"]\n'
        "count: 3\n"
        "ratio: 0.5\n"
        "done: false\n"
        "empty:\n"
        "date: 2025-01-02\n"
        "zip: 02134\n"
        "it's: 'it''s'\n"
        "nested:\n"
        "  a: 1\n"
        "  b: [x]\n"
        "people:\n"
        "  - name: Avery\n"
        "    role: edit\n"
        "summary: |\n"
        "  line one\n"
        "  line two\n"
        "folded: >-\n"
        "  one\n"
        "  two\n"
        "---\n"
        "Body"
    )
    parsed = notefmt.parse(text)
    assert parsed.frontmatter_valid
    assert parsed.frontmatter == {
        "title": "Plan: 2025",
        "aliases": ["Plan", "The Plan"],
        "count": 3,
        "ratio": 0.5,
        "done": False,
        "empty": None,
        "date": "2025-01-02",
        "zip": "02134",
        "it's": "it's",
        "nested": {"a": 1, "b": ["x"]},
        "people": [{"name": "Avery", "role": "edit"}],
        "summary": "line one\nline two\n",
        "folded": "one two",
    }
    assert text[parsed.body_start :] == "Body"


def test_frontmatter_it_cant_read_is_flagged_not_fatal():
    parsed = notefmt.parse("---\ntitle: ok\njust words\nlist: [unclosed\n---\n#tag")
    assert not parsed.frontmatter_valid
    assert parsed.frontmatter["title"] == "ok"
    assert tags("---\ntitle: ok\njust words\n---\n#tag") == {"tag": (False, True)}


def test_frontmatter_only_on_the_first_line():
    parsed = notefmt.parse("\n---\ntags: [a]\n---\n")
    assert (parsed.frontmatter, parsed.body_start, parsed.tags) == ({}, 0, [])


def test_unclosed_frontmatter_is_body():
    parsed = notefmt.parse("---\ntitle: x\n#tag")
    assert parsed.frontmatter == {}
    assert [t.name for t in parsed.tags] == ["tag"]


def test_crlf_line_endings():
    assert tags("---\r\ntags: [a]\r\n---\r\n#b\r\n") == {"a": (True, False), "b": (False, True)}


def test_byte_order_mark():
    assert tags("\ufeff---\ntags: [a]\n---\n") == {"a": (True, False)}
    assert tags("\ufeff#a") == {"a": (False, True)}


def test_empty_frontmatter_and_empty_note():
    assert notefmt.parse("---\n---\n").frontmatter == {}
    assert notefmt.parse("").links == []
