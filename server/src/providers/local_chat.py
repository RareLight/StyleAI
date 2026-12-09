"""Loopback OpenAI-compatible vision servers used for photo metadata."""

from __future__ import annotations

import json
import time
from typing import Any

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


# Separate loopback ports allow the two standalone servers to run together.
LOCAL_CHAT_SERVERS = {
    "magnitude": ("Magnitude", "http://127.0.0.1:10100/inference"),
    "llamacpp": ("llama.cpp", "http://127.0.0.1:8080"),
    "mlxvlm": ("MLX-VLM", "http://127.0.0.1:8081"),
}


class ExternalVisionProvider(LocalChatProvider):
    """A user-managed runtime. StyleAI never starts it or loads arbitrary model IDs."""

    def __init__(self, provider: str):
        super().__init__(*LOCAL_CHAT_SERVERS[provider])
        self.provider = provider

    def is_available(self) -> bool:
        try:
            return isinstance(self._catalog().get("data"), list)
        except (requests.RequestException, ValueError, RuntimeError):
            return False

    def _catalog(self):
        return self._request_json("GET", "/v1/models", timeout=(2.0, 5.0))

    def list_available_models(self) -> list[str]:
        cards = self._catalog().get("data") or []
        models = []
        for card in cards:
            if (
                not isinstance(card, dict)
                or not isinstance(card.get("id"), str)
                or not card["id"]
            ):
                continue
            architecture = card.get("architecture", {})
            if not isinstance(architecture, dict):
                continue
            inputs = architecture.get("input_modalities")
            outputs = architecture.get("output_modalities")
            if self.provider == "mlxvlm" and card.get("loaded") is not True:
                continue
            if inputs is not None:
                vision = isinstance(inputs, list) and "image" in inputs
            elif self.provider == "mlxvlm":
                # Its catalog exposes residency but no input modalities. The user
                # preloads a vision model. Every completion must include an image.
                vision = True
            elif self.provider == "llamacpp" and len(cards) == 1:
                # Older single-model llama-server builds expose vision in /props.
                props = self._request_json("GET", "/props", timeout=(2.0, 5.0))
                vision = (props.get("modalities") or {}).get("vision") is True
            else:
                vision = False
            if vision and (outputs is None or "text" in outputs):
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
