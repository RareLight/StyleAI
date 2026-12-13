"""Source-conditioned, absolute-target Lightroom editing-policy engine."""

from __future__ import annotations

from typing import Any

from config import logger
from . import policy_runtime
from . import training as training_service


CONFIDENCE_LOW = 0.30

_TONE_CURVE_KEYS = {
    "tone_curve_highlights": "highlights",
    "tone_curve_lights": "lights",
    "tone_curve_darks": "darks",
    "tone_curve_shadows": "shadows",
}


class StyleEngineResult:
    def __init__(
        self,
        recipe: dict[str, Any],
        confidence: float,
        matched_count: int,
        engine: str = "policy_v2",
        warning: str | None = None,
        error: str | None = None,
        matched_filenames: list[str] | None = None,
        generation_id: str | None = None,
        policy_id: str | None = None,
        hard_partition_key: str = "default",
        entropy: float | None = None,
        rendering_intent: dict[str, Any] | None = None,
        absolute_target: dict[str, Any] | None = None,
        abstention_reason: str | None = None,
    ) -> None:
        self.recipe = recipe
        self.confidence = confidence
        self.matched_count = matched_count
        self.engine = engine
        self.warning = warning
        self.error = error
        self.matched_filenames = matched_filenames or []
        self.generation_id = generation_id
        self.policy_id = policy_id
        self.hard_partition_key = hard_partition_key
        self.entropy = entropy
        self.rendering_intent = rendering_intent
        self.absolute_target = dict(absolute_target or {})
        self.abstention_reason = abstention_reason


def _canonical_to_edit_recipe(
    canonical: dict[str, Any],
    summary: str = "",
) -> dict[str, Any]:
    """Convert an absolute canonical target to the plugin recipe contract."""
    global_settings = {
        key: value
        for key, value in canonical.items()
        if key not in ("tone_curve",) and key not in _TONE_CURVE_KEYS
    }
    tone_curve = dict(canonical.get("tone_curve") or {})
    for canonical_key, recipe_key in _TONE_CURVE_KEYS.items():
        if canonical_key in canonical:
            tone_curve[recipe_key] = canonical[canonical_key]
    if tone_curve:
        global_settings["tone_curve"] = tone_curve
    return {
        "summary": summary or "StyleAI conditional editing policy",
        "global": global_settings,
        "warnings": [],
    }


def _no_result(message: str, *, reason: str) -> StyleEngineResult:
    return StyleEngineResult(
        recipe={},
        confidence=0.0,
        matched_count=0,
        engine="none",
        warning=message,
        abstention_reason=reason,
    )


def _policy_prediction_query(
    photo_id: str,
    image_bytes: bytes,
    *,
    focal_length: float | None = None,
    capture_time_unix: float | None = None,
    clip_embedding: list[float] | None = None,
    camera_make: str | None = None,
    camera_model: str | None = None,
    camera_profile: str | None = None,
    lens: str | None = None,
    iso: float | None = None,
    aperture: float | None = None,
    shutter_speed: str | float | None = None,
    is_hdr: bool | None = None,
    user_keywords: list[str] | None = None,
    min_confidence: float = CONFIDENCE_LOW,
    current_settings: dict[str, Any] | None = None,
    style_strength: float | None = None,
    profile_mode: str = "suggest",
    hdr_mode: str = "suggest",
    source_provenance: str = "unknown",
    source_metrics: dict[str, float] | None = None,
    policy_override: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    del photo_id, min_confidence
    query_exposure = (
        dict(source_metrics)
        if source_metrics is not None
        else training_service.compute_exposure_metrics(image_bytes)
    )
    query_metadata: dict[str, Any] = {
        **query_exposure,
        "camera_make": camera_make,
        "camera_model": camera_model,
        "camera_profile": camera_profile,
        "lens": lens,
        "iso": iso,
        "aperture": aperture,
        "shutter_speed": shutter_speed,
        "is_hdr": bool(is_hdr),
        "focal_length": focal_length,
        "capture_time": capture_time_unix,
        "user_keywords": user_keywords or [],
        "source_provenance": source_provenance,
        "develop_settings": current_settings or {},
    }
    return query_metadata, {
        "embedding": clip_embedding,
        "metadata": query_metadata,
        "current_settings": current_settings,
        "strength": style_strength if style_strength is not None else 1.0,
        "profile_mode": profile_mode,
        "hdr_mode": hdr_mode,
        "source_provenance": source_provenance,
        "policy_override": policy_override,
    }


def _style_engine_result(
    prediction: policy_runtime.PolicyPrediction | None,
    query_metadata: dict[str, Any],
    *,
    generation_id: str | None,
) -> StyleEngineResult:
    if prediction is None:
        if not policy_runtime.has_compatible_policy_partition(
            query_metadata,
            generation_id=generation_id,
        ):
            rendering_label = "HDR" if bool(query_metadata.get("is_hdr")) else "SDR"
            profile_label = str(
                query_metadata.get("camera_profile") or "the current profile"
            ).strip()
            return _no_result(
                f"No learned editing policy is available for {rendering_label} photos "
                f"using {profile_label}. Save at least "
                f"{policy_runtime.MIN_PARTITION_EXAMPLES} compatible examples with "
                "Learn From My Edits, then use Styles & Training → Rebuild.",
                reason="unsupported_rendering_partition",
            )
        return _no_result(
            "No high-confidence editing policy matched this photo and "
            "camera-profile/HDR partition.",
            reason="ambiguous_policy_match",
        )
    summary = (
        f"Editing Policy: {prediction.policy_name} "
        f"(confidence {prediction.confidence:.0%})"
    )
    recipe = _canonical_to_edit_recipe(prediction.applied, summary)
    rendering_intent = getattr(prediction, "rendering_intent", None)
    if rendering_intent is not None:
        recipe["rendering_intent"] = rendering_intent
    return StyleEngineResult(
        recipe=recipe,
        confidence=round(prediction.confidence, 3),
        matched_count=prediction.example_count,
        engine="policy_v2",
        matched_filenames=[prediction.policy_name],
        generation_id=getattr(prediction, "generation_id", None),
        policy_id=prediction.policy_id,
        hard_partition_key=getattr(prediction, "hard_partition_key", "default"),
        entropy=getattr(prediction, "entropy", None),
        rendering_intent=rendering_intent,
        absolute_target=getattr(prediction, "target", prediction.applied),
    )


def _inference_error(photo_id: str, exc: Exception) -> StyleEngineResult:
    logger.error(
        "Editing-policy inference failed for photo_id=%s: %s",
        photo_id,
        exc,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return StyleEngineResult(
        recipe={},
        confidence=0.0,
        matched_count=0,
        engine="error",
        error=str(exc),
    )


def _model_unavailable() -> StyleEngineResult:
    return _no_result(
        "No trained editing-policy generation is active. "
        "Run Learn From My Edits or Styles & Training → Rebuild after saving at least "
        f"{policy_runtime.MIN_PARTITION_EXAMPLES} compatible examples.",
        reason="model_unavailable",
    )


def _embedding_unavailable() -> StyleEngineResult:
    return _no_result(
        "The active editing policy requires a valid source-image embedding.",
        reason="source_embedding_unavailable",
    )


def generate_style_edit(
    photo_id: str,
    image_bytes: bytes,
    *,
    focal_length: float | None = None,
    capture_time_unix: float | None = None,
    clip_embedding: list[float] | None = None,
    camera_make: str | None = None,
    camera_model: str | None = None,
    camera_profile: str | None = None,
    lens: str | None = None,
    iso: float | None = None,
    aperture: float | None = None,
    shutter_speed: str | float | None = None,
    is_hdr: bool | None = None,
    user_keywords: list[str] | None = None,
    min_confidence: float = CONFIDENCE_LOW,
    current_settings: dict[str, Any] | None = None,
    style_strength: float | None = None,
    profile_mode: str = "suggest",
    hdr_mode: str = "suggest",
    source_provenance: str = "unknown",
    source_metrics: dict[str, float] | None = None,
    policy_override: str | None = None,
    generation_id: str | None = None,
) -> StyleEngineResult:
    """Predict one absolute edit, abstaining on unsupported or ambiguous input."""
    if not policy_runtime.has_active_generation():
        return _model_unavailable()
    if clip_embedding is None:
        return _embedding_unavailable()
    try:
        query_metadata, query = _policy_prediction_query(
            photo_id=photo_id,
            image_bytes=image_bytes,
            focal_length=focal_length,
            capture_time_unix=capture_time_unix,
            clip_embedding=clip_embedding,
            camera_make=camera_make,
            camera_model=camera_model,
            camera_profile=camera_profile,
            lens=lens,
            iso=iso,
            aperture=aperture,
            shutter_speed=shutter_speed,
            is_hdr=is_hdr,
            user_keywords=user_keywords,
            min_confidence=min_confidence,
            current_settings=current_settings,
            style_strength=style_strength,
            profile_mode=profile_mode,
            hdr_mode=hdr_mode,
            source_provenance=source_provenance,
            source_metrics=source_metrics,
            policy_override=policy_override,
        )
        prediction = policy_runtime.predict_absolute_edit(
            **query, generation_id=generation_id
        )
    except Exception as exc:
        return _inference_error(photo_id, exc)
    return _style_engine_result(prediction, query_metadata, generation_id=generation_id)


def generate_style_edit_batch(
    inputs: list[dict[str, Any]], *, generation_id: str
) -> list[StyleEngineResult]:
    if not inputs:
        return []
    if not policy_runtime.has_active_generation():
        return [_model_unavailable() for _ in inputs]
    results: list[StyleEngineResult | None] = [None] * len(inputs)
    valid_indices: list[int] = []
    queries: list[dict[str, Any]] = []
    metadata: list[dict[str, Any]] = []
    for index, item in enumerate(inputs):
        if item.get("clip_embedding") is None:
            results[index] = _embedding_unavailable()
            continue
        try:
            query_metadata, query = _policy_prediction_query(**dict(item))
            valid_indices.append(index)
            metadata.append(query_metadata)
            queries.append(query)
        except Exception as exc:
            results[index] = _inference_error(str(item.get("photo_id") or ""), exc)
    if queries:
        predictions = policy_runtime.predict_absolute_edits(
            queries, generation_id=generation_id
        )
        if len(predictions) != len(queries):
            raise ValueError("policy prediction batch returned a mismatched row count")
        for index, query_metadata, prediction in zip(
            valid_indices, metadata, predictions, strict=True
        ):
            if isinstance(prediction, Exception):
                results[index] = _inference_error(
                    str(inputs[index].get("photo_id") or ""), prediction
                )
                continue
            try:
                results[index] = _style_engine_result(
                    prediction, query_metadata, generation_id=generation_id
                )
            except Exception as exc:
                results[index] = _inference_error(
                    str(inputs[index].get("photo_id") or ""), exc
                )
    return [result for result in results if result is not None]
