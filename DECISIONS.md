# DECISIONS.md — modeling assumptions and why they hold up

This is the design record for the carbon-aware scheduler: every non-obvious modeling
and engineering choice, why it was made, what was rejected, and where it breaks. It
is written to be read aloud in an interview — if a reviewer points at any line of the
code and asks "why?", the answer is here. It is the seed of `TALKING_POINTS.md`
(PRD §13).

Each entry follows the same shape:

> **Decision** — what we did.
> **Why** — the reasoning.
> **Alternative rejected** — what we didn't do, and why not.
> **Limitation** — where this assumption stops being true.

Scope note: this covers **Phase 1** (the optimizer core). Data-mapping decisions
(Azure trace → jobs, carbon source, per-job energy figure) are stated here as the
*rules the code will follow*, and become concrete numbers in Phase 2.

---

## 1. Optimizer: integer program, not RL or a hand-tuned heuristic

**Decision.** The scheduler is a 0/1 integer linear program (ILP) solved with CBC
via PuLP.

**Why.** The problem is a linear objective (emissions) under linear constraints
(completion + capacity) over binary decisions — textbook ILP. At this scale the
solver returns the *provably optimal* schedule in well under a second, and every
term in the model maps to one sentence of plain English. That optimality is what
makes the whole study valid: `optimal_true` has to be a true lower bound on
emissions for the "cost of forecast error" to mean anything.

**Alternative rejected.** Reinforcement learning or a learned policy. It would be
slower, non-deterministic, impossible to prove optimal, and — fatally for a
portfolio piece — hard to defend line by line. Per PRD non-goal N2, a learned policy
may only ever appear as a *benchmarked stretch* beside this baseline, never as the
core. A greedy heuristic was also rejected as the optimizer (it is kept only as the
`oblivious` baseline): greedy gives no optimality guarantee, so we couldn't separate
"the optimizer left savings on the table" from "the forecast was wrong."

**Limitation.** ILP scales worse than greedy as jobs × hours grows. At portfolio
scale (thousands of jobs, a day–week of hours, sampled via `--sample`) it is
comfortably fast; a national-fleet, year-long instance would need decomposition or
an LP relaxation. Solver time vs job count is a stated secondary metric (PRD §5).

## 2. Jobs are preemptible (non-contiguous run-hours allowed)

**Decision.** A job needs `duration` run-hours placed *anywhere* in its window, not
necessarily back-to-back. The decision variable is one binary per (job, hour) with a
simple "sum to duration" completion constraint.

**Why.** This matches the target workload: checkpointed ML training and most batch
jobs can stop and resume. It also keeps the model a clean assignment problem — no
start-time variables, no big-M contiguity constraints — which is faster to solve and
far easier to explain. Preemptibility is exactly what lets the optimizer scatter a
job's hours into the greenest slots, which is the whole mechanism being studied.

**Alternative rejected.** Non-preemptive / contiguous scheduling (a job runs in one
unbroken block). It is more realistic for some workloads but needs start-time
variables and contiguity constraints, is a harder MILP, and models a *different*
job class. It is a documented extension, not core scope (PRD §5).

**Limitation.** Jobs with real checkpoint/restart cost, or that genuinely can't be
interrupted, are mis-modeled here — we'd be over-stating how freely they can move.

## 3. Time is discretized into whole hours

**Decision.** The horizon is `t = 0 .. T-1` in one-hour buckets. Arrivals,
deadlines, and durations are all in whole hours.

**Why.** Grid carbon-intensity data is published hourly (and the free UK Carbon
Intensity API is half-hourly, which we bucket up). Matching the decision resolution
to the *data* resolution avoids inventing sub-hour structure we have no signal for.
Hourly buckets also keep the ILP small enough to solve to optimality.

**Alternative rejected.** Finer (5-/15-minute) or continuous time. Finer resolution
multiplies the variable count for no extra information when the carbon signal itself
is hourly; continuous time changes the model class entirely. Not worth it.

**Limitation.** Sub-hour shifting and jobs shorter than an hour are invisible to the
model. Durations are rounded *up* to whole hours (PRD §6), which slightly
over-states each job's energy and capacity footprint — a conservative direction.

## 4. A single scalar capacity resource (cores)

**Decision.** One resource — `cores` — with a per-hour cap `R` (`capacity`). The
only sharing constraint is `sum over running jobs of cores <= R` in each hour.

**Why.** Cores are the first-order constraint on how much compute can run at once,
and one resource keeps the capacity constraint a single readable line. The point of
the project is the *carbon-vs-deadline* trade-off, and one clean resource dimension
shows it without drowning in infrastructure detail.

**Alternative rejected.** Multi-resource packing (cores + memory + network +
GPU/accelerator + co-location/affinity). That is a bin-packing problem in its own
right and would bury the carbon story under scheduling-systems complexity we're not
claiming expertise in (PRD non-goal N4).

**Limitation.** Real clusters are memory- or GPU-bound as often as core-bound;
a schedule feasible on cores alone may be infeasible in practice. Stated plainly as
a README limitation rather than modeled badly.

## 5. Energy per run-hour is a stated constant (not in the trace)

**Decision.** Each job carries `kwh_per_hour` (`e_j`), the energy it draws per hour
of running. The emissions of one running hour are `kwh_per_hour × carbon[hour]`. In
Phase 2 this constant comes from a **cited TDP figure per core-hour**, applied
uniformly; it is *not* present in the Azure trace.

**Why.** The Azure Packing trace has normalized resource requests but no power
figures. Rather than invent a per-job power model we can't defend, we make the
assumption explicit and singular: a constant energy rate from a published
thermal-design-power number. Results then scale linearly and transparently with that
one figure, which we sensitivity-sweep (PRD §6, README limitations). This honours the
PRD's "never fabricate; name the assumption in code *and* README" rule (§4).

**Alternative rejected.** A per-job or utilization-dependent power model. It would
look more sophisticated but would be fabricated precision — the trace simply doesn't
carry the data to fit one — and would make the results harder, not easier, to trust.

**Limitation.** Real per-job power varies with hardware, utilization, and workload
mix. A single constant is a deliberate simplification; the headline numbers move
proportionally with it, which is why the sensitivity sweep matters.

### 5a. Note: energy scales with hours, not with cores, in the objective

**Decision.** The emissions term uses `kwh_per_hour` directly; it does **not**
multiply by `cores`. Cores appear only in the capacity constraint.

**Why.** `kwh_per_hour` is defined as *this job's* energy draw per hour of running —
a per-job rate that already reflects the job's size. Keeping energy (objective) and
cores (capacity) as separate fields lets the two be set independently and keeps each
constraint doing one job. If you want energy to scale with cores, encode that when
you build the `Job` (set `kwh_per_hour` from a per-core figure × cores); the model
stays agnostic. The Phase 1 tests pin this behaviour (a job's carbon equals
`kwh_per_hour × carbon[t]` summed over its running hours).

**Limitation.** It is on the *caller* to keep `kwh_per_hour` and `cores` consistent
with the physical story they intend. The Phase 2 workload mapping will set
`kwh_per_hour` from the per-core TDP figure × core count so the two agree.

## 6. Deferrable vs rigid is derived from the window; priority sets the window

**Decision.** A job is **deferrable** iff its window is strictly wider than its
duration: `deadline − arrival + 1 > duration` (equivalently, it has positive slack).
`deferrable` is a computed property, never a stored flag. Which jobs *get* slack is
set upstream by **priority**: in Phase 2, low-priority Azure VMs are assigned a wider
window (slack) and high-priority VMs are made rigid (deadline = arrival + duration −
1). The exact slack rule will be stated explicitly at that point.

**Why.** Slack *is* deferability — a job can only be moved to a greener hour if its
window has room. Deriving the flag from the window means the two can never disagree;
a stored boolean could drift after any edit. Tying slack to priority encodes the real
policy lever: latency-sensitive/high-priority work runs now, flexible/low-priority
work is allowed to wait. This is also the guardrail against PRD non-goal N1 — a rigid
(zero-slack) job cannot be shifted no matter how dirty its hour, so latency-critical
work is never deferred. Tests confirm a zero-slack job stays put even when its only
hour is the dirtiest.

**Alternative rejected.** Storing an explicit `is_deferrable` flag independent of the
window (can contradict the window), or treating all jobs as equally shiftable
(would let the model defer work that must run now — the exact error N1 forbids).

**Limitation.** The priority→slack mapping is a modeling choice, not a fact in the
trace; the specific slack granted to low-priority jobs is an assumption we own and
will justify and sensitivity-check in Phase 2.

## 7. The three schedulers and the headline metric

**Decision.** Three policies run on identical jobs and are all scored on the **true**
carbon series:
1. `oblivious` — greedy run-on-arrival, carbon-blind (the status quo).
2. `optimal_true` — the ILP solved against the *true* carbon (perfect foresight;
   a lower bound on achievable emissions).
3. `forecast_driven` — the *same ILP* solved against a *forecast*, then scored on the
   truth.

The headline metric is **cost of forecast error** =
`carbon(forecast_driven, true) − carbon(optimal_true, true)`.

**Why.** Running one optimizer against two different carbon inputs is what cleanly
separates *optimizer quality* from *forecast quality*. `optimal_true` shows the best
any scheduler could do; `forecast_driven` shows what you actually get living with an
imperfect forecast; the gap between them is the emissions you lose purely to being
wrong about the future — nothing to do with the optimizer. That number is the
project's thesis: it ties forecast accuracy to a physical outcome (gCO₂), not just an
error metric. Two invariants are pinned by tests and hold by construction:
`oblivious ≥ optimal_true` (optimizing can't do worse than not) and
`forecast_driven ≥ optimal_true` when scored on the truth (a wrong forecast can't
beat perfect foresight). The cost of forecast error is therefore always ≥ 0.

**Alternative rejected.** Reporting only forecast accuracy (MAE/RMSE). Accuracy alone
doesn't tell you what the error *costs* — a forecast can be numerically off in hours
that don't matter for the decision. Measuring the decision is the point (PRD §2).

**Limitation.** `forecast_driven` can, with a bad enough forecast, emit *more* than
`oblivious` (optimizing hard against the wrong signal). That's a real risk worth
showing, not a bug — the synthetic demo deliberately uses a mild (1-hour-lag)
forecast so the illustration keeps the intended ordering
`optimal_true ≤ forecast_driven ≤ oblivious`.

## 8. Infeasibility fails loudly; work is never silently dropped

**Decision.** Both schedulers raise `RuntimeError` when a job cannot be placed —
duration exceeding its window, or capacity that can't absorb the load. `optimal`
pre-checks the duration-vs-window case per job (a precise message) before building
the ILP, and otherwise raises on any non-`Optimal` solver status.

**Why.** A scheduler that quietly returns a partial schedule is worse than one that
errors: you'd compute a carbon number for work that never ran and report a fictitious
saving. PRD §12 makes "surface a clear error, never silently drop jobs" a hard rule.
Tests assert both failure modes raise.

**Alternative rejected.** Returning a best-effort partial schedule, or dropping
infeasible jobs with a warning. Either silently corrupts the emissions accounting.

**Limitation.** The pre-check names only the per-job duration/window case; broader
capacity infeasibility surfaces as a generic "solver returned Infeasible" error
rather than a pinpointed cause.

## 9. Solver plumbing: CBC via `COIN_CMD`, deterministic and quiet

**Decision.** We solve with CBC through PuLP's current `COIN_CMD` API (binary
supplied by the `pulp[cbc]` extra / `cbcbox`), constructed in one helper
`_cbc_solver()`. Variables are built with `prob.add_variable_dicts(...)`. Solver
output values are `round()`-ed before being read back as 0/1.

**Why.** The older `PULP_CBC_CMD` and module-level `LpVariable.dicts` are deprecated
for PuLP 4.0 and emit `DeprecationWarning`s; the Phase 1 gate treats those warnings
as errors (`pytest.ini`), so migrating to the current API keeps the suite clean and
the project future-proof. One `_cbc_solver()` helper means every solve uses an
identical, deterministic configuration and there's a single place to change it.
Rounding guards against the tiny fractional residues a MILP solver can leave on
variables that are mathematically integer.

**Alternative rejected.** Staying on `PULP_CBC_CMD` (deprecated; fails the
warnings-as-errors gate) or a commercial solver like Gurobi (not open, adds a
licensing barrier that undercuts reproducibility — PRD §8 calls for open/defensible).

**Limitation.** `COIN_CMD` needs the CBC binary findable; we pass its path explicitly
via `cbcbox` because it isn't on `PATH` under `python -m pytest`, with a fallback to
`COIN_CMD`'s own PATH search for a system-installed cbc.
