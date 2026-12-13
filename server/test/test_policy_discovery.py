import numpy as np
import pytest
from sklearn.metrics import adjusted_rand_score

from services.policy_discovery import PolicyMixture
from services.policy_models import ReducedRankRidge


def _discoverable_fixture(seed: int = 53):
    rng = np.random.default_rng(seed)
    source = rng.normal(size=(240, 10))
    true_labels = rng.integers(0, 2, size=len(source), dtype=np.int64)
    source[:, :4] += np.where(true_labels[:, np.newaxis] == 0, -3.0, 3.0)
    shared = rng.normal(scale=0.2, size=(10, 4))
    policy_delta = rng.normal(scale=0.8, size=(2, 10, 4))
    intercepts = np.asarray([[-1.0, 0.6, -0.4, 0.8], [1.0, -0.6, 0.4, -0.8]])
    target = np.empty((len(source), 4))
    for index, policy_index in enumerate(true_labels):
        target[index] = (
            source[index] @ (shared + policy_delta[policy_index])
            + intercepts[policy_index]
        )
    target += rng.normal(scale=0.02, size=target.shape)
    return source, target, true_labels


def _mixture():
    return PolicyMixture(
        n_policies=2,
        expert_factory=lambda: ReducedRankRidge(alpha=0.1, rank=4),
        minimum_effective_samples=8,
        ambiguity_margin=0.1,
        minimum_confidence=0.55,
        seed=7,
    )


def test_policy_mixture_recovers_conditional_edit_mappings():
    source, target, true_labels = _discoverable_fixture()
    model = _mixture().fit(source, target)
    discovered = np.argmax(model.training_responsibilities_, axis=1)

    assert adjusted_rand_score(true_labels, discovered) > 0.9
    predicted = model.predict(source)
    normalized_rmse = np.sqrt(
        np.mean(np.square((predicted - target) / np.ptp(target, axis=0)))
    )
    assert normalized_rmse < 0.08


def test_source_gate_marks_boundary_example_ambiguous():
    source, target, _ = _discoverable_fixture()
    model = _mixture().fit(source, target)
    boundary = np.zeros((1, source.shape[1]))

    assignment = model.assignments(boundary)[0]
    assert assignment.ambiguous
    assert assignment.policy_index is None
    assert sum(assignment.responsibilities) == pytest.approx(1.0)


def test_source_gate_returns_confident_supported_assignments():
    source, target, _ = _discoverable_fixture()
    model = _mixture().fit(source, target)
    assignments = model.assignments(source)

    confident_count = sum(not item.ambiguous for item in assignments)
    # High precision is preferred to forced coverage; the gate may abstain on
    # a substantial minority even within this clean fixture.
    assert confident_count > len(source) * 0.6
    assert all(0.0 <= item.entropy <= 1.0 for item in assignments)


def test_single_policy_gate_rejects_unsupported_embedding_direction():
    rng = np.random.default_rng(12)
    source = rng.normal(scale=0.02, size=(60, 6))
    source[:, 0] += 1.0
    source /= np.linalg.norm(source, axis=1, keepdims=True)
    target = source[:, :2] + 0.1
    model = PolicyMixture(
        n_policies=1,
        expert_factory=lambda: ReducedRankRidge(alpha=0.1, rank=2),
        minimum_effective_samples=8,
    ).fit(source, target)

    assert not model.assignments(source[:1])[0].ambiguous
    outlier = np.asarray([[-1.0, 0.0, 0.0, 0.0, 0.0, 0.0]])
    assert model.assignments(outlier)[0].ambiguous


def test_source_gate_preserves_cosine_geometry():
    rng = np.random.default_rng(91)
    source = rng.normal(size=(80, 12))
    source /= np.linalg.norm(source, axis=1, keepdims=True)
    target = source[:, :2]
    model = PolicyMixture(
        n_policies=1,
        expert_factory=lambda: ReducedRankRidge(alpha=0.1, rank=2),
        minimum_effective_samples=8,
    ).fit(source, target)

    original = model.source_gate_distances(source[:1])
    scaled = model.source_gate_distances(source[:1] * 50.0)

    np.testing.assert_allclose(original, scaled, atol=1e-10)


def test_single_policy_fits_its_expert_once():
    source, target, _ = _discoverable_fixture()
    created = []

    def factory():
        model = ReducedRankRidge(alpha=0.1, rank=4)
        created.append(model)
        return model

    model = PolicyMixture(
        n_policies=1,
        expert_factory=factory,
        max_iterations=30,
        minimum_effective_samples=8,
    ).fit(source, target)

    assert len(created) == 1
    assert model.iterations_ == 1
    np.testing.assert_allclose(model.predict(source), created[0].predict(source))


def test_policy_mixture_is_deterministic():
    source, target, _ = _discoverable_fixture()
    first = _mixture().fit(source, target)
    second = _mixture().fit(source, target)

    np.testing.assert_allclose(
        first.training_responsibilities_,
        second.training_responsibilities_,
    )
    np.testing.assert_allclose(
        first.source_responsibilities(source[:10]),
        second.source_responsibilities(source[:10]),
    )


def test_policy_mixture_rejects_unsupported_component_count():
    source, target, _ = _discoverable_fixture()
    with pytest.raises(ValueError, match="too few examples"):
        PolicyMixture(
            n_policies=20,
            minimum_effective_samples=20,
        ).fit(source, target)


def test_tonal_gate_uses_training_metrics_only_when_available():
    from services.policy_discovery import PolicyMixture

    x = np.tile([1.0, 0.0, 0.0, 1.0], (12, 1))
    x[:, 2] = np.r_[np.arange(6), np.arange(6) + 100]
    gate = PolicyMixture(n_policies=2)
    gate.gate_feature_indices_ = [0, 1]
    gate.policy_medoids_ = [x[:1, :2], x[:1, :2]]
    gate.policy_distance_scale_ = [1.0, 1.0]
    gate.training_responsibilities_ = np.eye(2)[np.arange(12) // 6]
    names = (
        "image_embedding_0",
        "image_embedding_1",
        "exp_contrast",
        "available:exp_contrast",
    )
    baseline = gate.source_gate_distances(x)
    gate.fit_tone_gate(x, names, 0)
    np.testing.assert_allclose(gate.source_gate_distances(x), baseline)
    gate.fit_tone_gate(x, names, 0.5)
    assert gate.source_gate_distances(x)[0, 0] < gate.source_gate_distances(x)[0, 1]
    missing = x.copy()
    missing[:, 3] = 0
    np.testing.assert_allclose(gate.source_gate_distances(missing), baseline)
