"""Loopback OpenAI-compatible vision servers used for photo metadata."""

from __future__ import annotations

import hashlib
import re
import json
import time
from typing import Any

import requests

from config import logger
from .base import LLMProviderBase, MetadataGenerationRequest, MetadataGenerationResponse


class ChatCompletionProvider(LLMProviderBase):
    def _runtime_options(self, request):
        # A user-managed API owns all sampling, context and output defaults.
        return {}

    def _complete(self, payload):
        raise NotImplementedError

    def _response_format(self, request):
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "photo_metadata",
                "schema": self._prepare_response_structure(request),
            },
        }

    def _resolve_model(self, model: str) -> str:
        if model not in self.list_available_models():
            raise ValueError(f"Select an available model for {self.provider_name}")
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
                **self._runtime_options(request),
                "response_format": self._response_format(request),
            }
            result = self._complete(payload)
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
                inference={"vision_input_present": True},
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


class LocalChatProvider(ChatCompletionProvider):
    """One explicitly configured loopback endpoint. Never enumerate or load models."""

    _MAX_RESPONSE_BYTES = 4 * 1024 * 1024

    def __init__(self, base_url: str, model_id: str, api_key: str = ""):
        super().__init__()
        self.provider_name = "Local OpenAI-compatible API"
        self.base_url = self._normalize_url(base_url)
        if not isinstance(model_id, str) or not re.fullmatch(
            r"[^\s\x00-\x1f\x7f]{1,512}", model_id.strip()
        ):
            raise ValueError("Enter the exact model ID used by your server")
        self.model_id = model_id.strip()
        if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{0,4096}", api_key):
            raise ValueError("Enter the API key without spaces or the Bearer prefix")
        self._api_key = api_key
        # A queued request must never follow a new endpoint, even for the same ID.
        digest = hashlib.sha256(self.base_url.encode()).hexdigest()[:24]
        self.key = f"{digest}:{self.model_id}"
        self.timeout = (5.0, 720.0)
        self.session = requests.Session()
        self.session.trust_env = False

    @staticmethod
    def _normalize_url(value):
        # Reconstruct the authority from literals. No DNS, credentials, query
        # parameters, escaped characters, traversal or arbitrary destinations.
        match = re.fullmatch(
            r"http://(127[.]0[.]0[.]1|localhost|\[::1\]):([0-9]{1,5})((?:/[a-zA-Z0-9._~-]+)*)/?",
            value.strip() if isinstance(value, str) else "",
            re.IGNORECASE | re.ASCII,
        )
        if not match:
            raise ValueError(
                "Use a local HTTP base URL such as http://127.0.0.1:8080/v1"
            )
        host, port, path = match.groups()
        port = int(port)
        if (
            not 1 <= port <= 65535
            or port == 19819
            or any(part in (".", "..") for part in path.split("/"))
        ):
            raise ValueError("Invalid local inference port or API path")
        host = "[::1]" if host == "[::1]" else "127.0.0.1"
        path = path.removesuffix("/chat/completions") if path else "/v1"
        return f"http://{host}:{port}{path}"

    def list_available_model_details(self):
        return [
            {"key": self.key, "label": self.model_id, "display_name": self.model_id}
        ]

    def list_available_models(self):
        return [self.key]

    def is_available(self):
        # Configured only. A real probe requires the user's explicit Test action.
        return True

    def _resolve_model(self, model):
        super()._resolve_model(model)
        return self.model_id

    def _complete(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        response = self.session.request(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
            timeout=self.timeout,
            allow_redirects=False,
            stream=True,
            headers=headers,
        )
        if 300 <= response.status_code < 400:
            response.close()
            raise RuntimeError(
                f"{self.provider_name} attempted an unsupported redirect"
            )
        if response.status_code in (401, 403):
            response.close()
            raise RuntimeError(
                f"{self.provider_name} HTTP {response.status_code}. Check your API key and model access."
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
            # Servers can echo prompts and image data in error bodies.
            raise RuntimeError(f"{self.provider_name} HTTP {response.status_code}")

        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"{self.provider_name} returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError(
                f"{self.provider_name} returned an invalid response envelope"
            )
        return parsed
