"""Job model and input validation for the carbon-aware scheduler.

This module is deliberately tiny and dependency-free. The `Job` dataclass is the
single source of truth for what a unit of schedulable compute looks like, and its
`__post_init__` is where malformed input is rejected *loudly* — the PRD (§4, §12)
is explicit that we never silently accept bad data and let it produce a
quietly-wrong schedule downstream.

Field names and semantics mirror the PRD §5 formulation exactly:

    job_id        stable identifier (used as the key in schedule dicts)
    arrival  a_j  earliest hour the job may run (inclusive)
    deadline d_j  latest hour the job may run (inclusive)
    duration p_j  number of run-hours required
    cores    r_j  integer core demand while running (the capacity resource)
    kwh_per_hour e_j  energy drawn per run-hour, in kWh

Rationale for the choices a reviewer is most likely to ask about
(full version in DECISIONS.md):

* `deadline` is *inclusive*. A job with arrival == deadline has a one-hour window.
  This keeps "window width" = ``deadline - arrival + 1`` and matches how the
  completion constraint is written in the ILP.

* `deferrable` is a *derived property*, not a stored field. A job is deferrable iff
  its feasible window is strictly wider than its duration (it has slack to move).
  Deriving it means the flag can never drift out of sync with the window; storing a
  bool would let the two disagree after any edit.

* We validate basic well-formedness here (non-negative times, positive duration /
  cores / energy, deadline >= arrival) but we deliberately do **not** reject a job
  whose duration exceeds its window. That is a *scheduling* infeasibility, and the
  PRD requires it to surface from the scheduler as a clear ``RuntimeError`` on the
  whole problem — not to be swallowed at construction time one job at a time.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    """One unit of (deferrable or rigid) compute to be placed in the horizon.

    Frozen so a Job is hashable and cannot be mutated out from under a schedule
    that already references it. Validation runs once, at construction.
    """

    job_id: int
    arrival: int
    deadline: int
    duration: int
    cores: int
    kwh_per_hour: float

    def __post_init__(self) -> None:
        # Type/well-formedness checks. We fail here rather than deep inside the
        # solver so the error names the offending field and value (PRD §4:
        # "No silent assumptions"; §12: "surface a clear error, never silently
        # drop jobs").
        if not isinstance(self.arrival, int) or self.arrival < 0:
            raise ValueError(f"job {self.job_id}: arrival must be a non-negative int, got {self.arrival!r}")
        if not isinstance(self.deadline, int) or self.deadline < self.arrival:
            raise ValueError(
                f"job {self.job_id}: deadline must be an int >= arrival "
                f"({self.arrival}), got {self.deadline!r}"
            )
        if not isinstance(self.duration, int) or self.duration < 1:
            raise ValueError(f"job {self.job_id}: duration must be a positive int (run-hours), got {self.duration!r}")
        if not isinstance(self.cores, int) or self.cores < 1:
            raise ValueError(f"job {self.job_id}: cores must be a positive int, got {self.cores!r}")
        if self.kwh_per_hour <= 0:
            raise ValueError(f"job {self.job_id}: kwh_per_hour must be > 0, got {self.kwh_per_hour!r}")

    @property
    def window(self) -> int:
        """Number of hours the job is allowed to run in (inclusive of both ends)."""
        return self.deadline - self.arrival + 1

    @property
    def slack(self) -> int:
        """Spare hours in the window beyond what the job needs. 0 => rigid."""
        return self.window - self.duration

    @property
    def deferrable(self) -> bool:
        """True iff the job has room to move (window strictly wider than duration).

        This is the PRD §5 definition: ``d_j - a_j + 1 > p_j``. A rigid job
        (slack == 0) must run in every hour of its window and cannot be shifted
        to greener hours; a deferrable job can.
        """
        return self.slack > 0
