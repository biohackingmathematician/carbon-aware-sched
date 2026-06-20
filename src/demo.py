"""Synthetic, dependency-free smoke test of the three-way scheduler comparison.

Purpose (PRD §9, Phase 1): reproduce the end-to-end story on made-up-but-honest
inputs so the pipeline is runnable before real data arrives in Phase 2. Run with:

    python -m src.demo

Everything here is *clearly synthetic* — a hand-written 24-hour carbon curve and a
fixed set of jobs. It is a demo, not a result: it fabricates no measurement and
prints only numbers it actually computes from these inputs. The real % reduction
and cost-of-forecast-error land in the README after Phase 2, on real data.

The scenario is a single 24-hour day on one cluster:

    * TRUE carbon    — a diurnal curve: cleanish overnight, a solar midday dip,
                       a dirty evening peak.
    * FORECAST carbon — the same shape but lagged by one hour, i.e. the
                       forecaster has the diurnal shape right but is an hour late
                       on *when* the clean/dirty hours fall. This is the realistic
                       failure mode of a diurnal forecast and is what gives the
                       cost-of-forecast-error something to measure. The schedule
                       still beats the status quo, just not by as much as perfect
                       foresight would.
    * JOBS           — a mix of wide-window deferrable jobs (which the optimizer
                       can move into green hours) and zero-slack rigid jobs (which
                       cannot move, no matter the carbon).
"""

from __future__ import annotations

from .jobs import Job
from .scheduler import (
    carbon_of_schedule,
    hourly_load,
    schedule_oblivious,
    schedule_optimal,
)

HORIZON = 24
CAPACITY = 8  # cores available each hour

# gCO2/kWh, one value per hour. Greenest hours are overnight (~2-4) and midday.
TRUE_CARBON = [
    210, 190, 170, 160, 165, 185,   # 00-05 overnight low
    250, 330, 390, 370, 300, 250,   # 06-11 morning ramp -> midday
    230, 225, 240, 275, 340, 430,   # 12-17 solar dip -> evening ramp
    485, 460, 405, 345, 285, 235,   # 18-23 evening peak -> decline
]

# The forecast has the right shape but is one hour late: the forecaster thinks
# the clean/dirty hours arrive an hour after they really do. Scoring the
# resulting schedule on TRUE_CARBON is what exposes the error. (A larger lag
# makes the forecast so wrong the schedule loses to the status quo — realistic,
# but a poor illustration; one hour keeps the story: still better than nothing,
# worse than perfect.)
FORECAST_CARBON = TRUE_CARBON[-1:] + TRUE_CARBON[:-1]


def _demo_jobs() -> list[Job]:
    """A deterministic, comfortably-feasible mix of deferrable and rigid jobs."""
    return [
        # Wide-window deferrable jobs: can be pushed into the greenest hours.
        Job(job_id=0, arrival=0, deadline=23, duration=4, cores=2, kwh_per_hour=3.0),
        Job(job_id=1, arrival=0, deadline=23, duration=3, cores=2, kwh_per_hour=2.5),
        Job(job_id=2, arrival=6, deadline=23, duration=5, cores=1, kwh_per_hour=2.0),
        Job(job_id=3, arrival=0, deadline=12, duration=2, cores=3, kwh_per_hour=4.0),
        # Rigid jobs (zero slack): must run in their window regardless of carbon.
        Job(job_id=4, arrival=18, deadline=19, duration=2, cores=2, kwh_per_hour=3.5),
        Job(job_id=5, arrival=8, deadline=8, duration=1, cores=1, kwh_per_hour=1.5),
    ]


def run(jobs=None):
    """Run the three schedulers and return every headline number as a dict.

    Returned so this can be imported and asserted on (a smoke test), not just
    printed. All carbon figures are scored on the TRUE series.
    """
    jobs = jobs if jobs is not None else _demo_jobs()
    by_id = {j.job_id: j for j in jobs}

    # 1. Oblivious: run-on-arrival, carbon-blind — the status quo.
    obl = schedule_oblivious(jobs, HORIZON, CAPACITY)
    # 2. Perfect foresight: optimize against the TRUE carbon (unbeatable bound).
    opt = schedule_optimal(jobs, HORIZON, CAPACITY, TRUE_CARBON)
    # 3. Forecast-driven: optimize against the FORECAST, then live with the truth.
    fc = schedule_optimal(jobs, HORIZON, CAPACITY, FORECAST_CARBON)

    c_obl = carbon_of_schedule(obl, by_id, TRUE_CARBON)
    c_opt = carbon_of_schedule(opt, by_id, TRUE_CARBON)
    c_fc = carbon_of_schedule(fc, by_id, TRUE_CARBON)

    achievable = c_obl - c_opt                       # best possible saving vs status quo
    cost_of_forecast_error = c_fc - c_opt            # emissions lost purely to being wrong
    return {
        "carbon_oblivious": c_obl,
        "carbon_perfect_foresight": c_opt,
        "carbon_forecast_driven": c_fc,
        "reduction_perfect_pct": 100.0 * achievable / c_obl if c_obl else 0.0,
        "reduction_forecast_pct": 100.0 * (c_obl - c_fc) / c_obl if c_obl else 0.0,
        "achievable_saving": achievable,
        "cost_of_forecast_error": cost_of_forecast_error,
        "pct_of_saving_lost": 100.0 * cost_of_forecast_error / achievable if achievable else 0.0,
    }


def plot(path: str = "docs/schedule_demo.png", jobs=None) -> str:
    """Render the synthetic load-shifting figure to ``path`` and return it.

    matplotlib is imported *inside* this function so the core demo/smoke test
    stays dependency-free — plotting is the only thing that needs it. The figure
    tells the load-shifting story in two stacked panels sharing an hourly x-axis:

        top    — the true carbon-intensity curve (where the clean/dirty hours are)
        bottom — cluster load per hour under the status quo vs the carbon-aware
                 optimum, so you can see work move out of the dirty evening peak
                 and into the greener overnight/midday hours.

    Everything is synthetic and labelled as such; this is an illustration of the
    mechanism, not a measured result.
    """
    import matplotlib

    matplotlib.use("Agg")  # headless: write a file, never open a window
    import matplotlib.pyplot as plt

    jobs = jobs if jobs is not None else _demo_jobs()
    by_id = {j.job_id: j for j in jobs}

    obl = schedule_oblivious(jobs, HORIZON, CAPACITY)
    opt = schedule_optimal(jobs, HORIZON, CAPACITY, TRUE_CARBON)
    load_obl = hourly_load(obl, jobs, HORIZON)
    load_opt = hourly_load(opt, jobs, HORIZON)

    c_obl = carbon_of_schedule(obl, by_id, TRUE_CARBON)
    c_opt = carbon_of_schedule(opt, by_id, TRUE_CARBON)
    saving_pct = 100.0 * (c_obl - c_opt) / c_obl if c_obl else 0.0

    hours = list(range(HORIZON))
    dirty = "#c0392b"   # carbon curve / status quo
    green = "#27ae60"   # carbon-aware

    fig, (ax_c, ax_l) = plt.subplots(
        2, 1, figsize=(10, 6.5), sharex=True, gridspec_kw={"height_ratios": [1, 1.4]}
    )

    # Top: true carbon intensity.
    ax_c.plot(hours, TRUE_CARBON, color=dirty, linewidth=2, label="true carbon intensity")
    ax_c.fill_between(hours, TRUE_CARBON, color=dirty, alpha=0.08)
    ax_c.set_ylabel("gCO₂ / kWh")
    ax_c.set_title("Carbon intensity over the day (synthetic)", fontsize=10, loc="left")
    ax_c.legend(loc="upper left", fontsize=8, frameon=False)
    ax_c.margins(x=0)

    # Bottom: load under each policy, grouped bars.
    width = 0.42
    ax_l.bar([h - width / 2 for h in hours], load_obl, width,
             color=dirty, alpha=0.85, label="oblivious (run on arrival)")
    ax_l.bar([h + width / 2 for h in hours], load_opt, width,
             color=green, alpha=0.85, label="carbon-aware optimum")
    ax_l.axhline(CAPACITY, color="black", linestyle="--", linewidth=0.8, alpha=0.5)
    # Place the label in the empty mid-afternoon gap so it doesn't collide with
    # the legend in the upper-left.
    ax_l.text(15, CAPACITY + 0.12, f"capacity = {CAPACITY} cores", fontsize=7, alpha=0.7)
    ax_l.set_ylabel("cores in use")
    ax_l.set_xlabel("hour of day")
    ax_l.set_xticks(hours)
    ax_l.set_xticklabels(hours, fontsize=7)
    ax_l.legend(loc="upper left", fontsize=8, frameon=False)
    ax_l.margins(x=0)

    fig.suptitle(
        f"Carbon-aware scheduling shifts load into greener hours  "
        f"(−{saving_pct:.1f}% CO₂ vs run-on-arrival)",
        fontsize=12, fontweight="bold",
    )
    fig.text(0.01, 0.005,
             "Synthetic illustration — real-data plot replaces this after Phase 2.",
             fontsize=7, alpha=0.6)
    fig.tight_layout(rect=(0, 0.02, 1, 0.97))

    import os

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Carbon-aware scheduler synthetic demo.")
    parser.add_argument(
        "--plot", nargs="?", const="docs/schedule_demo.png", default=None,
        metavar="PATH",
        help="also write the load-shifting figure (default: docs/schedule_demo.png). "
             "Requires matplotlib.",
    )
    args = parser.parse_args()

    r = run()
    print("Carbon-aware scheduler — synthetic demo (24h, one cluster)")
    print("=" * 62)
    print("All carbon figures in gCO2, scored on the TRUE carbon series.\n")
    print(f"  Oblivious (run on arrival) : {r['carbon_oblivious']:>10.1f}")
    print(f"  Perfect foresight (bound)  : {r['carbon_perfect_foresight']:>10.1f}"
          f"   (-{r['reduction_perfect_pct']:.1f}% vs oblivious)")
    print(f"  Forecast-driven (realistic): {r['carbon_forecast_driven']:>10.1f}"
          f"   (-{r['reduction_forecast_pct']:.1f}% vs oblivious)")
    print("-" * 62)
    print(f"  Achievable saving          : {r['achievable_saving']:>10.1f}")
    print(f"  Cost of forecast error     : {r['cost_of_forecast_error']:>10.1f}"
          f"   ({r['pct_of_saving_lost']:.1f}% of achievable saving lost)")
    print("=" * 62)
    print("Synthetic inputs — illustrative only. Real numbers land after Phase 2.")

    if args.plot is not None:
        out = plot(args.plot)
        print(f"\nWrote load-shifting figure to {out}")


if __name__ == "__main__":
    main()
