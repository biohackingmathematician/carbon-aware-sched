"""Carbon-aware schedulers, scoring, and the feasibility helpers they share.

This is the core of Phase 1: the exact PRD §5 formulation, implemented with a
transparent integer program (PuLP + CBC) plus the greedy status-quo baseline we
aim to beat. Every schedule this module produces is a mapping

    assign : dict[(job_id, hour) -> 1]      # only *running* hours are stored

so ``assign.get((job_id, t), 0)`` reads as "did job j run in hour t?". Storing
only the 1s keeps the schedule small and makes ``carbon_of_schedule`` a simple
sum over the entries that are actually on.

The three schedulers the project compares (PRD §5 / G2) are:

    schedule_oblivious   run-on-arrival greedy — the status quo, carbon-blind
    schedule_optimal     the ILP; called twice by the evaluation harness:
                           * against the TRUE carbon  -> perfect-foresight optimum
                           * against a FORECAST        -> the realistic scheduler,
                             whose output is then scored on the true series

The headline metric (cost of forecast error) lives in the evaluation/demo layer;
this module provides the optimizer and the scorer it is built from.

Design rationale (full version in DECISIONS.md):

* **Preemptible jobs.** A job needs ``duration`` run-hours *anywhere* in its
  window, not contiguously. This matches checkpointed training / most batch work
  and keeps the model a clean assignment problem (one binary per (job, hour)).
  Non-preemptive (contiguous) scheduling is a documented extension, not core.

* **Single scalar capacity.** One resource, ``cores``, capped per hour at
  ``capacity``. Memory/network/co-location are out of scope and stated as a
  limitation rather than modeled badly.

* **Energy is per run-hour, independent of the objective's carbon term.** The
  objective is ``sum over running (job, hour) of kwh_per_hour * carbon[hour]``.
  Cores drive the capacity constraint, not the emissions term (see DECISIONS.md
  on constant energy-per-core-hour).

* **Infeasibility fails loudly.** Both schedulers raise ``RuntimeError`` rather
  than returning a partial schedule that silently drops work (PRD §4, §12).
"""

from __future__ import annotations

import pulp

from .jobs import Job

__all__ = [
    "Job",
    "schedule_oblivious",
    "schedule_optimal",
    "carbon_of_schedule",
    "hourly_load",
    "_feasible_slots",
]


def _cbc_solver() -> "pulp.LpSolver":
    """Return a quiet CBC solver via the current PuLP API.

    We use ``COIN_CMD`` rather than the older ``PULP_CBC_CMD`` (deprecated for
    PuLP 4.0). CBC is no longer bundled inside PuLP, so the ``pulp[cbc]`` extra
    installs the binary via the ``cbcbox`` package. We pass its path explicitly
    because the binary is not on ``PATH`` when tests run under
    ``python -m pytest`` without activating the venv. If ``cbcbox`` is absent we
    fall back to COIN_CMD's own PATH search, so a system-installed cbc still works.

    Kept behind one function so every solve uses an identical, deterministic
    solver configuration and there is a single place to change it.
    """
    try:
        import cbcbox

        return pulp.COIN_CMD(msg=False, path=cbcbox.cbc_bin_path())
    except ImportError:
        return pulp.COIN_CMD(msg=False)


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #

def _feasible_slots(job: Job, horizon: int) -> list[int]:
    """Hours in which ``job`` is allowed to run, clipped to the horizon.

    The window is ``[arrival, deadline]`` (deadline inclusive); we intersect it
    with ``[0, horizon-1]`` so a deadline past the end of the horizon simply
    yields fewer usable hours rather than an index error. If the result is
    shorter than the job's duration the job cannot possibly complete — the
    schedulers treat that as infeasible and raise.
    """
    start = max(0, job.arrival)
    end = min(horizon - 1, job.deadline)
    if end < start:
        return []
    return list(range(start, end + 1))


def carbon_of_schedule(assign: dict, jobs_by_id: dict, carbon) -> float:
    """Total emissions (gCO2) of a schedule scored against a carbon series.

    ``assign`` maps (job_id, hour) -> 1 for running hours; ``jobs_by_id`` maps
    job_id -> Job; ``carbon[hour]`` is gCO2/kWh. Emissions of one running hour
    are ``kwh_per_hour * carbon[hour]`` — the objective the ILP minimizes.

    Scoring is deliberately separate from optimizing: the forecast-driven
    schedule is *built* on a forecast series but *scored* here on the true
    series, which is exactly what makes the cost-of-forecast-error meaningful.
    """
    total = 0.0
    for (job_id, hour), running in assign.items():
        if running:
            total += jobs_by_id[job_id].kwh_per_hour * carbon[hour]
    return total


def hourly_load(assign: dict, jobs, horizon: int) -> list[int]:
    """Cores in use in each hour under ``assign`` (for capacity checks / plots)."""
    by_id = {j.job_id: j for j in jobs}
    load = [0] * horizon
    for (job_id, hour), running in assign.items():
        if running:
            load[hour] += by_id[job_id].cores
    return load


# --------------------------------------------------------------------------- #
# baseline scheduler: carbon-oblivious, run on arrival
# --------------------------------------------------------------------------- #

def schedule_oblivious(jobs, horizon: int, capacity: int) -> dict:
    """Run every job as early as possible, respecting only capacity — the status
    quo we measure savings against.

    Greedy by (arrival, job_id): each job grabs the earliest hours in its window
    that still have room for its cores. Because jobs are preemptible those hours
    need not be contiguous. It is carbon-blind by construction — it never looks
    at the carbon series — which is the whole point of having it as the baseline.

    Raises ``RuntimeError`` if any job cannot fit its full duration inside its
    window at capacity. We never return a schedule that drops work (PRD §12).
    """
    remaining = [capacity] * horizon  # cores still free in each hour
    assign: dict = {}

    for job in sorted(jobs, key=lambda j: (j.arrival, j.job_id)):
        slots = _feasible_slots(job, horizon)
        placed = 0
        for t in slots:  # earliest-first: "run on arrival"
            if placed == job.duration:
                break
            if remaining[t] >= job.cores:
                assign[(job.job_id, t)] = 1
                remaining[t] -= job.cores
                placed += 1
        if placed < job.duration:
            raise RuntimeError(
                f"oblivious: job {job.job_id} needs {job.duration}h at {job.cores} "
                f"cores within [{job.arrival},{job.deadline}] but only {placed}h fit "
                f"under capacity {capacity}. Infeasible — refusing to drop work."
            )
    return assign


# --------------------------------------------------------------------------- #
# optimal scheduler: the ILP (PRD §5)
# --------------------------------------------------------------------------- #

def schedule_optimal(jobs, horizon: int, capacity: int, carbon_used) -> dict:
    """Minimize total emissions against ``carbon_used`` via an integer program.

    This is the single optimizer behind two of the three benchmarked policies:
    pass the TRUE carbon series to get the perfect-foresight optimum, or a
    FORECAST series to get the realistic schedule (then score it on the truth
    with ``carbon_of_schedule``). Same code, different input — which is what lets
    the cost-of-forecast-error isolate forecast quality from optimizer quality.

    Formulation (PRD §5), with x[j,t] in {0,1} = "job j runs in hour t":
        minimize   sum_{j,t} x[j,t] * e_j * c_t
        s.t.       sum_t x[j,t] = p_j        for each job   (completion)
                   sum_j x[j,t] * r_j <= R   for each hour  (capacity)
                   x[j,t] defined only for t in the job's window (else 0)

    Raises ``RuntimeError`` if the program is infeasible (e.g. a job's duration
    exceeds its window, or capacity cannot absorb the load) rather than returning
    a partial schedule.
    """
    # Pre-check the one infeasibility we can name precisely and cheaply: a job
    # whose duration can't fit its (horizon-clipped) window. Catching it here
    # gives a per-job message; the solver would only report a generic status.
    slots_by_job = {}
    for job in jobs:
        slots = _feasible_slots(job, horizon)
        if len(slots) < job.duration:
            raise RuntimeError(
                f"optimal: job {job.job_id} needs {job.duration}h but only "
                f"{len(slots)}h are available in [{job.arrival},{job.deadline}] "
                f"within horizon {horizon}. Infeasible."
            )
        slots_by_job[job.job_id] = slots

    prob = pulp.LpProblem("carbon_aware_schedule", pulp.LpMinimize)

    # One binary per (job, feasible hour). We use prob.add_variable_dicts — the
    # current PuLP API — rather than the older module-level LpVariable.dicts (now
    # deprecated for PuLP 4.0) or hand-constructing an LpVariable per (job, hour).
    index = [(job.job_id, t) for job in jobs for t in slots_by_job[job.job_id]]
    x = prob.add_variable_dicts("run", index, cat=pulp.LpBinary)

    by_id = {job.job_id: job for job in jobs}

    # Objective: total emissions = sum of energy * carbon over running hours.
    prob += pulp.lpSum(
        x[(jid, t)] * by_id[jid].kwh_per_hour * carbon_used[t] for (jid, t) in index
    )

    # Completion: each job runs exactly its duration (preemptible => any hours).
    for job in jobs:
        prob += (
            pulp.lpSum(x[(job.job_id, t)] for t in slots_by_job[job.job_id]) == job.duration,
            f"complete_{job.job_id}",
        )

    # Capacity: cores in use never exceed R in any hour.
    for t in range(horizon):
        active = [x[(job.job_id, t)] * job.cores for job in jobs if t in slots_by_job[job.job_id]]
        if active:
            prob += (pulp.lpSum(active) <= capacity, f"capacity_{t}")

    # Solve with CBC via the current API (see _cbc_solver); msg=False keeps it quiet.
    prob.solve(_cbc_solver())

    status = pulp.LpStatus[prob.status]
    if status != "Optimal":
        raise RuntimeError(
            f"optimal: solver returned status {status!r} — no feasible schedule "
            f"exists for these jobs at capacity {capacity} over horizon {horizon}."
        )

    # Return only the running hours (value 1). Rounding guards against the tiny
    # fractional residues a MILP solver can leave on integer variables.
    return {(jid, t): 1 for (jid, t) in index if round(pulp.value(x[(jid, t)])) == 1}


if __name__ == "__main__":  # pragma: no cover - convenience entry point
    from .demo import main

    main()
