# Carbon-Aware Scheduler for Deferrable Compute

> Schedules deferrable batch/VM jobs into low-carbon-intensity hours under deadline
> and capacity constraints, and measures how much of the achievable carbon saving is
> lost to imperfect forecasting.

<!-- RESULTS HEADLINE — fill after Phase 2 (real data). Do not invent numbers. -->
**On [DATASET], over [WINDOW]:** carbon-aware scheduling cut emissions by **[X]%** vs
run-on-arrival; perfect foresight would reach **[Y]%**; **[Z]%** of the achievable
saving was lost to forecast error.

![load shifting](docs/schedule_demo.png)
<!-- replace the synthetic demo image with the real-data plot after Phase 2 -->

---

## What this is

A reproducible study + deployed dashboard showing that *deferrable* compute (ML
training, batch, low-priority VMs) can be shifted into greener hours of the grid.
The point of the project is not the optimizer — it's connecting a forecast to a
constrained decision and measuring the decision, not just the forecast.

**Live dashboard:** [LINK]  ·  **Design doc:** [PRD](PRD_carbon_aware_scheduler.md)
·  **Decisions & assumptions:** [DECISIONS.md](DECISIONS.md)

## How it works

Three schedulers run on identical jobs and the same realized carbon series:

1. **Oblivious** — run every job as early as possible (the status quo we beat).
2. **Perfect foresight** — optimize against the *true* future carbon (an unbeatable
   upper bound on savings).
3. **Forecast-driven** — optimize against a *forecast*, then score on what actually
   happened (the realistic system).

The headline metric is the **cost of forecast error** = `carbon(forecast-driven) −
carbon(perfect-foresight)`: the emissions lost purely to being wrong about the
future, separated from the optimizer's own quality.

Scheduling is a capacity-constrained integer program (deadline windows + cluster
capacity, objective = Σ energy × carbon). Modeling choices and their rationale live
in [`src/scheduler.py`](src/scheduler.py) and [DECISIONS.md](DECISIONS.md).

## Data & provenance

| Input | Source | License | Key assumption |
|---|---|---|---|
| Job stream | Azure `AzureTracesForPacking2020` | CC-BY-4.0 | priority → deferrable/rigid split (rule in DECISIONS.md) |
| Carbon intensity | Electricity Maps portal *(or UK Carbon Intensity API)* | ODbL *(free)* | hourly; one grid zone |
| Per-job energy | *not in trace* | — | constant per core-hour from a stated TDP figure |

All raw downloads go in `data/raw/` (git-ignored). A tiny committed fixture in
`data/fixtures/` lets the repo run with zero downloads. **Every assumption above is
restated, with its justification, in [DECISIONS.md](DECISIONS.md).**

## Reproduce

```bash
pip install -r requirements.txt

# --- available now (Phase 1) ---

# synthetic smoke test: the three-way comparison + the cost-of-forecast-error
# number, on made-up-but-honest inputs (no data downloads needed)
python -m src.demo

# same, and also (re)write the load-shifting figure to docs/schedule_demo.png
python -m src.demo --plot

# tests (the Phase 1 acceptance gate)
pytest -q

# --- Phase 2 (real data; src/evaluate.py not implemented yet) ---

# end-to-end on the committed fixture (no downloads, runs in minutes)
python -m src.evaluate --fixture

# full run after downloading real data into data/raw/ (see docs/DATA.md)
python -m src.evaluate --carbon data/raw/<zone>.csv --jobs data/raw/packing.csv --sample 5000
```

## Project structure

```
src/        jobs, carbon loaders, workload mapping, scheduler, forecast, evaluate
app/        Streamlit dashboard
tests/      feasibility / capacity / optimality-ordering / known-answer tests
notebooks/  carbon + workload EDA
data/       raw (git-ignored) + committed fixtures
```

## Forecasting

<!-- fill after Phase 3 -->
Carbon intensity is forecast with [MODEL], benchmarked against a seasonal-naive
baseline (MAE [..] vs [..]). The forecast feeds the forecast-driven scheduler; the
gap to perfect foresight is the cost-of-error number above.

## Limitations

<!-- keep this honest and specific; this section is what makes the rest credible -->
- Per-job energy is assumed constant per core-hour; results scale with that figure and
  a sensitivity sweep is in [notebooks/]( ).
- Single scalar capacity resource (cores); no network/memory/co-location effects.
- Jobs modeled as preemptible (non-contiguous run-hours allowed).
- Backtest on historical data; no live grid coupling or real-time control.
- Carbon shifting is temporal and intra-zone; spatial routing is a separate stretch
  (see PRD §11).

## Why not [X]?

Short answers to the obvious questions (full version in DECISIONS.md): ILP over RL
because it's optimal, fast at this scale, and fully explainable; this does **not**
defer latency-critical inference (that's why the LLM angle, if added, is spatial
routing, not time-shifting).

## License

Code: MIT. Data: see each source's license above; redistribution of raw data is not
included in this repo.
