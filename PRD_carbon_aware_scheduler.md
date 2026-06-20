# PRD — Carbon-Aware Scheduler for Deferrable Compute

**Status:** v1
**Author:** Agna Chan
**Date:** June 2026
**Purpose of this doc:** a build spec *and* the design record this project is
defended from in interviews. Every requirement below should map to something the
author can explain unprompted.

---

## 1. One-liner

A system that schedules deferrable batch/VM compute jobs into low-carbon-intensity
hours, subject to deadline and capacity constraints, and quantifies how much of the
achievable carbon saving is lost to imperfect forecasting (the "cost of forecast
error"). Ships as a reproducible repo plus a deployed dashboard.

## 2. Why this exists

Two audiences, one artifact:

- **The hiring manager.** This is a portfolio piece for ML-engineer / data-scientist
  roles in AI-infrastructure and energy (e.g. Gridmatic, Fluence, CoreWeave,
  GE Vernova, plus a talking point for Big-Tech infra/sustainability teams). It must
  read as: real data, sound method, every choice defensible.
- **The author, in an interview.** The project's job is to demonstrate *constrained
  sequential decision-making under uncertainty* — forecasting that feeds a
  constrained optimization, with the decision quality measured, not just the forecast
  accuracy.

Motivation to cite in the README (author to attach sources): data-center and
AI-driven electricity demand is rising sharply, grid carbon intensity varies
significantly within a day, and a meaningful share of compute (training, batch,
low-priority VMs) is time-flexible — so shifting it is a real lever, already used in
industry (carbon-aware computing).

## 3. Goals / non-goals

### Goals
- G1. Given a job set and an hourly carbon series, produce a feasible schedule that
  minimizes total gCO₂.
- G2. Benchmark three schedulers on identical inputs: carbon-oblivious (status quo),
  perfect-foresight optimum (upper bound), and forecast-driven (realistic).
- G3. Report the **cost of forecast error** = realized carbon of the forecast-driven
  schedule minus the perfect-foresight optimum.
- G4. Run on **real** public data (Azure Packing trace + grid carbon intensity), not
  synthetic.
- G5. Deploy an interactive dashboard a reviewer can explore.

### Non-goals (do not build these; they break defensibility or scope)
- N1. **No temporal shifting of latency-critical inference.** LLM inference cannot be
  deferred hours to wait for clean power. The LLM-inference traces are *only* in scope
  for the spatial-routing stretch goal (§11), never for temporal shifting.
- N2. No deep RL where a linear/integer program is correct and sufficient. (A learned
  policy may appear *only* as a benchmarked stretch, never as the unexplained core.)
- N3. No real-time / production deployment against live grids. Backtest on historical
  data only.
- N4. No claim of energy/grid domain expertise. The project demonstrates method
  transfer; domain assumptions are stated, not hidden.

## 4. Defensibility constraints (read before writing code)

This section overrides convenience. The implementation must:

- **Document the *why* of every modeling choice** inline (preemptible vs
  non-preemptible, discretization, energy model, solver choice). A reviewer reading
  one function should find the rationale there.
- **Prefer transparent methods.** Integer/linear programming and named statistical
  forecasters over black boxes. If a heavier method is added, keep the simple baseline
  alongside it and report both.
- **No silent assumptions.** Every place real data is missing a field (e.g. per-job
  energy), the assumption is named in code comments *and* surfaced in the README.
- **Keep dependencies minimal and standard.** Each new dependency needs a one-line
  justification in the README. No exotic libraries to save a few lines.
- **Never fabricate data.** If a data source is unavailable, stop and flag it; do not
  fill with plausible-looking numbers.
- **Build in reviewable phases (§9).** Do not jump ahead. Each phase ends with output
  the author signs off on before the next begins.

## 5. Technical formulation

Discrete hourly horizon `t = 0..T-1`. Carbon intensity `c_t` (gCO₂/kWh).

**Jobs.** Each job `j` has: arrival `a_j`, deadline `d_j` (inclusive), duration `p_j`
run-hours, core demand `r_j`, energy per run-hour `e_j` (kWh). A job is *deferrable*
iff its window is wider than its duration (`d_j - a_j + 1 > p_j`); otherwise rigid.

**Decision.** Binary `x_{j,t}` = job `j` runs in hour `t`. Jobs are **preemptible**
(need `p_j` hours anywhere in window, not necessarily contiguous) — defensible for
checkpointed training and most batch; non-preemptive/contiguous is a documented
extension, not in core scope.

**Constraints.**
- Completion: `Σ_t x_{j,t} = p_j` for each job, `t ∈ [a_j, d_j]`, else `x_{j,t}=0`.
- Capacity: `Σ_j x_{j,t} · r_j ≤ R` for every hour `t`.

**Objective.** Minimize `Σ_j Σ_t x_{j,t} · e_j · c_t`.

**Three schedulers (G2).**
1. `oblivious` — earliest-feasible greedy (run on arrival, capacity-respecting).
2. `optimal_true` — solve the ILP against the **true** carbon series (perfect
   foresight; lower bound on emissions / upper bound on savings).
3. `forecast_driven` — solve the ILP against the **forecast** carbon series, then
   score the resulting schedule on the **true** series.

**Headline metric (G3).** `cost_of_forecast_error = carbon(forecast_driven, true) −
carbon(optimal_true, true)`, reported both in kg CO₂ and as a % of achievable savings
lost. Secondary: % reduction vs oblivious for each policy; deadline violations (must
be 0 by construction); solver time vs job count.

Phase 1 implements items 1–3 and the metric in `src/scheduler.py` and `src/jobs.py`
(PuLP/CBC, `Job` dataclass, synthetic demo).

## 6. Data

| Need | Source | Access | Notes |
|---|---|---|---|
| Job stream | Azure `AzureTracesForPacking2020` | GitHub, CC-BY-4.0 | VM requests w/ priority, lifetime, normalized resources |
| Carbon intensity | Electricity Maps data portal | free CSV, hourly–5min, 2021–2025, ODbL | **5 free downloads/account** — spend deliberately |
| Carbon (free alt) | UK Carbon Intensity API | fully free, unlimited | use if avoiding the download cap; UK has strong diurnal swing |

**Field mapping (Azure Packing → `Job`):**

| `Job` field | Azure source | Assumption to state |
|---|---|---|
| `arrival` | VM request/start time | bucket to the hour |
| `duration` | VM lifetime | round up to whole hours |
| `cores` | normalized resource | scale to integer cores; document the scaling |
| flexible vs rigid | VM priority | low-priority → deferrable (assign slack); high-priority → rigid. **State the slack rule explicitly.** |
| `kwh_per_hour` | *not in trace* | assume constant per core-hour from a stated TDP figure; cite it |

**Data contracts.**
- Loaders return a tidy `pandas.DataFrame` for carbon (`timestamp_utc`, `gco2_per_kwh`)
  and a `list[Job]` for jobs, with timestamps aligned to the same UTC hourly index.
- A `--sample N` flag downsamples jobs so the repo runs end-to-end in minutes; full run
  documented separately.
- Raw downloads live in `data/raw/` (git-ignored); a tiny committed fixture in
  `data/fixtures/` lets CI and reviewers run without downloading anything.

## 7. Architecture

```
carbon-scheduler/
├── README.md
├── PRD_carbon_aware_scheduler.md
├── requirements.txt
├── data/
│   ├── raw/                # git-ignored real downloads
│   └── fixtures/           # tiny committed sample for tests/CI
├── src/
│   ├── jobs.py             # Job dataclass, validation
│   ├── carbon.py           # carbon loaders (Electricity Maps CSV, UK CI API)
│   ├── workload.py         # Azure Packing trace -> list[Job], field mapping
│   ├── scheduler.py        # ILP + oblivious + scoring  (from prototype)
│   ├── forecast.py         # carbon-intensity forecasters
│   └── evaluate.py         # runs the 3 schedulers, computes metrics
├── app/
│   └── dashboard.py        # Streamlit
├── notebooks/
│   └── 01_eda.ipynb        # carbon + workload exploration
└── tests/
    └── test_scheduler.py   # feasibility, capacity, cost-of-error sign checks
```

## 8. Tech stack

Python 3.11. PuLP + CBC (ILP — open, defensible). pandas / numpy. matplotlib for
static plots. Forecasting: start with `statsmodels` or `scikit-learn`; probabilistic
extension may use quantile gradient boosting. Streamlit for the dashboard. pytest.
No dependency without a README justification.

## 9. Phases & acceptance criteria

Each phase ends at a review gate. Author must be able to explain the output before
the next phase starts.

**Phase 1 — Harden the core.**
Implement `src/scheduler.py` + `src/jobs.py`. Add `tests/`:
schedule is feasible, capacity never exceeded, zero deadline violations,
`forecast_driven ≥ optimal_true ≥` (carbon of an unconstrained lower bound).
*Done when:* `pytest` passes and the synthetic demo reproduces the 3-way comparison.

**Phase 2 — Real data in.**
Implement `carbon.py` and `workload.py` with the §6 contracts. Wire `evaluate.py` to
run the full pipeline on a real carbon series + real Azure jobs. EDA notebook shows
the diurnal carbon curve and the job arrival/duration/priority distributions.
*Done when:* the 3-way comparison runs on real data and prints a real % reduction and
a real cost-of-forecast-error, with every data assumption listed in the README.

**Phase 3 — Forecasting (point).**
`forecast.py`: a seasonal-naive baseline plus one real model (e.g. gradient-boosted
or SARIMA) predicting hourly carbon. Report MAE/RMSE vs the naive baseline.
`forecast_driven` consumes the real forecast. *Done when:* the real model beats
seasonal-naive and the cost-of-forecast-error reflects the real forecast.

**Phase 4 — Dashboard + deploy.**
`app/dashboard.py`: headline carbon-saved, the load-shifting plot, forecast vs
realized carbon, the cost-of-error number, and sliders for deadline slack and cluster
capacity so a reviewer feels the tradeoff. Deploy (Streamlit Community Cloud).
*Done when:* a public URL works from a clean browser and the README links it.

**Phase 5 (stretch) — see §11.**

## 10. Definition of done (v1, phases 1–4)

- Clean repo, README with motivation, data provenance, **all stated assumptions**,
  results, and a "limitations" section.
- One reproducible command runs the full pipeline on the committed fixture.
- Deployed dashboard URL.
- A `TALKING_POINTS.md` (§12) the author has rehearsed.

## 11. Stretch goals (explicitly out of v1 scope)

- **S1. Spatial routing (the LLM angle).** Route inference requests to the greenest
  region *at the same instant*, across zones with differing carbon intensity. Uses the
  Azure LLM-inference traces legitimately (no temporal deferral). Separate formulation
  (assignment, not scheduling).
- **S2. Probabilistic forecasting + robust scheduling.** Quantile/interval carbon
  forecasts; report calibration (pinball loss / coverage); a CVaR-style robust
  scheduler that hedges forecast uncertainty. This is where the author's probabilistic
  ML depth shows; keep the point-forecast version as the baseline.
- **S3. Multi-objective.** Trade carbon against electricity cost (add an LMP price
  series) on a Pareto front.

## 12. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Code the author can't defend | Phase gates + inline rationale + review at each phase |
| ILP infeasible under tight capacity | Validate `Σ p_j·r_j ≤ R·T` per window; surface a clear error, never silently drop jobs |
| Over-engineering (RL, heavy deps) | Non-goals N2/N4 + dependency justification rule |
| Electricity Maps 5-download cap | Plan zones/years up front; UK CI API fallback |
| Per-job energy not in trace | Stated constant assumption; flagged as a limitation, not hidden |
| Reintroducing inference-deferral error | Non-goal N1; spatial routing only in S1 |

## 13. Build notes

1. Build **one phase at a time**. After each, walk through the key decisions and
   confirm they can be re-explained from scratch before moving on.
2. Keep a running `DECISIONS.md` capturing every assumption and why — this becomes
   half of `TALKING_POINTS.md`.
3. Every design choice in the repo should be one the author can defend line by line;
   that constraint is the whole point of the project.

## Appendix — TALKING_POINTS.md seed

- Why ILP and not RL? (Convex, optimal, fast at this scale, fully explainable; RL is
  a benchmarked stretch, not the core.)
- Why preemptible jobs? (Checkpointed training; keeps the assignment linear.)
- What is the cost of forecast error and why report it? (Separates optimizer quality
  from forecast quality; ties forecast accuracy to a physical/financial outcome.)
- Why can't this defer LLM inference? (Latency-critical; that's why the LLM angle is
  spatial routing, not temporal shifting.)
- Biggest limitation? (Per-job energy is assumed constant; single capacity resource;
  backtest not live.)
