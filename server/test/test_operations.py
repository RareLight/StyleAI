import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.migrations import run_migrations
from services import operations


@pytest.fixture
def operation_db(tmp_path):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    return db_path


def test_identical_active_jobs_coalesce(operation_db):
    first, created = operations.create_job(
        operation_db,
        kind="index",
        request_fingerprint="same-request",
        item_ids=["p1", "p2"],
    )
    second, created_again = operations.create_job(
        operation_db,
        kind="index",
        request_fingerprint="same-request",
        item_ids=["p1", "p2"],
    )

    assert created is True
    assert created_again is False
    assert second["job_id"] == first["job_id"]


def test_identical_training_fingerprints_remain_distinct_when_coalescing_disabled(
    operation_db,
):
    first, first_created = operations.create_job(
        operation_db,
        kind="training",
        request_fingerprint="same-training-request",
        item_ids=["p1"],
        coalesce=False,
    )
    second, second_created = operations.create_job(
        operation_db,
        kind="training",
        request_fingerprint="same-training-request",
        item_ids=["p1"],
        coalesce=False,
    )

    assert first_created is True
    assert second_created is True
    assert second["job_id"] != first["job_id"]


def test_scoped_cancel_does_not_change_another_job(operation_db):
    first, _ = operations.create_job(
        operation_db, kind="index", request_fingerprint="first"
    )
    second, _ = operations.create_job(
        operation_db, kind="index", request_fingerprint="second"
    )

    canceled = operations.request_cancel(operation_db, first["job_id"])

    assert canceled["cancel_requested"] is True
    assert operations.is_cancel_requested(operation_db, first["job_id"]) is True
    assert operations.is_cancel_requested(operation_db, second["job_id"]) is False


def test_job_cancel_signal_tracks_durable_cancel_state(operation_db):
    job, _ = operations.create_job(operation_db, kind="edit")
    signal = operations.JobCancelSignal(operation_db, job["job_id"])

    assert signal.is_set() is False
    operations.request_cancel(operation_db, job["job_id"])
    assert signal.is_set() is True


def test_terminal_job_state_cannot_be_reopened(operation_db):
    job, _ = operations.create_job(operation_db, kind="tag")
    operations.set_job_state(operation_db, job["job_id"], "succeeded")

    with pytest.raises(ValueError, match="terminal"):
        operations.set_job_state(operation_db, job["job_id"], "running")


def test_item_update_requires_existing_job_and_nonempty_item(operation_db):
    with pytest.raises(LookupError, match="not found"):
        operations.set_item_state(operation_db, "missing", "p1", "running")

    job, _ = operations.create_job(operation_db, kind="index")
    with pytest.raises(ValueError, match="item_id is required"):
        operations.set_item_state(operation_db, job["job_id"], "", "running")
    with pytest.raises(LookupError, match="operation item not found"):
        operations.set_item_state(operation_db, job["job_id"], "p1", "running")


def test_cancel_after_completion_does_not_mutate_terminal_job(operation_db):
    job, _ = operations.create_job(operation_db, kind="edit", item_ids=["p1"])
    operations.set_item_state(operation_db, job["job_id"], "p1", "succeeded")
    operations.complete_submission(operation_db, job["job_id"])

    unchanged = operations.request_cancel(operation_db, job["job_id"])

    assert unchanged["state"] == "succeeded"
    assert unchanged["cancel_requested"] is False


def test_submission_finalizes_only_after_every_item_is_terminal(operation_db):
    job, _ = operations.create_job(operation_db, kind="index", item_ids=["p1", "p2"])
    operations.set_item_state(operation_db, job["job_id"], "p1", "succeeded")
    still_running = operations.complete_submission(operation_db, job["job_id"])
    assert still_running["state"] == "queued"

    operations.set_item_state(operation_db, job["job_id"], "p2", "succeeded")
    completed = operations.get_job(operation_db, job["job_id"])
    assert completed["state"] == "succeeded"
    assert completed["details"]["item_state_counts"] == {"succeeded": 2}


def test_item_states_publish_as_one_batch(operation_db):
    job, _ = operations.create_job(operation_db, kind="training", item_ids=["p1", "p2"])

    operations.set_item_states(
        operation_db,
        job["job_id"],
        [
            {"item_id": "p1", "state": "running"},
            {"item_id": "p2", "state": "running"},
        ],
    )
    operations.set_item_states(
        operation_db,
        job["job_id"],
        [
            {"item_id": "p1", "state": "succeeded"},
            {"item_id": "p2", "state": "succeeded"},
        ],
    )

    stored = operations.get_job(operation_db, job["job_id"])
    assert [item["state"] for item in stored["items"]] == [
        "succeeded",
        "succeeded",
    ]


def test_item_states_batch_rolls_back_when_an_item_is_missing(operation_db):
    job, _ = operations.create_job(operation_db, kind="training", item_ids=["p1", "p2"])

    with pytest.raises(LookupError, match="missing"):
        operations.set_item_states(
            operation_db,
            job["job_id"],
            [
                {"item_id": "p1", "state": "running"},
                {"item_id": "missing", "state": "running"},
            ],
        )

    stored = operations.get_job(operation_db, job["job_id"])
    assert [item["state"] for item in stored["items"]] == ["queued", "queued"]


def test_cancel_terminalizes_an_entire_running_batch(operation_db):
    job, _ = operations.create_job(operation_db, kind="training", item_ids=["p1", "p2"])
    operations.set_item_states(
        operation_db,
        job["job_id"],
        [
            {"item_id": "p1", "state": "running"},
            {"item_id": "p2", "state": "running"},
        ],
    )

    canceled = operations.request_cancel(operation_db, job["job_id"])

    assert canceled["state"] == "canceled"
    stored = operations.get_job(operation_db, job["job_id"])
    assert [item["state"] for item in stored["items"]] == [
        "canceled",
        "canceled",
    ]


def test_lightroom_handoff_preserves_backend_item_result(operation_db):
    job, _ = operations.create_job(operation_db, kind="edit", item_ids=["p1"])
    operations.set_item_state(
        operation_db,
        job["job_id"],
        "p1",
        "committing",
        result={"engine": "policy_v2", "confidence": 0.91},
    )

    operations.set_item_state(operation_db, job["job_id"], "p1", "succeeded")

    stored = operations.get_job(operation_db, job["job_id"])
    assert stored["items"][0]["result"] == {
        "engine": "policy_v2",
        "confidence": 0.91,
    }


def test_bounded_job_item_queries_preserve_requested_order(operation_db):
    job, _ = operations.create_job(
        operation_db,
        kind="edit",
        item_ids=["p1", "p2", "p3"],
    )
    operations.set_item_state(operation_db, job["job_id"], "p2", "running")

    selected = operations.get_job_items(
        operation_db,
        job["job_id"],
        ["p3", "missing", "p2", "p3"],
    )

    assert [item["item_id"] for item in selected] == ["p3", "p2"]
    assert selected[1]["state"] == "running"
    assert (
        operations.get_job_item(operation_db, job["job_id"], "p1")["state"] == "queued"
    )
    assert operations.get_job_item(operation_db, job["job_id"], "missing") is None


def test_cancel_marks_pre_application_items_and_finalizes(operation_db):
    job, _ = operations.create_job(
        operation_db, kind="metadata", item_ids=["p1", "p2", "p3"]
    )
    operations.set_item_state(operation_db, job["job_id"], "p1", "succeeded")
    operations.set_item_state(operation_db, job["job_id"], "p2", "committing")
    operations.complete_submission(operation_db, job["job_id"])

    canceled = operations.request_cancel(operation_db, job["job_id"])

    assert canceled["state"] == "canceled"
    items = operations.get_job(operation_db, job["job_id"])["items"]
    assert {item["item_id"]: item["state"] for item in items} == {
        "p1": "succeeded",
        "p2": "canceled",
        "p3": "canceled",
    }


@pytest.mark.parametrize("late_state", ["running", "succeeded", "failed"])
def test_late_worker_update_is_ignored_after_canceled_job_finalizes(
    operation_db, late_state
):
    job, _ = operations.create_job(operation_db, kind="index", item_ids=["p1"])
    operations.complete_submission(operation_db, job["job_id"])
    canceled = operations.request_cancel(operation_db, job["job_id"])
    assert canceled["state"] == "canceled"

    operations.set_item_state(
        operation_db,
        job["job_id"],
        "p1",
        late_state,
        error="late worker result",
    )

    stored = operations.get_job(operation_db, job["job_id"])
    assert stored["state"] == "canceled"
    assert stored["items"][0]["state"] == "canceled"


def test_inflight_item_cancels_instead_of_entering_client_handoff(operation_db):
    job, _ = operations.create_job(operation_db, kind="edit", item_ids=["p1"])
    operations.set_item_state(operation_db, job["job_id"], "p1", "running")
    operations.request_cancel(operation_db, job["job_id"])

    operations.set_item_state(operation_db, job["job_id"], "p1", "committing")

    stored = operations.get_job(operation_db, job["job_id"])
    assert stored["items"][0]["state"] == "canceled"


@pytest.mark.parametrize("late_state", ["succeeded", "failed", "committing"])
def test_canceled_inflight_item_cannot_publish_late_result(operation_db, late_state):
    job, _ = operations.create_job(operation_db, kind="metadata", item_ids=["p1"])
    operations.set_item_state(operation_db, job["job_id"], "p1", "running")
    operations.request_cancel(operation_db, job["job_id"])

    operations.set_item_state(
        operation_db,
        job["job_id"],
        "p1",
        late_state,
        error="late provider result" if late_state == "failed" else None,
    )

    stored = operations.get_job(operation_db, job["job_id"])
    assert stored["items"][0]["state"] == "canceled"


def test_recovery_marks_jobs_and_items_interrupted(operation_db):
    job, _ = operations.create_job(operation_db, kind="training", item_ids=["p1"])
    operations.set_job_state(operation_db, job["job_id"], "running")
    operations.set_item_state(operation_db, job["job_id"], "p1", "running")

    assert operations.recover_interrupted_jobs(operation_db) == 1
    recovered = operations.get_job(operation_db, job["job_id"])
    assert recovered["state"] == "interrupted"
    assert recovered["items"][0]["state"] == "interrupted"


def test_terminal_job_pruning_keeps_recent_diagnostics(operation_db):
    job_ids = []
    for index in range(4):
        job, _ = operations.create_job(operation_db, kind="edit")
        operations.set_job_state(operation_db, job["job_id"], "succeeded")
        job_ids.append(job["job_id"])

    deleted = operations.prune_terminal_jobs(
        operation_db, max_keep=2, minimum_age_seconds=0
    )

    assert deleted == 2
    assert operations.get_job(operation_db, job_ids[0]) is None
    assert operations.get_job(operation_db, job_ids[1]) is None
    assert operations.get_job(operation_db, job_ids[2]) is not None
    assert operations.get_job(operation_db, job_ids[3]) is not None


class _AdmissionSignal(threading.Event):
    """Expose when a worker checks cancellation while holding the admission lock."""

    def __init__(self):
        super().__init__()
        self.checked = threading.Event()

    def is_set(self):
        self.checked.set()
        return super().is_set()


def _claim(admission, resources, signal):
    with admission.acquire(resources, cancel_event=signal):
        return admission.snapshot()["in_use"]


def test_resource_claims_are_atomic_and_bounded():
    admission = operations.ResourceAdmission({"accelerator": 1, "cpu": 2})
    signal = _AdmissionSignal()
    claim = {"accelerator": 1, "cpu": 1}

    with ThreadPoolExecutor(max_workers=1) as pool:
        with admission.acquire(claim):
            waiter = pool.submit(_claim, admission, claim, signal)
            assert signal.checked.wait(timeout=2)
            snapshot = admission.snapshot()
            assert snapshot["waiting"] == 1
            # The spare CPU must remain available until the accelerator is free.
            assert snapshot["in_use"] == claim
            assert not waiter.done()
        assert waiter.result(timeout=2) == claim
    assert admission.snapshot()["in_use"] == {"accelerator": 0, "cpu": 0}


def test_resource_claims_release_after_worker_failure():
    admission = operations.ResourceAdmission({"accelerator": 1, "cpu": 2})

    with pytest.raises(RuntimeError, match="worker failed"):
        with admission.acquire({"accelerator": 1, "cpu": 2}):
            assert admission.snapshot()["in_use"] == {"accelerator": 1, "cpu": 2}
            raise RuntimeError("worker failed")

    assert admission.snapshot()["in_use"] == {"accelerator": 0, "cpu": 0}
    assert admission.snapshot()["waiting"] == 0


def _cancel_waiter(pool, admission, claim):
    signal = _AdmissionSignal()
    waiter = pool.submit(_claim, admission, claim, signal)
    assert signal.checked.wait(timeout=2)
    assert admission.snapshot()["waiting"] == 1
    signal.set()
    with pytest.raises(InterruptedError, match="^resource admission canceled$"):
        waiter.result(timeout=2)
    assert admission.snapshot()["waiting"] == 0


def test_waiting_resource_claim_can_be_canceled():
    claim = {"accelerator": 1}
    admission = operations.ResourceAdmission(claim)
    with ThreadPoolExecutor(max_workers=1) as pool, admission.acquire(claim):
        _cancel_waiter(pool, admission, claim)


def test_canceling_job_a_waiter_does_not_starve_job_b():
    claim = {"local_llm": 1}
    admission = operations.ResourceAdmission(claim)
    cancel_a = _AdmissionSignal()
    cancel_b = _AdmissionSignal()

    with ThreadPoolExecutor(max_workers=2) as pool:
        with admission.acquire(claim):
            job_a = pool.submit(_claim, admission, claim, cancel_a)
            assert cancel_a.checked.wait(timeout=2)
            assert admission.snapshot()["waiting"] == 1
            job_b = pool.submit(_claim, admission, claim, cancel_b)
            assert cancel_b.checked.wait(timeout=2)
            assert admission.snapshot()["waiting"] == 2
            cancel_a.set()
            with pytest.raises(InterruptedError, match="resource admission canceled"):
                job_a.result(timeout=2)
            assert admission.snapshot()["waiting"] == 1
            assert not job_b.done()
        assert job_b.result(timeout=2) == claim
    assert admission.snapshot()["in_use"] == {"local_llm": 0}
    assert admission.snapshot()["waiting"] == 0


@pytest.mark.parametrize(
    "iterations",
    [
        pytest.param(2, id="regression"),
        pytest.param(25, marks=pytest.mark.extended, id="stress"),
    ],
)
def test_repeated_canceled_waiters_release_all_admission_capacity(iterations):
    claim = {"local_llm": 1}
    admission = operations.ResourceAdmission(claim)

    with ThreadPoolExecutor(max_workers=1) as pool, admission.acquire(claim):
        for _ in range(iterations):
            _cancel_waiter(pool, admission, claim)

    with admission.acquire(claim):
        assert admission.snapshot()["in_use"] == claim
    assert admission.snapshot()["in_use"] == {"local_llm": 0}
    assert admission.snapshot()["waiting"] == 0


def test_maintenance_gate_drains_work_and_blocks_late_workflows():
    gate = operations.WorkflowMaintenanceGate()
    writer_signal = _AdmissionSignal()
    late_signal = _AdmissionSignal()
    maintenance_entered = threading.Event()
    release_maintenance = threading.Event()
    late_entered = threading.Event()

    def maintenance():
        with gate.maintenance(cancel_event=writer_signal):
            maintenance_entered.set()
            assert release_maintenance.wait(timeout=5)

    def late_workflow():
        with gate.workflow(cancel_event=late_signal):
            late_entered.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            with gate.workflow():
                writer = pool.submit(maintenance)
                assert writer_signal.checked.wait(timeout=2)
                assert gate.snapshot()["maintenance_waiting"] == 1
                late = pool.submit(late_workflow)
                assert late_signal.checked.wait(timeout=2)
                assert not maintenance_entered.is_set()
                assert not late_entered.is_set()
            assert maintenance_entered.wait(timeout=2)
            assert not late_entered.is_set()
        finally:
            release_maintenance.set()
        writer.result(timeout=2)
        late.result(timeout=2)
    assert late_entered.is_set()
    assert gate.snapshot() == {
        "active_workflows": 0,
        "maintenance_active": False,
        "maintenance_waiting": 0,
    }


def test_nested_workflow_does_not_deadlock_behind_waiting_maintenance():
    gate = operations.WorkflowMaintenanceGate()
    writer_signal = _AdmissionSignal()

    def maintenance():
        with gate.maintenance(cancel_event=writer_signal):
            assert gate.snapshot()["active_workflows"] == 0

    with ThreadPoolExecutor(max_workers=1) as pool:
        with gate.workflow():
            writer = pool.submit(maintenance)
            assert writer_signal.checked.wait(timeout=2)
            assert gate.snapshot()["maintenance_waiting"] == 1
            # Bound a regression that tries to queue behind the writer.
            cancel = threading.Event()
            deadline = threading.Timer(2, cancel.set)
            deadline.start()
            try:
                with gate.workflow(cancel_event=cancel):
                    assert gate.snapshot()["active_workflows"] == 1
            finally:
                deadline.cancel()
                deadline.join()
        writer.result(timeout=2)


def test_memory_pressure_only_scales_effective_limits_downward():
    maximums = operations.admission.maximum_capacities
    try:
        critical = operations.refresh_system_pressure(available_ratio=0.05, force=True)
        effective = operations.admission.capacities
        assert critical["level"] == "critical"
        assert effective["cpu_prepare"] <= maximums["cpu_prepare"]
        assert effective["image_bytes"] == max(1, maximums["image_bytes"] // 4)
        assert effective["accelerator"] == maximums["accelerator"]

        normal = operations.refresh_system_pressure(available_ratio=0.50, force=True)
        assert normal["level"] == "normal"
        assert operations.admission.capacities == maximums
    finally:
        operations.refresh_system_pressure(available_ratio=0.50, force=True)
