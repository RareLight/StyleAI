import json

import numpy as np
import pytest

from services.policy_evaluation import make_synthetic_policy_dataset
from services.policy_models import (
    RandomFeatureRidge,
    ReducedRankRidge,
    WeightedMultiTaskElasticNet,
    WeightedPLS,
    benchmark_candidate_estimators,
)


def _make_low_rank_regression(seed: int = 11):
    rng = np.random.default_rng(seed)
    source = rng.normal(size=(180, 16))
    source_latent = rng.normal(size=(16, 3))
    target_latent = rng.normal(size=(3, 7))
    target = source @ source_latent @ target_latent
    target += rng.normal(scale=0.01, size=target.shape)
    return source, target


def test_reduced_rank_ridge_recovers_low_rank_mapping():
    source, target = _make_low_rank_regression()
    model = ReducedRankRidge(alpha=0.01, rank=3).fit(source[:140], target[:140])
    predicted = model.predict(source[140:])

    assert model.effective_rank_ == 3
    assert np.sqrt(np.mean(np.square(predicted - target[140:]))) < 0.03


def test_reduced_rank_ridge_supports_more_features_than_examples():
    rng = np.random.default_rng(29)
    source = rng.normal(size=(24, 80))
    target = source[:, :4] @ rng.normal(size=(4, 5))
    model = ReducedRankRidge(alpha=0.1, rank=4).fit(source, target)

    predicted = model.predict(source[:3])
    assert predicted.shape == (3, 5)
    assert np.all(np.isfinite(predicted))


def test_sample_weights_materially_change_reduced_rank_fit():
    source = np.asarray([[0.0], [1.0], [2.0], [2.0]])
    target = np.asarray([[0.0], [1.0], [2.0], [20.0]])
    equal = ReducedRankRidge(alpha=0.01, rank=1).fit(source, target)
    downweighted = ReducedRankRidge(alpha=0.01, rank=1).fit(
        source,
        target,
        sample_weight=np.asarray([1.0, 1.0, 1.0, 0.001]),
    )

    equal_error = abs(float(equal.predict(np.asarray([[2.0]]))[0, 0]) - 2.0)
    weighted_error = abs(float(downweighted.predict(np.asarray([[2.0]]))[0, 0]) - 2.0)
    assert weighted_error < equal_error


def test_pls_bounds_components_to_available_dimensions():
    source, target = _make_low_rank_regression()
    model = WeightedPLS(n_components=100).fit(source[:12, :5], target[:12, :2])

    assert model.effective_components_ == 2
    assert model.predict(source[12:15, :5]).shape == (3, 2)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: ReducedRankRidge(alpha=0.01, rank=1),
        lambda: WeightedPLS(n_components=1),
        lambda: WeightedMultiTaskElasticNet(alpha=0.001, l1_ratio=0.1),
        lambda: RandomFeatureRidge(alpha=0.01, n_components=64),
    ],
)
def test_multioutput_estimators_are_invariant_to_target_units(factory):
    rng = np.random.default_rng(43)
    source = rng.normal(size=(240, 8))
    target = np.column_stack(
        (
            source[:, 0] + rng.normal(scale=0.02, size=len(source)),
            source[:, 1] + rng.normal(scale=0.02, size=len(source)),
        )
    )
    scale = np.asarray([10_000.0, 1.0])

    baseline = factory().fit(source, target).predict(source)
    rescaled = factory().fit(source, target * scale).predict(source) / scale

    assert np.allclose(rescaled, baseline, rtol=2e-4, atol=2e-4)


def test_target_standardizer_handles_constant_target():
    rng = np.random.default_rng(47)
    source = rng.normal(size=(40, 4))
    target = np.column_stack((source[:, 0], np.full(len(source), 17.0)))

    predicted = (
        ReducedRankRidge(alpha=0.1, rank=2).fit(source, target).predict(source[:5])
    )

    assert np.all(np.isfinite(predicted))
    assert np.allclose(predicted[:, 1], 17.0)


def test_candidate_benchmark_is_complete_finite_and_serializable():
    dataset = make_synthetic_policy_dataset(
        seed=37,
        n_examples=96,
        n_source_features=12,
        n_targets=5,
        n_policies=1,
    )
    report = benchmark_candidate_estimators(dataset, n_splits=3)

    assert set(report) == {
        "weighted_target_median",
        "reduced_rank_ridge",
        "weighted_pls",
        "multitask_elastic_net",
        "random_feature_ridge",
    }
    for metrics in report.values():
        assert np.isfinite(metrics.normalized_rmse)
        assert metrics.normalized_rmse >= 0
        assert len(metrics.per_target_normalized_rmse) == 5
        assert metrics.fit_seconds >= 0
        assert metrics.predict_seconds >= 0
        assert metrics.parameter_count > 0
        assert metrics.fold_count == 3
    json.dumps({name: value.as_dict() for name, value in report.items()})


def test_candidate_benchmark_rejects_mixed_policy_fixture():
    dataset = make_synthetic_policy_dataset(seed=3, n_examples=60, n_policies=2)
    with pytest.raises(ValueError, match="one known policy"):
        benchmark_candidate_estimators(dataset, n_splits=3)


@pytest.mark.parametrize(
    ("weights", "message"),
    [
        (np.ones(5), "one value per example"),
        (np.zeros(10), "finite and positive"),
    ],
)
def test_estimator_rejects_invalid_weights(weights, message):
    with pytest.raises(ValueError, match=message):
        ReducedRankRidge().fit(
            np.ones((10, 2)),
            np.ones((10, 2)),
            sample_weight=weights,
        )


def test_pls_weighted_replication_scale_permutation_and_constant():
    rng = np.random.default_rng(17)
    x, y = rng.normal(size=(40, 8)), rng.normal(size=(40, 4))
    y[:, 1] = 17
    w = rng.integers(1, 8, size=len(x))
    model = WeightedPLS(n_components=3).fit(x, y, sample_weight=w)
    for other in [
        WeightedPLS(n_components=3).fit(x.repeat(w, axis=0), y.repeat(w, axis=0)),
        WeightedPLS(n_components=3).fit(x[::-1], y[::-1], sample_weight=w[::-1] / 11),
    ]:
        np.testing.assert_allclose(
            model.predict(x), other.predict(x), rtol=1e-7, atol=1e-9
        )
    np.testing.assert_allclose(model.predict(x)[:, 1], 17)


@pytest.mark.parametrize("width,alpha", [(5, 1.0), (40, 1.0), (5, 0.0)])
def test_ridge_solver_parity(width, alpha):
    rng = np.random.default_rng(212)
    x, y = rng.normal(size=(20, width)), rng.normal(size=(20, 4))
    x[:, 1] = x[:, 0]
    model = ReducedRankRidge(alpha=alpha).fit(x, y)
    a, b = (
        model.standardizer_.transform_source(x),
        model.standardizer_.transform_target(y),
    )
    expected = a @ np.linalg.pinv(a.T @ a + alpha * np.eye(width)) @ a.T @ b
    np.testing.assert_allclose(
        model.predict(x), model.standardizer_.inverse_target(expected), atol=1e-9
    )
    assert model.solver_ == ("cholesky" if alpha else "pseudoinverse")


def test_uniform_weight_pls_matches_centered_unweighted_reference_after_reload():
    import pickle
    from sklearn.cross_decomposition import PLSRegression

    rng = np.random.default_rng(99)
    x, y = rng.normal(size=(48, 7)), rng.normal(size=(48, 4))
    probe = rng.normal(size=(8, 7))
    model = WeightedPLS(n_components=3).fit(x, y)
    scaler = model.standardizer_
    reference = PLSRegression(n_components=3, scale=False, tol=1e-15, max_iter=5000)
    reference.fit(scaler.transform_source(x), scaler.transform_target(y))
    expected = scaler.inverse_target(reference.predict(scaler.transform_source(probe)))
    np.testing.assert_allclose(
        pickle.loads(pickle.dumps(model)).predict(probe), expected, rtol=1e-6, atol=1e-7
    )
