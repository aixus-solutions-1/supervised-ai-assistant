from app.artifacts import extract_artifacts, strip_artifacts_for_display


def test_extracts_a_code_block_with_language():
    text = "Try this:\n\n```python\nprint('hi')\n```\n\nLet me know if it helps."
    artifacts = extract_artifacts(text)

    assert len(artifacts) == 1
    assert artifacts[0]["kind"] == "code"
    assert artifacts[0]["language"] == "python"
    assert artifacts[0]["content"] == "print('hi')"


def test_extracts_a_pitch_draft_as_its_own_kind():
    text = '```pitch\nOur app helps you learn faster.\n```'
    artifacts = extract_artifacts(text)

    assert len(artifacts) == 1
    assert artifacts[0]["kind"] == "pitch"
    assert artifacts[0]["language"] == "pitch"
    assert artifacts[0]["content"] == "Our app helps you learn faster."


def test_extracts_an_html_block_as_webapp_kind():
    text = "```html\n<!doctype html>\n<html><body>Hi</body></html>\n```"
    artifacts = extract_artifacts(text)

    assert len(artifacts) == 1
    assert artifacts[0]["kind"] == "webapp"
    assert artifacts[0]["language"] == "html"


def test_extracts_an_htm_block_as_webapp_kind_too():
    text = "```htm\n<p>hi</p>\n```"
    artifacts = extract_artifacts(text)

    assert artifacts[0]["kind"] == "webapp"


def test_extracts_multiple_blocks_in_order():
    text = "First:\n```python\na = 1\n```\nThen:\n```javascript\nlet b = 2;\n```"
    artifacts = extract_artifacts(text)

    assert [a["language"] for a in artifacts] == ["python", "javascript"]


def test_block_with_no_language_tag_defaults_to_text():
    text = "```\nsome output\n```"
    artifacts = extract_artifacts(text)

    assert artifacts[0]["language"] == "text"
    assert artifacts[0]["kind"] == "code"


def test_no_fenced_blocks_returns_empty_list():
    assert extract_artifacts("just a normal reply, no code here") == []


def test_empty_fenced_block_is_skipped():
    text = "```python\n```"
    assert extract_artifacts(text) == []


def test_strip_replaces_block_with_a_short_marker():
    text = "Here you go:\n\n```python\nprint('hi')\n```\n\nGood luck!"
    stripped = strip_artifacts_for_display(text)

    assert "print('hi')" not in stripped
    assert "python code" in stripped
    assert "Here you go:" in stripped
    assert "Good luck!" in stripped


def test_strip_labels_a_pitch_block_distinctly():
    text = "```pitch\nOur app helps you learn faster.\n```"
    stripped = strip_artifacts_for_display(text)

    assert "pitch draft" in stripped
    assert "Our app helps you learn faster." not in stripped


def test_strip_labels_an_html_block_as_web_app():
    text = "```html\n<!doctype html>\n<html></html>\n```"
    stripped = strip_artifacts_for_display(text)

    assert "web app" in stripped
    assert "<html></html>" not in stripped


def test_strip_with_no_fenced_blocks_returns_text_unchanged():
    text = "just a normal reply, no code here"
    assert strip_artifacts_for_display(text) == text
