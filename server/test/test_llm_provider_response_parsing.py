"""Shared vision prompt, schema and structured response handling."""

import io

import pytest
from PIL import Image

from providers.base import MetadataGenerationRequest


def _jpeg_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def _request(**overrides):
    defaults = dict(
        image_data=_jpeg_bytes(),
        uuid="uuid-1",
        provider="test",
        model="test-model",
        generate_keywords=True,
        generate_caption=True,
        generate_title=False,
        generate_alt_text=False,
        language="English",
        temperature=0.2,
        max_tokens=None,
        system_prompt=None,
        user_prompt=None,
        submit_keywords=False,
        submit_folder_names=False,
        existing_keywords=None,
    )
    defaults.update(overrides)
    return MetadataGenerationRequest(**defaults)


@pytest.fixture
def provider(mocker):
    from providers.local_chat import LocalChatProvider

    provider = LocalChatProvider("http://localhost:8080", "test-model")
    mocker.patch.object(provider, "_complete")
    return provider


def test_keyword_normalization_removes_placeholder_values(provider):
    provider._complete.return_value = {
        "choices": [
            {
                "message": {
                    "content": """{
        "keywords": {
            "Animals": ["None", "Dog", "N/A"],
            "Weather": ["Not Applicable"],
            "Objects": [
                {"name": "Null"},
                {"name": "Car", "aliases": ["None", "Automobile"]}
            ]
        },
        "caption": "scene"
    }"""
                }
            }
        ]
    }
    response = provider.generate_metadata(
        _request(
            model=provider.key, keyword_categories=["Animals", "Weather", "Objects"]
        )
    )
    assert response.success
    assert response.keywords == {
        "Animals": ["Dog"],
        "Objects": [{"name": "Car", "aliases": ["Automobile"]}],
    }


@pytest.mark.parametrize(
    "content", ["", "not json", "[]", "{}", '{"keywords":[],"caption":false}']
)
def test_invalid_output_is_rejected(provider, content):
    provider._complete.return_value = {"choices": [{"message": {"content": content}}]}
    assert not provider.generate_metadata(_request(model=provider.key)).success


def test_only_requested_fields_and_usage_are_returned(provider):
    provider._complete.return_value = {
        "choices": [
            {"message": {"content": '{"keywords":["Dog"],"caption":"hidden"}'}}
        ],
        "usage": {"prompt_tokens": 13, "completion_tokens": 7},
    }
    response = provider.generate_metadata(
        _request(model=provider.key, generate_caption=False, max_tokens=101)
    )
    assert response.success and response.caption is None
    assert response.keywords == ["Dog"]
    assert (response.input_tokens, response.output_tokens) == (13, 7)
    assert set(provider._complete.call_args.args[0]) == {
        "model",
        "messages",
        "response_format",
    }
    assert response.timing["provider_total_ms"] >= 0


def test_default_metadata_prompts_request_specific_searchable_details(provider):
    request = _request(generate_alt_text=True)

    system_prompt = provider._prepare_system_prompt(request)
    user_prompt = provider._prepare_user_prompt(request)

    assert "up to 12 distinct, highly relevant terms" in system_prompt
    assert "typically 8-12 total across all categories" in system_prompt
    assert "species, breed, plant type, landmark, vehicle type" in system_prompt
    assert "specific term and one useful broader class" in system_prompt
    assert "important actions, interactions, behavior, or events" in system_prompt
    assert "clearly supported season, weather, time of day" in system_prompt
    assert "supplied context as factual context" in system_prompt
    assert "Never output placeholders such as None, N/A, Unknown" in system_prompt
    assert "for a screen-reader user" in system_prompt
    assert "Return up to 12 highly descriptive tags" in user_prompt
    assert "typically 8-12" in user_prompt
    assert "Do not pad the list" in user_prompt
