"""
Phase 1 acceptance gate for the carbon-aware scheduler.

These tests encode the correctness claims the project rests on. If any fails,
the schedule is not defensible. Run with: pytest -q
"""

import pytest

from src.scheduler import (
    Job, schedule_oblivious, schedule_optimal,
    carbon_of_schedule, hourly_load, _feasible_slots,
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def by_id(jobs):
    return {j.job_id: j for j in jobs}


def assert_valid_schedule(assign, jobs, horizon, capacity):
    """A schedule must: run each job exactly its duration, only inside its
    window, and never exceed capacity in any hour. This is the feasibility
    contract every scheduler output must satisfy."""
    # completion + window
    for job in jobs:
        ran = [t for t in range(horizon) if assign.get((job.job_id, t), 0) == 1]
        assert len(ran) == job.duration, (
            f"job {job.job_id} ran {len(ran)}h, needs {job.duration}h"
        )
        for t in ran:
            assert job.arrival <= t <= job.deadline, (
                f"job {job.job_id} ran at {t}, outside [{job.arrival},{job.deadline}]"
            )
    # capacity
    for t in range(horizon):
        used = sum(job.cores for job in jobs if assign.get((job.job_id, t), 0) == 1)
        assert used <= capacity, f"hour {t}: used {used} > capacity {capacity}"


# --------------------------------------------------------------------------- #
# feasibility contract — both schedulers
# --------------------------------------------------------------------------- #

@pytest.fixture
def small_jobs():
    # deterministic mix of rigid and deferrable jobs, comfortably feasible
    return [
        Job(0, arrival=0, deadline=5, duration=2, cores=2, kwh_per_hour=1.0),  # flexible
        Job(1, arrival=0, deadline=1, duration=2, cores=1, kwh_per_hour=1.0),  # rigid
        Job(2, arrival=2, deadline=6, duration=1, cores=3, kwh_per_hour=2.0),  # flexible
        Job(3, arrival=3, deadline=3, duration=1, cores=1, kwh_per_hour=0.5),  # rigid
    ]


def test_oblivious_is_feasible(small_jobs):
    horizon, cap = 8, 6
    assign = schedule_oblivious(small_jobs, horizon, cap)
    assert_valid_schedule(assign, small_jobs, horizon, cap)


def test_optimal_is_feasible(small_jobs):
    horizon, cap = 8, 6
    carbon = [100, 90, 80, 70, 60, 50, 40, 30]
    assign = schedule_optimal(small_jobs, horizon, cap, carbon)
    assert_valid_schedule(assign, small_jobs, horizon, cap)


def test_no_deadline_violations(small_jobs):
    # window adherence is checked inside assert_valid_schedule; assert explicitly too
    horizon, cap = 8, 6
    carbon = list(range(8))
    assign = schedule_optimal(small_jobs, horizon, cap, carbon)
    for job in small_jobs:
        for t in range(horizon):
            if assign.get((job.job_id, t), 0) == 1:
                assert t <= job.deadline


# --------------------------------------------------------------------------- #
# optimality ordering — the core invariants
# --------------------------------------------------------------------------- #

def test_optimal_no_worse_than_oblivious(small_jobs):
    """optimal_true minimizes carbon over all feasible schedules, so it can
    never emit more than the oblivious schedule scored on the same carbon."""
    horizon, cap = 8, 6
    carbon = [100, 90, 80, 70, 60, 50, 40, 30]
    obl = schedule_oblivious(small_jobs, horizon, cap)
    opt = schedule_optimal(small_jobs, horizon, cap, carbon)
    jb = by_id(small_jobs)
    assert carbon_of_schedule(opt, jb, carbon) <= carbon_of_schedule(obl, jb, carbon) + 1e-6


def test_forecast_driven_no_better_than_perfect_foresight(small_jobs):
    """Any schedule built on a (wrong) forecast, when scored on the TRUE carbon,
    cannot beat the schedule that optimized the true carbon directly."""
    horizon, cap = 8, 6
    true = [100, 10, 90, 20, 80, 30, 70, 40]
    forecast = [50, 50, 50, 50, 50, 50, 50, 50]  # deliberately uninformative
    opt = schedule_optimal(small_jobs, horizon, cap, true)
    fc = schedule_optimal(small_jobs, horizon, cap, forecast)
    jb = by_id(small_jobs)
    c_opt = carbon_of_schedule(opt, jb, true)
    c_fc = carbon_of_schedule(fc, jb, true)
    assert c_fc >= c_opt - 1e-6
    # and the cost of forecast error is non-negative
    assert (c_fc - c_opt) >= -1e-6


def test_zero_forecast_error_when_forecast_is_perfect(small_jobs):
    """If the forecast equals the truth, cost of forecast error must be 0."""
    horizon, cap = 8, 6
    true = [100, 10, 90, 20, 80, 30, 70, 40]
    opt = schedule_optimal(small_jobs, horizon, cap, true)
    fc = schedule_optimal(small_jobs, horizon, cap, true)  # forecast == true
    jb = by_id(small_jobs)
    assert abs(carbon_of_schedule(fc, jb, true) - carbon_of_schedule(opt, jb, true)) < 1e-6


# --------------------------------------------------------------------------- #
# known-answer cases — prove the optimizer does the obvious right thing
# --------------------------------------------------------------------------- #

def test_single_job_moves_to_cheapest_hour():
    job = Job(0, arrival=0, deadline=2, duration=1, cores=1, kwh_per_hour=1.0)
    carbon = [100, 10, 100]            # hour 1 is clearly greenest
    assign = schedule_optimal([job], horizon=3, capacity=10, carbon_used=carbon)
    assert assign[(0, 1)] == 1
    assert carbon_of_schedule(assign, {0: job}, carbon) == pytest.approx(10.0)


def test_capacity_forces_spread():
    """Two unit jobs, capacity for one per hour: the optimizer must place one in
    the green hour and spill the other into the dirty hour."""
    jobs = [
        Job(0, arrival=0, deadline=1, duration=1, cores=1, kwh_per_hour=1.0),
        Job(1, arrival=0, deadline=1, duration=1, cores=1, kwh_per_hour=1.0),
    ]
    carbon = [10, 100]
    assign = schedule_optimal(jobs, horizon=2, capacity=1, carbon_used=carbon)
    assert_valid_schedule(assign, jobs, 2, 1)
    # both hours used exactly once; total is forced to 10 + 100
    assert carbon_of_schedule(assign, by_id(jobs), carbon) == pytest.approx(110.0)


def test_rigid_job_cannot_shift():
    """A zero-slack job must run on arrival regardless of carbon."""
    job = Job(0, arrival=1, deadline=1, duration=1, cores=1, kwh_per_hour=1.0)
    carbon = [1, 1000, 1]              # arrival hour is the dirtiest
    assign = schedule_optimal([job], horizon=3, capacity=10, carbon_used=carbon)
    assert assign[(0, 1)] == 1
    assert not job.deferrable


# --------------------------------------------------------------------------- #
# infeasibility must fail loudly, never silently drop work
# --------------------------------------------------------------------------- #

def test_optimal_raises_when_duration_exceeds_window():
    job = Job(0, arrival=0, deadline=1, duration=5, cores=1, kwh_per_hour=1.0)
    with pytest.raises(RuntimeError):
        schedule_optimal([job], horizon=6, capacity=10, carbon_used=[1] * 6)


def test_oblivious_raises_when_capacity_insufficient():
    jobs = [
        Job(0, arrival=0, deadline=0, duration=1, cores=2, kwh_per_hour=1.0),
        Job(1, arrival=0, deadline=0, duration=1, cores=2, kwh_per_hour=1.0),
    ]
    with pytest.raises(RuntimeError):
        schedule_oblivious(jobs, horizon=1, capacity=3)


# --------------------------------------------------------------------------- #
# property check
# --------------------------------------------------------------------------- #

def test_deferrable_flag():
    flexible = Job(0, arrival=0, deadline=5, duration=2, cores=1, kwh_per_hour=1.0)
    rigid = Job(1, arrival=0, deadline=1, duration=2, cores=1, kwh_per_hour=1.0)
    assert flexible.deferrable is True
    assert rigid.deferrable is False
