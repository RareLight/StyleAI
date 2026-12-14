import pytest

from routes.index import _extract_options


def test_all_defaults():
    opts = _extract_options({})
    assert opts["language"] == "German"
    assert opts["temperature"] == 0.2
    assert opts["generate_keywords"] is True
    assert opts["generate_caption"] is True
    assert opts["generate_title"] is True
    assert opts["generate_alt_text"] is True
    assert opts["submit_keywords"] is False
    assert opts["submit_folder_names"] is False
    assert opts["existing_keywords"] is None
    assert opts["keyword_categories"] == []
    assert opts["style_strength"] == 1.0
    assert opts["max_tokens"] is None
    assert opts["regenerate_metadata"] is True


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param(
            '{"People": ["Family"]}', {"People": ["Family"]}, id="json-object"
        ),
        pytest.param('["A", "B"]', ["A", "B"], id="json-list"),
        pytest.param("{not valid json", [], id="malformed-json"),
        pytest.param({"X": ["Y"]}, {"X": ["Y"]}, id="parsed-object"),
    ],
)
def test_keyword_categories(value, expected):
    assert (
        _extract_options({"keyword_categories": value})["keyword_categories"]
        == expected
    )


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param("-1.5", 0.0, id="below-zero"),
        pytest.param("9.9", 1.0, id="above-one"),
        pytest.param("0.7", 0.7, id="in-range"),
        pytest.param("not a number", 1.0, id="invalid"),
        pytest.param(None, 1.0, id="null"),
    ],
)
def test_style_strength(value, expected):
    assert _extract_options({"style_strength": value})["style_strength"] == expected


@pytest.mark.parametrize(
    "field, value, expected",
    [
        pytest.param("generate_keywords", "false", False, id="keywords-lowercase"),
        pytest.param("generate_caption", "FALSE", False, id="caption-uppercase"),
        pytest.param("submit_keywords", "True", True, id="submit-titlecase"),
        pytest.param("submit_folder_names", "TRUE", True, id="folders-uppercase"),
        pytest.param("generate_keywords", "yes", False, id="unrecognized"),
    ],
)
def test_boolean_coercion(field, value, expected):
    assert _extract_options({field: value})[field] is expected


@pytest.mark.parametrize(
    "flags, mode, capture",
    [
        pytest.param({"audit_llm_inputs": "true"}, False, False, id="capture-only"),
        pytest.param({"diagnostic_mode": "true"}, True, False, id="mode-only"),
        pytest.param(
            {"diagnostic_mode": "true", "audit_llm_inputs": "true"},
            True,
            True,
            id="both",
        ),
    ],
)
def test_diagnostic_capture_requires_both_flags(flags, mode, capture):
    opts = _extract_options(flags)
    assert opts["diagnostic_mode"] is mode
    assert opts["audit_llm_inputs"] is capture


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param("Alpha,Beta,Gamma", ["Alpha", "Beta", "Gamma"], id="csv"),
        pytest.param(
            '"  Alpha , Beta,  ,Gamma "',
            ["Alpha", "Beta", "Gamma"],
            id="json-quoted-csv",
        ),
        pytest.param(["Alpha", "  Beta  ", ""], ["Alpha", "Beta"], id="parsed-list"),
        pytest.param('["Alpha", "Beta"]', ["Alpha", "Beta"], id="json-list"),
    ],
)
def test_existing_keywords(value, expected):
    assert (
        _extract_options({"existing_keywords": value})["existing_keywords"] == expected
    )


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param({"regenerateMetadata": "false"}, id="camel-case"),
        pytest.param(
            {"regenerate_metadata": "false", "regenerateMetadata": "true"},
            id="snake-case-wins",
        ),
    ],
)
def test_regenerate_metadata_disabled(flags):
    assert _extract_options(flags)["regenerate_metadata"] is False


def test_keyword_secondary_language_empty_becomes_none():
    assert (
        _extract_options({"keyword_secondary_language": ""})[
            "keyword_secondary_language"
        ]
        is None
    )


def test_temperature_float_coerced():
    assert _extract_options({"temperature": "0.7"})["temperature"] == 0.7


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param(None, None, id="null"),
        pytest.param(1024, 1024, id="integer"),
        pytest.param("2048", 2048, id="numeric-string"),
        pytest.param(0, 1, id="zero"),
        pytest.param(-512, 1, id="negative"),
        pytest.param("abc", None, id="non-numeric"),
    ],
)
def test_max_tokens(value, expected):
    assert _extract_options({"max_tokens": value})["max_tokens"] == expected
