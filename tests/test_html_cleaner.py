from src.utils.html_cleaner import sanitize_html, fix_html_tags, strip_html


def test_sanitize_html_removes_thinking_and_tool_names():
    text = """
thinking: should be removed
resolve_overlaps and shift_day_schedule [ID: 123]
**Bold** text
"""
    result = sanitize_html(text)

    assert "thinking" not in result.lower()
    assert "resolve_overlaps" not in result
    assert "shift_day_schedule" not in result
    assert "ID:" not in result
    assert "<b>Bold</b>" in result


def test_fix_html_tags_strips_disallowed_and_attrs():
    html = "<div><b style='x'>Bold</b><script>alert</script><a href='x' onclick='y'>link</a></div>"
    result = fix_html_tags(html)

    assert "<div>" not in result
    assert "<script>" not in result
    assert "onclick" not in result
    assert "<b>Bold</b>" in result
    assert "<a href=\"x\">link</a>" in result


def test_strip_html_returns_text_only():
    html = "<b>Hello</b> <i>world</i>"
    result = strip_html(html)
    assert result == "Hello world"