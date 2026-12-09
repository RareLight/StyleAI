"""AX Engine provider for local, loopback-only vision metadata generation."""

from __future__ import annotations

from typing import Any, override

from config import AX_ENGINE_BASE_URL, logger
from services.axengine_runtime import get_axengine_runtime
from .base import (
    MetadataGenerationRequest,
    MetadataGenerationResponse,
)
from .local_chat import LocalChatProvider


class AXEngineProvider(LocalChatProvider):
    """OpenAI-shaped adapter for a local AX Engine server."""

    @override
    def __init__(self):
        super().__init__("AX Engine", AX_ENGINE_BASE_URL.rstrip("/"))
        self.runtime = get_axengine_runtime()

    def configure_model_root(self, model_root: str | None) -> None:
        self.runtime.configure_model_root(model_root)

    @override
    def is_available(self) -> bool:
        return self.runtime.is_configured()

    @staticmethod
    def _is_vision_card(card: dict[str, Any]) -> bool:
        capabilities = card.get("capabilities")
        inputs = capabilities.get("input") if isinstance(capabilities, dict) else None
        ax_metadata = card.get("ax_engine")
        return bool(
            isinstance(inputs, dict)
            and inputs.get("image") is True
            and isinstance(ax_metadata, dict)
            and ax_metadata.get("native_multimodal_input_supported") is True
        )

    @staticmethod
    def _model_label(card: dict[str, Any]) -> str:
        model_id = str(card.get("id") or "")
        ax_metadata = card.get("ax_engine")
        ax_metadata = ax_metadata if isinstance(ax_metadata, dict) else {}
        family = str(ax_metadata.get("model_family") or "").strip()
        tensor_format = "MLX"
        support_tier = str(ax_metadata.get("support_tier") or "AX Engine").strip()
        qualifiers = [value for value in (family, tensor_format, support_tier) if value]
        return f"{model_id} — {' · '.join(qualifiers)}" if qualifiers else model_id

    @override
    def list_available_model_details(self) -> list[dict[str, Any]]:
        details: list[dict[str, Any]] = []
        ownership = self.runtime.ownership()
        resident_cards_by_id: dict[str, dict[str, Any]] = {}
        resident_mapping = self.runtime.resident_mapping()
        mapped_resident_ids = set(resident_mapping.values())
        if ownership != "stopped":
            payload = self._request_json("GET", "/v1/models", timeout=(2.0, 5.0))
            cards = payload.get("data")
            for card in cards if isinstance(cards, list) else []:
                if not isinstance(card, dict) or not self._is_vision_card(card):
                    continue
                model_id = str(card.get("id") or "").strip()
                if not model_id:
                    continue
                resident_cards_by_id[model_id] = card
                if ownership == "owned" and model_id in mapped_resident_ids:
                    continue
                ax_metadata = card.get("ax_engine")
                ax_metadata = ax_metadata if isinstance(ax_metadata, dict) else {}
                details.append(
                    {
                        "key": model_id,
                        "label": self._model_label(card),
                        "display_name": model_id,
                        "provider": "axengine",
                        "format": "mlx",
                        "tensor_format": ax_metadata.get("tensor_format"),
                        "model_family": ax_metadata.get("model_family"),
                        "support_tier": ax_metadata.get("support_tier"),
                        "backend": ax_metadata.get("backend"),
                        "context_length": card.get("context_length"),
                        "max_output_tokens": card.get("max_output_tokens"),
                        "vision": True,
                        "native_multimodal": True,
                        "resident": True,
                        "loadable": True,
                        "speculation_kind": "runtime_managed",
                        "ax_engine": dict(ax_metadata),
                    }
                )
            if ownership == "external" and len(details) > 1:
                logger.warning(
                    "External AX Engine has multiple vision models resident; "
                    "StyleAI requires exactly one"
                )
                return []
        # An external server is user-managed; do not offer filesystem models that
        # would require StyleAI to mutate its residency.
        if ownership != "external":
            resident_keys = {detail["key"] for detail in details}
            for candidate in self.runtime.candidates():
                descriptor = candidate.descriptor()
                resident_id = resident_mapping.get(candidate.key)
                resident_card = resident_cards_by_id.get(resident_id or "")
                if resident_card is not None:
                    descriptor["resident"] = True
                    descriptor["native_multimodal"] = self._is_vision_card(
                        resident_card
                    )
                    descriptor["resident_model_id"] = resident_id
                    descriptor["context_length"] = resident_card.get("context_length")
                    descriptor["max_output_tokens"] = resident_card.get(
                        "max_output_tokens"
                    )
                if descriptor["key"] not in resident_keys:
                    details.append(descriptor)
        return details

    @override
    def list_available_models(self) -> list[str]:
        return [detail["key"] for detail in self.list_available_model_details()]

    @override
    def generate_metadata(
        self, request: MetadataGenerationRequest
    ) -> MetadataGenerationResponse:
        with self.runtime.inference_guard():
            return super().generate_metadata(request)

    def _resolve_model(self, model: str) -> str:
        resolved_model = self.runtime.ensure_model(model)
        model_payload = self._request_json("GET", "/v1/models", timeout=(2.0, 5.0))
        model_cards = model_payload.get("data")
        model_cards = model_cards if isinstance(model_cards, list) else []
        selected_card = next(
            (
                card
                for card in model_cards
                if isinstance(card, dict)
                and str(card.get("id") or "") == resolved_model
            ),
            None,
        )
        if not isinstance(selected_card, dict) or not self._is_vision_card(
            selected_card
        ):
            raise RuntimeError(
                "Selected AX Engine model does not advertise native image input"
            )
        return resolved_model

    @override
    def preflight_speculation(
        self, model: str, speculation_mode: str, draft_model: str | None = None
    ) -> dict[str, Any]:
        if draft_model:
            return {
                "capability": "unsupported",
                "reason": "runtime_managed_speculation",
                "message": "AX Engine manages MTP and speculative decoding at model load time.",
            }
        return {
            "capability": "supported",
            "reason": "runtime_managed",
            "message": "AX Engine controls speculative decoding for the loaded model.",
        }
