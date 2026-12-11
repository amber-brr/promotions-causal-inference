"""
Estimate the effect of promotions on first purchase, using mass-send days as an instrument (report
Sections 4.2, 4.3 and 5).

Run:    uv run scripts/estimate.py
"""
import duckdb
import numpy as np
import pandas as pd
from scipy import stats

from common import ANALYSIS, RESULTS, Run

MAIN = [7, 11, 13, 14, 15, 21]   # single-day sends with control days and pre-send balance
SPECS = {                         # specification -> sends
    "main": MAIN,
    "add_early_2021": [1, 2, 3] + MAIN,                # poorly balanced: pool still new in Feb-Mar 2021
    "drop_holiday": [e for e in MAIN if e != 13],      # Dec 17 send, control days in the holiday season
}
OUTCOMES = ["y", "y60"]
ALPHA, POWER = 0.05, 0.80


def covariates(df):
    """Pre-send covariates C (days and counts on a log scale; other stages of the first event are the baseline)."""
    return pd.DataFrame({
        "log_days_since_approval": np.log1p(df.days_since_approval),
        "days_since_active": df.days_since_active,
        "log_activity_60d": np.log1p(df.n_activity_60d),
        "log_shopping_7d": np.log1p(df.n_shopping_7d),
        "log_shopping_30d": np.log1p(df.n_shopping_30d),
        "promo_days_60d": df.promo_days_60d,
        "phone_application": df.phone_application.astype(float),
        "first_discover": (df.first_stage == "Discover").astype(float),
        "first_apply": (df.first_stage == "Apply for Credit").astype(float),
    }, index=df.index).astype(float)


def effect(y, z, C, cluster):
    """Coefficient on z, and its customer-clustered SE, from OLS of y on z, centered C and z x C."""
    Cc = C - C.mean(0)
    X = np.column_stack([np.ones_like(z), z, Cc, z[:, None] * Cc])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    score = pd.DataFrame(X * (y - X @ beta)[:, None]).groupby(cluster).sum().to_numpy()
    bread = np.linalg.pinv(X.T @ X)
    return beta[1], np.sqrt((bread @ score.T @ score @ bread)[1, 1])


def episode_estimates(df, z_col="z"):
    """FS, ITT and LATE for one send, raw and adjusted."""
    z, cluster = df[z_col].to_numpy(float), df.customer_id.to_numpy()
    rows = []
    for method, C in {"raw": np.empty((len(df), 0)), "adjusted": covariates(df).to_numpy()}.items():
        fs, fs_se = effect(df.x.to_numpy(float), z, C, cluster)
        for out in OUTCOMES:
            itt, itt_se = effect(df[out].to_numpy(float), z, C, cluster)
            rows.append({"method": method, "outcome": out, "fs": fs, "fs_se": fs_se, "itt": itt, "itt_se": itt_se,
                         "late": itt / fs, "late_se": itt_se / fs})   # LATE SE treats FS as fixed (it is precise)
    return rows


def pooled(ep):
    """Equal-weight pooled FS, ITT and LATE across sends, with leave-one-out jackknife SEs."""
    k = len(ep)
    est = lambda d: {"fs": d.fs.mean(), "itt": d.itt.mean(), "late": d.itt.mean() / d.fs.mean()}
    loo = pd.DataFrame([est(ep.drop(i)) for i in ep.index])
    t_crit = stats.t.ppf(1 - ALPHA / 2, k - 1)
    row = {"episodes": k}
    for name, value in est(ep).items():
        se = np.sqrt((k - 1) / k * ((loo[name] - loo[name].mean()) ** 2).sum())
        row |= {name: value, f"{name}_se": se, f"{name}_lo": value - t_crit * se, f"{name}_hi": value + t_crit * se}
    row["itt_p"] = 2 * stats.t.sf(abs(row["itt"] / row["itt_se"]), k - 1)
    row["itt_mde"] = (t_crit + stats.t.ppf(POWER, k - 1)) * row["itt_se"]   # smallest ITT detectable at 80% power
    return row


def main(run):
    sends = sorted({e for eps in SPECS.values() for e in eps})
    df = duckdb.sql(f"FROM '{ANALYSIS / 'analysis_table.parquet'}' WHERE episode IN ({', '.join(map(str, sends))})").df()
    run.step("1. Load analysis table", rows=len(df), customers=int(df.customer_id.nunique()),
             rows_by_z=df.groupby("z").size().to_dict())

    # Balance: standardized mean difference of each covariate, send vs. control days
    bal = []
    for e, d in df.groupby("episode"):
        C, z = covariates(d), d.z.to_numpy() == 1
        smd = (C[z].mean() - C[~z].mean()) / np.sqrt((C[z].var() + C[~z].var()) / 2)
        bal.append({"episode": e, **smd.round(3).to_dict()})
    bal = pd.DataFrame(bal)
    run.save(bal, RESULTS / "balance.csv")
    run.step("2. Covariate balance", max_abs_smd=bal.set_index("episode").abs().max(axis=1).round(3).to_dict())

    send_day = df[df.z == 1].groupby("episode").ref_day.first().dt.date
    ep = pd.DataFrame([{"episode": e, "send_day": send_day[e], "n": len(d), **r}
                       for e, d in df.groupby("episode") for r in episode_estimates(d)])
    run.save(ep, RESULTS / "episodes.csv")
    run.step("3. Per-send estimates", sends=len(send_day))

    rows = []
    for spec, eps in SPECS.items():
        for (method, out), d in ep[ep.episode.isin(eps)].groupby(["method", "outcome"]):
            rows.append({"spec": spec, "method": method, "outcome": out, **pooled(d.reset_index(drop=True))})

    # Placebo: in sends with 2+ control days, call the last control day (1 week before the send) a send
    ctrl = df[(df.z == 0) & df.episode.isin(MAIN)].copy()
    ctrl["fake_z"] = (ctrl.ref_day == ctrl.groupby("episode").ref_day.transform("max")).astype(int)
    keep = ctrl.groupby("episode").ref_day.transform("nunique") >= 2
    plc = pd.DataFrame([{"episode": e, **r} for e, d in ctrl[keep].groupby("episode")
                        for r in episode_estimates(d, z_col="fake_z")])
    for (method, out), d in plc.groupby(["method", "outcome"]):
        est = pooled(d.reset_index(drop=True))   # no LATE: a fake send has no first stage
        rows.append({"spec": "placebo", "method": method, "outcome": out,
                     **{k: v for k, v in est.items() if not k.startswith("late")}})

    pool = pd.DataFrame(rows)
    run.save(pool, RESULTS / "pooled.csv")
    show = ["spec", "method", "outcome", "episodes", "fs", "itt", "itt_lo", "itt_hi", "itt_p", "itt_mde",
            "late", "late_lo", "late_hi"]
    run.step("4. Pooled estimates and placebo", results=pool[show].round(5).to_dict("records"))

    # Exclusion: with a direct effect gamma of a send, LATE(gamma) = (ITT - gamma) / FS. The tipping point is
    # the gamma that moves the lower bound of the LATE's CI to zero.
    main_adj = pool[(pool.spec == "main") & (pool.method == "adjusted")].set_index("outcome")
    run.step("5. Baseline and exclusion tipping point (percentage points)",
             control_day_mean={o: round(100 * df[(df.z == 0) & df.episode.isin(MAIN)][o].mean(), 2) for o in OUTCOMES},
             tipping_gamma={o: round(100 * main_adj.late_lo[o] * main_adj.fs[o], 2) for o in OUTCOMES})


if __name__ == "__main__":
    with Run("estimate", MAIN=MAIN, SPECS=SPECS, ALPHA=ALPHA, POWER=POWER) as run:
        main(run)
