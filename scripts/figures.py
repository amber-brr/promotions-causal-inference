"""
Figures 1, 2 and 4 of the report. Figure 3 (the causal DAG) is drawn in TikZ in the LaTeX source.

Run:    uv run scripts/figures.py
"""
import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd

from common import FIGURES, RESULTS, Run

BLUE, INK, INK2, AXIS = "#257de0", "#191919", "#666666", "#c2c2c2"
STYLE = {"axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "axes.grid.axis": "y",
         "axes.axisbelow": True, "grid.color": "#e7e7e7", "grid.linewidth": 0.5, "axes.edgecolor": AXIS,
         "pdf.fonttype": 42}   # embed TrueType fonts in the PDF
MAIN = [7, 11, 13, 14, 15, 21]


def fig_promo_duplicates(path):
    """Figure 1: (a) monthly % of raw rows that are exact duplicates, (b) daily % of active journeys promoted."""
    monthly = pd.read_csv(RESULTS / "monthly_duplicates.csv")
    dup = monthly.set_index(pd.to_datetime(monthly.month, format="%Y-%m"))
    daily = pd.read_csv(RESULTS / "daily_promotions.csv", index_col="day", parse_dates=True)
    window = (pd.Timestamp("2021-02-01"), pd.Timestamp("2023-02-01"))   # events kept
    last_send, change = pd.Timestamp("2022-07-14"), pd.Timestamp("2023-02-07")

    style = STYLE | {"font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8, "xtick.labelsize": 7,
                     "ytick.labelsize": 7}
    with plt.rc_context(style):
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(6.75, 3.3), sharex=True)
        ax1.bar(dup.index, dup.pct_duplicates, width=25, align="edge", color=BLUE)
        ax1.set(ylabel="% of rows", ylim=(0, 100))
        ax1.set_title("(a) Raw rows that are exact duplicates", loc="left")
        ax2.plot(daily.index, daily.pct_promoted, color=BLUE, lw=0.6)
        ax2.set(ylabel="% of journeys", ylim=(0, 100))
        ax2.set_title("(b) Active journeys receiving a promotion", loc="left")
        for ax in (ax1, ax2):
            ax.axvspan(*window, color="#f0f0f0", zorder=0, lw=0)
            ax.axvline(last_send, color=INK2, ls="--", lw=0.7)
            ax.axvline(change, color=INK2, ls="--", lw=0.7)
            ax.tick_params(colors=INK2, length=2)
        ax1.text(window[0], 96, " Period of events kept", va="top", fontsize=7, color=INK2)
        ax1.text(change, 96, " Recording change\n (Feb 7, 2023)", va="top", fontsize=7, color=INK)
        ax2.text(last_send, 96, " Last mass send (Jul 14, 2022)", va="top", fontsize=7, color=INK)
        ax2.xaxis.set_major_locator(mdates.MonthLocator(bymonth=(1, 7)))
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
        ax2.set_xlim(dup.index.min(), daily.index.max())
        fig.tight_layout(h_pad=0.6)
        fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
        plt.close(fig)


def fig_send_detection(path):
    """Figure 2: daily % of approved customers without a first purchase who were promoted, log scale."""
    rate = pd.read_csv(RESULTS / "daily_promotion_rate.csv", index_col="day", parse_dates=True)

    style = STYLE | {"font.size": 7, "axes.labelsize": 7, "xtick.labelsize": 6.5, "ytick.labelsize": 6.5}
    with plt.rc_context(style):
        fig, ax = plt.subplots(figsize=(3.25, 1.9))
        ax.plot(rate.index, rate.pct, color=BLUE, lw=0.5)
        ax.set_yscale("log")
        ax.axhline(5, color=INK2, ls="--", lw=0.6)
        ax.axhline(2, color="#999999", ls=":", lw=0.6)
        ax.text(rate.index[-1], 5, "5%", va="bottom", ha="right", fontsize=6.5, color=INK2)
        ax.text(rate.index[-1], 2, "2%", va="top", ha="right", fontsize=6.5, color="#999999")
        ax.set_ylabel("% promoted (log scale)")
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.xaxis.set_major_locator(mdates.MonthLocator(bymonth=(1, 7)))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b\n%Y"))
        ax.tick_params(colors=INK2, length=2)
        fig.tight_layout(pad=0.2)
        fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
        plt.close(fig)


def fig_forest(path):
    """Figure 4: adjusted ITT on 7-day first purchase by send (customer-level 95% CI) and pooled (t, k-1 df)."""
    ep = pd.read_csv(RESULTS / "episodes.csv")
    ep = ep[(ep.method == "adjusted") & (ep.outcome == "y") & ep.episode.isin(MAIN)]
    pool = pd.read_csv(RESULTS / "pooled.csv").query("spec == 'main' and method == 'adjusted' and outcome == 'y'").iloc[0]

    labels = list(ep.send_day) + ["Pooled"]
    est = [*(ep.itt * 100), pool.itt * 100]
    lo = [*((ep.itt - 1.96 * ep.itt_se) * 100), pool.itt_lo * 100]
    hi = [*((ep.itt + 1.96 * ep.itt_se) * 100), pool.itt_hi * 100]
    ypos = list(range(len(labels)))[::-1]

    fig, ax = plt.subplots(figsize=(7, 0.45 * len(labels) + 1.2))
    ax.axvline(0, color=AXIS, lw=1)
    ax.hlines(ypos, lo, hi, color=[BLUE] * (len(labels) - 1) + [INK], lw=2)
    ax.scatter(est[:-1], ypos[:-1], s=40, color=BLUE, zorder=3)
    ax.scatter(est[-1], ypos[-1], s=90, marker="D", color=INK, zorder=3)
    ax.set_yticks(ypos, labels, color=INK)
    ax.set_xlabel("Effect of a send day on 7-day first purchase (percentage points)", color=INK2)
    ax.set_title("Adjusted ITT by send, with pooled estimate", color=INK, loc="left")
    ax.tick_params(colors=INK2, left=False)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


if __name__ == "__main__":
    FIGURES.mkdir(exist_ok=True)
    with Run("figures") as run:
        for make, name in [(fig_promo_duplicates, "fig_promo_duplicates.pdf"),
                           (fig_send_detection, "fig_send_detection.pdf"),
                           (fig_forest, "fig_forest.png")]:
            make(FIGURES / name)
            run.output(FIGURES / name)
            run.step(name)
