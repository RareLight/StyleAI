"""Loopback OpenAI-compatible vision servers used for photo metadata."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
import json
import time
from typing import Any, Literal

import requests

from config import DEFAULT_MAX_TOKENS, logger
from .base import LLMProviderBase, MetadataGenerationRequest, MetadataGenerationResponse


class LocalChatProvider(LLMProviderBase):
    _MAX_RESPONSE_BYTES = 4 * 1024 * 1024

    def __init__(self, name: str, base_url: str):
        super().__init__()
        self.provider_name = name
        self.base_url = base_url
        self.timeout = (5.0, 720.0)
        self.session = requests.Session()
        self.session.trust_env = False

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: tuple[float, float] | float | None = None,
    ) -> dict[str, Any]:
        response = self.session.request(
            method,
            f"{self.base_url}{path}",
            json=payload,
            timeout=timeout or self.timeout,
            allow_redirects=False,
            stream=True,
            headers={"Accept": "application/json"},
        )
        if 300 <= response.status_code < 400:
            response.close()
            raise RuntimeError(
                f"{self.provider_name} attempted an unsupported redirect"
            )

        chunks: list[bytes] = []
        size = 0
        try:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                size += len(chunk)
                if size > self._MAX_RESPONSE_BYTES:
                    raise RuntimeError(
                        f"{self.provider_name} response exceeded the safety limit"
                    )
                chunks.append(chunk)
        finally:
            response.close()

        body = b"".join(chunks)
        if response.status_code >= 400:
            detail = ""
            try:
                error_payload = json.loads(body.decode("utf-8"))
                error = (
                    error_payload.get("error")
                    if isinstance(error_payload, dict)
                    else None
                )
                if isinstance(error, dict):
                    detail = str(error.get("message") or error.get("type") or "")
                elif error:
                    detail = str(error)
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            suffix = f": {detail[:500]}" if detail else ""
            raise RuntimeError(
                f"{self.provider_name} HTTP {response.status_code}{suffix}"
            )

        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"{self.provider_name} returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError(
                f"{self.provider_name} returned an invalid response envelope"
            )
        return parsed

    def _response_format(self, request):
        return {"type": "json_object"}

    def _resolve_model(self, model: str) -> str:
        if model not in self.list_available_models():
            raise ValueError(f"Select an available {self.provider_name} vision model")
        return model

    def generate_metadata(
        self, request: MetadataGenerationRequest
    ) -> MetadataGenerationResponse:
        started = time.perf_counter()
        try:
            resolved_model = self._resolve_model(request.model)
            image_b64 = self._image_to_base64(request.image_data)
            payload = {
                "model": resolved_model,
                "messages": [
                    {"role": "system", "content": self._prepare_system_prompt(request)},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": self._prepare_user_prompt(request),
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{image_b64}"
                                },
                            },
                        ],
                    },
                ],
                "temperature": request.temperature,
                "top_p": 0.9,
                "max_tokens": request.max_tokens or DEFAULT_MAX_TOKENS,
                "stream": False,
                "response_format": self._response_format(request),
            }
            result = self._request_json("POST", "/v1/chat/completions", payload=payload)
            choices = result.get("choices")
            if not isinstance(choices, list) or not choices:
                raise RuntimeError(
                    f"{self.provider_name} returned no chat completion choice"
                )
            choice = choices[0]
            message = choice.get("message") if isinstance(choice, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError(f"{self.provider_name} returned empty chat content")
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("metadata output was not a JSON object")

            schema = payload["response_format"].get("json_schema", {}).get("schema", {})
            for key in schema.get("required", []):
                expected = {"array": list, "object": dict, "string": str}[
                    schema["properties"][key]["type"]
                ]
                if not isinstance(parsed.get(key), expected):
                    raise ValueError(f"Missing or invalid metadata field: {key}")
            usage = result.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            timing = {"provider_total_ms": (time.perf_counter() - started) * 1000.0}
            ax_metadata = result.get("ax_engine")
            inference = (
                {"ax_engine": dict(ax_metadata)}
                if isinstance(ax_metadata, dict)
                else None
            )
            return MetadataGenerationResponse(
                uuid=request.uuid,
                success=True,
                keywords=self._normalize_keywords_structure(parsed.get("keywords", [])),
                caption=parsed.get("caption") if request.generate_caption else None,
                title=parsed.get("title") if request.generate_title else None,
                alt_text=parsed.get("alt_text") if request.generate_alt_text else None,
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                timing=timing,
                inference=inference,
            )
        except ValueError as exc:
            logger.error(
                "%s metadata output error: %s", self.provider_name, exc, exc_info=True
            )
            return MetadataGenerationResponse(
                uuid=request.uuid,
                success=False,
                error=f"{self.provider_name} JSON output error: {exc}",
            )
        except Exception as exc:
            logger.error(
                "%s metadata generation failed: %s",
                self.provider_name,
                exc,
                exc_info=True,
            )
            return MetadataGenerationResponse(
                uuid=request.uuid, success=False, error=str(exc)
            )


@dataclass(frozen=True)
class ChatRuntime:
    """OpenAI chat transport is shared. Model catalog capabilities vary by server."""

    label: str
    port: int
    prefix: str = ""
    loaded_only: bool = False
    local_owner: str | None = None
    missing_modalities: Literal[
        "exclude", "preloaded", "single_props", "matched_props"
    ] = "exclude"

    def admits_card(self, card: dict) -> bool:
        model_id = card.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            return False
        if self.loaded_only and card.get("loaded") is not True:
            return False
        if self.local_owner:
            return (
                card.get("owned_by") == self.local_owner
                and not model_id.strip().lower().startswith("external::")
                and not card.get("alias_for")
                and card.get("task") in (None, "chat", "image-text-to-text")
            )
        return True


LOCAL_CHAT_SERVERS = {
    "magnitude": ChatRuntime("Magnitude", 10100, "/inference"),
    "llamacpp": ChatRuntime("llama.cpp", 8080, missing_modalities="single_props"),
    "mlxvlm": ChatRuntime(
        "MLX-VLM", 8081, loaded_only=True, missing_modalities="preloaded"
    ),
    "unsloth": ChatRuntime(
        "Unsloth Desktop",
        8888,
        loaded_only=True,
        local_owner="unsloth-studio",
        missing_modalities="matched_props",
    ),
}


class ExternalVisionProvider(LocalChatProvider):
    """A user-managed runtime. StyleAI never starts it or loads arbitrary model IDs."""

    def __init__(self, provider: str):
        self.runtime = LOCAL_CHAT_SERVERS[provider]
        super().__init__(
            self.runtime.label,
            f"http://127.0.0.1:{self.runtime.port}{self.runtime.prefix}",
        )

    def is_available(self) -> bool:
        try:
            return isinstance(self._catalog().get("data"), list)
        except (requests.RequestException, ValueError, RuntimeError):
            return False

    def _catalog(self):
        return self._request_json("GET", "/v1/models", timeout=(2.0, 5.0))

    def list_available_models(self) -> list[str]:
        cards = self._catalog().get("data")
        if not isinstance(cards, list):
            return []

        @cache
        def props():
            return self._request_json("GET", "/props", timeout=(2.0, 5.0))

        models = []
        for card in cards:
            if not isinstance(card, dict) or not self.runtime.admits_card(card):
                continue
            architecture = card.get("architecture", {})
            if not isinstance(architecture, dict):
                continue
            outputs = architecture.get("output_modalities")
            if outputs is not None and not (
                isinstance(outputs, list) and "text" in outputs
            ):
                continue
            inputs = architecture.get("input_modalities")
            if inputs is not None:
                vision = isinstance(inputs, list) and "image" in inputs
            else:
                fallback = self.runtime.missing_modalities
                vision = fallback == "preloaded"
                if (
                    fallback == "single_props" and len(cards) == 1
                ) or fallback == "matched_props":
                    info = props()
                    modalities = info.get("modalities")
                    vision = (
                        isinstance(modalities, dict)
                        and modalities.get("vision") is True
                        and (
                            fallback == "single_props"
                            or info.get("model_path") == card["id"]
                        )
                    )
            if vision and card["id"] not in models:
                models.append(card["id"])
        return models

    def _response_format(self, request):
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "photo_metadata",
                "schema": self._prepare_response_structure(request),
            },
        }
