# Estimating the Causal Effects of Promotions on First Purchases

Code for the final project of UCLA's graduate causal inference course. Using Fingerhut's customer journey event log, we treat days on which Fingerhut promoted a large proportion of customers at once as a natural experiment. The mass-send day is the instrument for receiving a promotion.

**Main result:** mass sends raised the probability of receiving a promotion by 49.1 percentage points (pp). However, promotions had no detectable effect on first purchase within 7 days (LATE −0.14 pp, 95% CI [−0.88, 0.60]) or on shipment within 60 days.

## Repository structure

```
scripts/
  common.py          shared paths, DuckDB setup and run logging
  clean.py           clean the raw event log                         (Section 2.2)
  describe.py        descriptive statistics and Figure 1 data        (Sections 2, 3.1)
  build_analysis.py  find mass sends, build the analysis table       (Sections 3.1, 4.2)
  estimate.py        first stage, ITT, LATE, balance, sensitivity    (Sections 4.2, 4.3, 5)
  figures.py         Figures 1, 2 and 4
results/             aggregate outputs (CSV) and run logs (results/logs/*.json)
figures/             report figures
data/                raw and intermediate data (not included)
```

## Setup

The scripts use [uv](https://docs.astral.sh/uv/) and Python 3.10 or later.

1. Install the dependencies:

   ```bash
   uv sync
   ```

2. Place the Fingerhut files in `data/raw/`. The data are not included in this repository.

   ```
   data/raw/data.csv                  event log
   data/raw/event-definitions.csv     event names, stages and milestones
   ```

## Run

Run the scripts in this order from the repository root:

```bash
uv run scripts/clean.py            # -> data/clean/
uv run scripts/describe.py         # -> results/
uv run scripts/build_analysis.py   # -> data/analysis/, results/
uv run scripts/estimate.py         # -> results/
uv run scripts/figures.py          # -> figures/
```

- **Logs.** Each script writes `results/logs/<script>_log.json`, even if the run fails. The log records the settings, the runtime and row count of each step, the check results, the output files, and the numbers quoted in the report.
- **Scratch space.** DuckDB spills to `~/.cache/fingerhut`.
- **WSL.** Keep the repository on the Linux file system (for example `~/`), not on `/mnt/c`.

## Where the report's numbers come from

| Report | Source |
|---|---|
| Section 2: data overview, cleaning counts | `logs/clean_log.json`, `logs/describe_log.json` |
| Figure 1 | `monthly_duplicates.csv`, `daily_promotions.csv` → `figures/fig_promo_duplicates.pdf` |
| Section 3.1: promotions and purchases by time since approval | `logs/describe_log.json` (step 8) |
| Figure 2 and the 2%/5% gap | `daily_promotion_rate.csv`, `logs/build_analysis_log.json` (step 4) → `figures/fig_send_detection.pdf` |
| Figure 3 (causal DAG) | TikZ in the LaTeX source |
| Section 4.1: promotion rates on send and control days | `logs/build_analysis_log.json` (step 9) |
| Tables 3 and 4 | `pooled.csv` |
| Figure 4 | `episodes.csv`, `pooled.csv` → `figures/fig_forest.png` |
| Section 5: baseline rate, exclusion tipping point | `logs/estimate_log.json` (step 5) |
| Appendix A.1, A.2, A.3 | `first_stage.csv` and `episodes.csv`, `balance.csv`, `sends.csv` |

Paths in the Source column are relative to `results/` unless they start with `figures/`.
