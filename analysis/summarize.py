"""
Summary of all complete runs: per-run KPIs, per-condition mean and 95 % confidence interval,
plots and LaTeX tables for the report.

Usage: python analysis/summarize.py [logs] [--out report/generated] [--no-traffic]

Reads   logs/<run>/manifest.json (status "complete"), logs/messages_<run>.csv,
        logs/<run>/sent/*.csv, logs/<run>/capture.pcap, logs/<run>/cpu.csv
Writes  logs/summary_runs.csv          one row per run
        logs/summary_conditions.csv    mean, standard deviation and 95 % CI half width per condition
        logs/summary_tls_delta.csv     paired TLS on - off differences (same scale and seed)
        <out>/fig_*.png                plots
        <out>/table_*.tex, numbers.tex tables and counters included by report/report.tex

Confidence interval: mean +- t(0.975, n-1) * s / sqrt(n) over the repetitions (seeds) of a condition.
If a condition was run more than once with the same seed, the newest run is used.
"""
import argparse, glob, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import runKpis, loadManifest, loadRuns, absWindow, ci95

parser = argparse.ArgumentParser()
parser.add_argument("logs", nargs="?", default="logs")
parser.add_argument("--out", default=None)
parser.add_argument("--no-traffic", action="store_true", help="skip tshark (faster)")
parser.add_argument("--from-runs", default=None,
                    help="rebuild tables and figures from an existing summary_runs.csv (no raw logs needed)")
args = parser.parse_args()
logsDir = os.path.abspath(args.logs)
outDir = args.out or os.path.join(os.path.dirname(logsDir), "report", "generated")
os.makedirs(outDir, exist_ok=True)

# ---------------------------------------------------------------- per-run table
rows = []
for path in [] if args.from_runs else sorted(glob.glob(os.path.join(logsDir, "*", "manifest.json"))):
    man, runDir, _ = loadManifest(path)
    if man.get("status") != "complete" or man.get("study") not in ("core", "tls", "sweep", "adaptive"):
        continue
    row = runKpis(path, withTraffic=not args.no_traffic)
    row["date"] = man.get("date", "")
    row["netem"] = man.get("netem", "")
    rows.append(row)
    print("read", row["run_id"])
if args.from_runs:
    rows = pd.read_csv(args.from_runs).to_dict("records")
    print("read %d runs from %s" % (len(rows), args.from_runs))
if not rows:
    sys.exit("no complete core/tls/sweep/adaptive runs with a manifest in " + logsDir)

runs = pd.DataFrame(rows).sort_values("date")
KEYS = ["study", "publishers", "qos", "load", "tls", "netem_delay", "netem_jitter", "netem_loss", "deadband_w"]
runs = runs.drop_duplicates(subset=KEYS + ["seed"], keep="last")          # newest run per condition and seed
runs = runs.sort_values(KEYS + ["seed"]).reset_index(drop=True)
if not args.from_runs:
    runs.to_csv(os.path.join(logsDir, "summary_runs.csv"), index=False)

METRICS = ["n_unique", "wire_kbps",
           "L1_p50_ms", "L1_p95_ms", "L2_p50_ms", "L2_p95_ms", "E2E_p50_ms", "E2E_p95_ms", "E2E_mean_ms",
           "pdr_percent", "offered_msg_s", "throughput_msg_s", "n_duplicates",
           "wire_bytes_per_msg", "tcp_payload_bytes_per_msg",
           "cpu_mosquitto_percent", "cpu_mosquitto_ms_per_msg", "cpu_bridge_percent", "cpu_influxdb_percent",
           "L1_p99_ms", "L1_over_180ms_percent", "L1_slow_median_ms", "L1_p95_burst_ms", "L1_p95_between_ms",
           "batch_mean", "batch_single_percent",
           "power_generated", "power_sent", "power_reduction_percent", "power_mae_w", "power_mae_percent",
           "power_max_error_w"]
METRICS = [m for m in METRICS if m in runs.columns]

condRows = []
for key, g in runs.groupby(KEYS):
    row = dict(zip(KEYS, key))
    row["runs"] = len(g)
    row["seeds"] = " ".join(str(s) for s in sorted(g["seed"]))
    row["n_unique_total"] = int(g["n_unique"].sum())
    row["n_duplicates_total"] = int(g["n_duplicates"].sum())
    for m in METRICS:
        row[m + "_mean"] = g[m].mean()
        row[m + "_sd"] = g[m].std(ddof=1) if len(g) > 1 else float("nan")
        row[m + "_ci95"] = ci95(g[m])
    condRows.append(row)
cond = pd.DataFrame(condRows)
cond.to_csv(os.path.join(logsDir, "summary_conditions.csv"), index=False)

core = cond[cond["study"] == "core"]
tls = cond[cond["study"] == "tls"]
sweep = cond[cond["study"] == "sweep"].copy()
adaptive = cond[cond["study"] == "adaptive"].copy()

# ---------------------------------------------------------------- paired TLS differences
DELTA = [m for m in ["L1_p50_ms", "L1_p95_ms", "E2E_p50_ms", "E2E_p95_ms", "wire_bytes_per_msg",
                     "cpu_mosquitto_percent", "cpu_mosquitto_ms_per_msg"] if m in runs.columns]
deltaRows = []
tlsRuns = runs[runs["study"] == "tls"]
for n, g in tlsRuns.groupby("publishers"):
    off = g[g["tls"] == 0].set_index("seed")
    on = g[g["tls"] == 1].set_index("seed")
    seeds = sorted(set(off.index) & set(on.index))
    if not seeds:
        continue
    row = {"publishers": n, "pairs": len(seeds)}
    for m in DELTA:
        d = on.loc[seeds, m] - off.loc[seeds, m]
        row[m + "_delta_mean"] = d.mean()
        row[m + "_delta_ci95"] = ci95(d)
        base = off.loc[seeds, m].mean()
        row[m + "_delta_percent"] = 100.0 * d.mean() / base if base else float("nan")
    deltaRows.append(row)
delta = pd.DataFrame(deltaRows)
delta.to_csv(os.path.join(logsDir, "summary_tls_delta.csv"), index=False)

# ---------------------------------------------------------------- plots
# Colour = QoS (identity), line style and marker = load, so the series can be told apart without colour.
BLUE, ORANGE, AQUA, VIOLET = "#2a78d6", "#eb6834", "#1baf7a", "#6250d6"
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#dddcd6"
SERIES = [(0, "steady", BLUE, "-", "o"), (0, "bursty", BLUE, "--", "s"),
          (1, "steady", ORANGE, "-", "o"), (1, "bursty", ORANGE, "--", "s")]
plt.rcParams.update({"font.size": 9, "axes.edgecolor": MUTED, "axes.labelcolor": INK, "text.color": INK,
                     "xtick.color": MUTED, "ytick.color": MUTED, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
                     "axes.axisbelow": True, "legend.frameon": False, "figure.dpi": 150})
SCALES = [10, 50, 100]


def panels(metrics, name, zero=True, cols=3):
    """Small multiples: one panel per metric, x = number of publishers, four series."""
    metrics = [(m, lab) for m, lab in metrics if m + "_mean" in core.columns]
    if core.empty or not metrics:
        return
    cols = min(cols, len(metrics))
    nrows = -(-len(metrics) // cols)
    fig, axes = plt.subplots(nrows, cols, figsize=(3.4 * cols, 2.9 * nrows + 0.3), squeeze=False)
    for ax in axes.flat[len(metrics):]:
        ax.set_visible(False)
    for ax, (m, label) in zip(axes.flat, metrics):
        for i, (qos, load, color, style, marker) in enumerate(SERIES):
            g = core[(core["qos"] == qos) & (core["load"] == load)].set_index("publishers")
            xs = [SCALES.index(n) + (i - 1.5) * 0.06 for n in SCALES if n in g.index]   # small offset: error bars stay visible
            ns = [n for n in SCALES if n in g.index]
            if not ns:
                continue
            ax.errorbar(xs, g.loc[ns, m + "_mean"], yerr=g.loc[ns, m + "_ci95"].fillna(0), color=color,
                        linestyle=style, marker=marker, markersize=5, linewidth=2, capsize=3,
                        markeredgecolor="white", markeredgewidth=0.8, label="QoS %d, %s" % (qos, load))
        ax.set_xticks(range(len(SCALES)))
        ax.set_xticklabels(SCALES)
        ax.set_xlabel("number of publishers")
        ax.set_ylabel(label)
        if zero:
            ax.set_ylim(bottom=0)
        if m == "pdr_percent":
            ax.set_ylim(top=100.5)                      # PDR cannot exceed 100 %
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=4, fontsize=8)
    fig.tight_layout(rect=(0, 0.25 / (2.9 * nrows + 0.3), 1, 1))
    fig.savefig(os.path.join(outDir, name), dpi=200)
    plt.close(fig)
    print("saved", name)


panels([("E2E_p50_ms", "End-to-end latency p50 [ms]"), ("E2E_p95_ms", "End-to-end latency p95 [ms]")],
       "fig_core_e2e.png")
panels([("L1_p50_ms", "L1 p50 [ms]"), ("L1_p95_ms", "L1 p95 [ms]"),
        ("L2_p50_ms", "L2 p50 [ms]"), ("L2_p95_ms", "L2 p95 [ms]")], "fig_core_l1_l2.png", cols=2)
panels([("throughput_msg_s", "Throughput [unique msg/s]"), ("pdr_percent", "PDR [%]"),
        ("wire_bytes_per_msg", "Wire bytes per delivered message")], "fig_core_delivery.png", zero=False)
panels([("cpu_mosquitto_percent", "Broker CPU [% of one core]"),
        ("cpu_bridge_percent", "Bridge CPU [% of one core]"),
        ("cpu_influxdb_percent", "InfluxDB CPU [% of one core]")], "fig_core_cpu.png")

# TLS: grouped bars, one panel per metric
tlsMetrics = [(m, lab) for m, lab in [("E2E_p50_ms", "End-to-end p50 [ms]"), ("E2E_p95_ms", "End-to-end p95 [ms]"),
                                      ("wire_bytes_per_msg", "Wire bytes per message"),
                                      ("cpu_mosquitto_percent", "Broker CPU [% of one core]")]
              if m + "_mean" in tls.columns]
if not tls.empty and tlsMetrics:
    fig, axes = plt.subplots(1, len(tlsMetrics), figsize=(2.9 * len(tlsMetrics), 3.1), squeeze=False)
    scales = sorted(tls["publishers"].unique())
    for ax, (m, label) in zip(axes[0], tlsMetrics):
        for j, (state, color, name) in enumerate([(0, AQUA, "TLS off"), (1, VIOLET, "TLS on")]):
            g = tls[tls["tls"] == state].set_index("publishers")
            ns = [n for n in scales if n in g.index]
            xs = [scales.index(n) + (j - 0.5) * 0.36 for n in ns]
            bars = ax.bar(xs, g.loc[ns, m + "_mean"], width=0.32, color=color, label=name,
                          yerr=g.loc[ns, m + "_ci95"].fillna(0), capsize=3, error_kw={"ecolor": MUTED, "linewidth": 1})
            for x, v, e in zip(xs, g.loc[ns, m + "_mean"], g.loc[ns, m + "_ci95"].fillna(0)):
                ax.annotate("%.3g" % v, (x, v + e), xytext=(0, 3), textcoords="offset points",
                            ha="center", fontsize=7, color=INK)
        ax.set_xticks(range(len(scales)))
        ax.set_xticklabels(scales)
        ax.set_xlabel("number of publishers")
        ax.set_ylabel(label)
        ax.margins(y=0.15)
        ax.grid(axis="x", visible=False)
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=2, fontsize=8)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    fig.savefig(os.path.join(outDir, "fig_tls.png"), dpi=200)
    plt.close(fig)
    print("saved fig_tls.png")

# Burst timeline: one bursty run at the largest scale per QoS, 5 s bins
bursty = runs[(runs["study"] == "core") & (runs["load"] == "bursty")]
if not bursty.empty:
    top = bursty[bursty["publishers"] == bursty["publishers"].max()]
    picks = [top[top["qos"] == q].iloc[0] for q in (0, 1) if (top["qos"] == q).any()]
    fig, axes = plt.subplots(2, 1, figsize=(6.8, 4.4), sharex=True)
    for r in picks:
        man, runDir, _ = loadManifest(os.path.join(logsDir, r["run_id"]))
        full = loadRuns(os.path.join(logsDir, "messages_" + r["run_id"] + ".csv"), 0)[0][0][1]
        df = absWindow(full, int(man["t_start_ns"]), int(man["t_end_ns"])).drop_duplicates(subset=["device_id", "seq"])
        df["bin"] = ((df["t_pub"] - int(man["t_start_ns"])) / 1e9 // 5) * 5 + 2.5
        df["L1"] = (df["t_sub"] - df["t_pub"]) / 1e6
        g = df.groupby("bin")
        color = BLUE if r["qos"] == 0 else ORANGE
        label = "QoS %d (seed %s)" % (r["qos"], r["seed"])
        axes[0].plot(g.size() / 5.0, color=color, linewidth=2, label=label)
        axes[1].plot(g["L1"].quantile(0.95), color=color, linewidth=2, label=label)
    axes[0].set_ylabel("throughput [msg/s]")
    axes[1].set_ylabel("L1 p95 [ms]")
    axes[1].set_xlabel("time in the measured window [s]")
    for ax in axes:
        ax.set_ylim(bottom=0)
        for b in (10, 70):
            ax.axvspan(b, b + 10, color=GRID, alpha=0.6, linewidth=0)       # nominal burst intervals
    axes[0].legend(fontsize=8, loc="upper right")
    fig.tight_layout()
    fig.savefig(os.path.join(outDir, "fig_burst_timeline.png"), dpi=200)
    plt.close(fig)
    print("saved fig_burst_timeline.png")


# ---------------------------------------------------------------- LaTeX tables
def pm(row, m, digits=1):
    """mean +- CI half width as LaTeX."""
    mean, ci = row.get(m + "_mean", float("nan")), row.get(m + "_ci95", float("nan"))
    if pd.isna(mean):
        return "--"
    if pd.isna(ci):
        return "%.*f" % (digits, mean)
    return "%.*f\\,$\\pm$\\,%.*f" % (digits, mean, digits, ci)


def table(path, header, align, lines, caption_note):
    with open(os.path.join(outDir, path), "w") as f:
        f.write("% generated by analysis/summarize.py - do not edit\n")
        f.write("\\begin{tabular}{%s}\n\\toprule\n%s \\\\\n\\midrule\n" % (align, header))
        f.write("\n".join(lines) + "\n")
        f.write("\\bottomrule\n\\end{tabular}\n")
    print("saved", path, caption_note)


def count(row):
    """Mean number of delivered messages per run (the number of samples)."""
    return "%d" % round(row["n_unique_mean"])


if not core.empty:
    order = core.sort_values(["publishers", "qos", "load"], ascending=[True, True, False])
    lines = ["%d & %d & %s & %s & %s & %s & %s & %s & %s & %s & %s \\\\" % (
        r["publishers"], r["qos"], r["load"], count(r), pm(r, "L1_p50_ms"), pm(r, "L1_p95_ms"),
        pm(r, "L2_p50_ms"), pm(r, "L2_p95_ms"), pm(r, "E2E_mean_ms"), pm(r, "E2E_p50_ms"), pm(r, "E2E_p95_ms"))
        for _, r in order.iterrows()]
    table("table_core_latency.tex",
          "Pub. & QoS & Load & Msgs/run & L1 p50 & L1 p95 & L2 p50 & L2 p95 & E2E mean & E2E p50 & E2E p95",
          "rrlrrrrrrrr", lines, "")
    lines = ["%d & %d & %s & %s & %s & %s & %s & %d & %s & %s \\\\" % (
        r["publishers"], r["qos"], r["load"], pm(r, "offered_msg_s"), pm(r, "wire_kbps"), pm(r, "throughput_msg_s"),
        pm(r, "pdr_percent", 2), r["n_duplicates_total"], pm(r, "wire_bytes_per_msg", 0),
        pm(r, "cpu_mosquitto_percent", 2))
        for _, r in order.iterrows()]
    table("table_core_delivery.tex",
          "Pub. & QoS & Load & Offered [msg/s] & Traffic [kbps] & Throughput [msg/s] & PDR [\\%] & Dupl. & Bytes/msg & Broker CPU [\\%]",
          "rrlrrrrrrr", lines, "")

if not core.empty and "L1_p99_ms_mean" in core.columns:
    order = core.sort_values(["publishers", "qos", "load"], ascending=[True, True, False])
    lines = ["%d & %d & %s & %s & %s & %s & %s & %s & %s \\\\" % (
        r["publishers"], r["qos"], r["load"], pm(r, "L1_p99_ms"), pm(r, "L1_over_180ms_percent", 2),
        pm(r, "L1_slow_median_ms", 0),
        pm(r, "L1_p95_burst_ms") if r["load"] == "bursty" else "--",
        pm(r, "L1_p95_between_ms") if r["load"] == "bursty" else "--",
        pm(r, "batch_mean", 2))
        for _, r in order.iterrows()]
    table("table_core_tail.tex",
          "Pub. & QoS & Load & L1 p99 [ms] & L1 $>$ 180 ms [\\%] & Median of late msgs [ms] & L1 p95 in bursts & L1 p95 between & Msgs per DB write",
          "rrlrrrrrr", lines, "")

if not tls.empty:
    order = tls.sort_values(["publishers", "tls"])
    lines = ["%d & %s & %s & %s & %s & %s & %s & %s & %s & %s \\\\" % (
        r["publishers"], "on" if r["tls"] else "off", count(r), pm(r, "E2E_mean_ms"), pm(r, "E2E_p50_ms"),
        pm(r, "E2E_p95_ms"), pm(r, "wire_bytes_per_msg", 0), pm(r, "wire_kbps"), pm(r, "cpu_mosquitto_percent", 2),
        pm(r, "cpu_mosquitto_ms_per_msg", 3))
        for _, r in order.iterrows()]
    table("table_tls.tex",
          "Pub. & TLS & Msgs/run & E2E mean & E2E p50 & E2E p95 & Bytes/msg & Traffic [kbps] & Broker CPU [\\%] & CPU [ms/msg]",
          "rlrrrrrrrr", lines, "")
if not delta.empty:
    def dm(r, m, digits):
        if m + "_delta_mean" not in r or pd.isna(r[m + "_delta_mean"]):
            return "--"
        ci = r[m + "_delta_ci95"]
        txt = "%+.*f" % (digits, r[m + "_delta_mean"])
        if not pd.isna(ci):
            txt += "\\,$\\pm$\\,%.*f" % (digits, ci)
        if not pd.isna(r[m + "_delta_percent"]):
            txt += " (%+.1f\\,\\%%)" % r[m + "_delta_percent"]
        return txt
    lines = ["%d & %d & %s & %s & %s & %s \\\\" % (
        r["publishers"], r["pairs"], dm(r, "E2E_p50_ms", 2), dm(r, "E2E_p95_ms", 2),
        dm(r, "wire_bytes_per_msg", 0), dm(r, "cpu_mosquitto_percent", 2)) for _, r in delta.iterrows()]
    table("table_tls_delta.tex",
          "Pub. & Pairs & $\\Delta$ E2E p50 [ms] & $\\Delta$ E2E p95 [ms] & $\\Delta$ bytes/msg & $\\Delta$ broker CPU [pp]",
          "rrrrrr", lines, "")

# counters used in the report text
# ---------------------------------------------------------------- extension C: impairment sweep
def ms(text):
    return float(str(text).replace("ms", ""))


def pct(text):
    return float(str(text).replace("%", ""))


if not sweep.empty:
    sweep["delay_ms"] = sweep["netem_delay"].map(ms)
    sweep["loss_pct"] = sweep["netem_loss"].map(pct)
    sweep = sweep.sort_values(["delay_ms", "loss_pct"])
    fig, axes = plt.subplots(1, 3, figsize=(10.2, 3.2), squeeze=False)
    for (delay, g), color, marker in zip(sweep.groupby("delay_ms"), (BLUE, ORANGE), ("o", "s")):
        for ax, m, label in zip(axes[0], ["L1_p50_ms", "L1_p95_ms", "L1_over_180ms_percent"],
                                ["L1 p50 [ms]", "L1 p95 [ms]", "messages > 180 ms late [%]"]):
            if m + "_mean" not in g:
                continue
            ax.errorbar(g["loss_pct"], g[m + "_mean"], yerr=g[m + "_ci95"].fillna(0), color=color, marker=marker,
                        linewidth=2, capsize=3, markersize=5, markeredgecolor="white", label="delay %d ms" % delay)
            ax.set_xlabel("packet loss [%]")
            ax.set_ylabel(label)
            ax.set_xticks([0, 1, 3])
    for ax in axes[0]:
        ax.set_ylim(bottom=0)                            # after all lines, so the top still autoscales
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=2, fontsize=8)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    fig.savefig(os.path.join(outDir, "fig_sweep.png"), dpi=200)
    plt.close(fig)
    print("saved fig_sweep.png")
    lines = ["%d & %g & %s & %s & %s & %s & %s & %s & %s \\\\" % (
        r["delay_ms"], r["loss_pct"], count(r), pm(r, "L1_p50_ms"), pm(r, "L1_p95_ms"), pm(r, "L1_p99_ms"),
        pm(r, "L1_over_180ms_percent", 2), pm(r, "E2E_p95_ms"), pm(r, "pdr_percent", 2))
        for _, r in sweep.iterrows()]
    table("table_sweep.tex",
          "Delay [ms] & Loss [\\%] & Msgs/run & L1 p50 & L1 p95 & L1 p99 & $>$180 ms [\\%] & E2E p95 & PDR [\\%]",
          "rrrrrrrrr", lines, "")

# ---------------------------------------------------------------- extension B: adaptive reporting
if not adaptive.empty and "power_reduction_percent_mean" in adaptive:
    adaptive = adaptive.sort_values("deadband_w")
    base = adaptive[adaptive["deadband_w"] == 0]
    baseKbps = base["wire_kbps_mean"].iloc[0] if not base.empty and "wire_kbps_mean" in base else float("nan")
    adaptive["traffic_saved_percent"] = 100.0 * (1 - adaptive["wire_kbps_mean"] / baseKbps) \
        if "wire_kbps_mean" in adaptive else float("nan")
    fig, axes = plt.subplots(1, 2, figsize=(8.6, 3.2), squeeze=False)
    ax = axes[0][0]
    ax.errorbar(adaptive["deadband_w"], adaptive["power_reduction_percent_mean"],
                yerr=adaptive["power_reduction_percent_ci95"].fillna(0), color=BLUE, marker="o", linewidth=2,
                capsize=3, markersize=5, markeredgecolor="white", label="power messages saved [%]")
    if "traffic_saved_percent" in adaptive:
        ax.plot(adaptive["deadband_w"], adaptive["traffic_saved_percent"], color=AQUA, marker="s", linewidth=2,
                linestyle="--", markersize=5, markeredgecolor="white", label="all traffic saved [%]")
    ax.set_xticks(adaptive["deadband_w"].tolist())
    ax.set_xlabel("dead-band [W]")
    ax.set_ylabel("reduction [%]")
    ax.set_ylim(bottom=0)
    ax.legend(fontsize=7, loc="lower right")
    ax = axes[0][1]
    ax.errorbar(adaptive["power_reduction_percent_mean"], adaptive["power_mae_w_mean"],
                xerr=adaptive["power_reduction_percent_ci95"].fillna(0), yerr=adaptive["power_mae_w_ci95"].fillna(0),
                color=ORANGE, marker="o", linewidth=2, capsize=3, markersize=5, markeredgecolor="white")
    for _, r in adaptive.iterrows():
        ax.annotate("%g W" % r["deadband_w"], (r["power_reduction_percent_mean"], r["power_mae_w_mean"]),
                    xytext=(5, 4), textcoords="offset points", fontsize=7, color=INK)
    ax.set_xlabel("power messages saved [%]")
    ax.set_ylabel("reconstruction error MAE [W]")
    ax.set_ylim(bottom=0)
    fig.tight_layout()
    fig.savefig(os.path.join(outDir, "fig_adaptive.png"), dpi=200)
    plt.close(fig)
    print("saved fig_adaptive.png")
    lines = ["%g & %s & %s & %s & %s & %s & %s \\\\" % (
        r["deadband_w"], pm(r, "power_sent", 0), pm(r, "power_reduction_percent"), pm(r, "wire_kbps"),
        ("%.1f" % r["traffic_saved_percent"]) if not pd.isna(r.get("traffic_saved_percent", float("nan"))) else "--",
        pm(r, "power_mae_w", 2), pm(r, "power_mae_percent", 2))
        for _, r in adaptive.iterrows()]
    table("table_adaptive.tex",
          "Dead-band [W] & Power msgs sent/run & Power msgs saved [\\%] & Traffic [kbps] & Traffic saved [\\%] & MAE [W] & MAE [\\%]",
          "rrrrrrr", lines, "")

coreRuns = runs[runs["study"] == "core"]
with open(os.path.join(outDir, "numbers.tex"), "w") as f:
    f.write("% generated by analysis/summarize.py - do not edit\n")
    f.write("\\newcommand{\\NumCoreRuns}{%d}\n" % len(coreRuns))
    f.write("\\newcommand{\\NumCoreConditions}{%d}\n" % len(core))
    f.write("\\newcommand{\\NumTlsRuns}{%d}\n" % len(tlsRuns))
    mainRuns = runs[runs["study"].isin(["core", "tls"])]
    extRuns = runs[runs["study"].isin(["sweep", "adaptive"])]
    f.write("\\newcommand{\\NumMessages}{%d}\n" % int(mainRuns["n_unique"].sum()))
    f.write("\\newcommand{\\NumDuplicates}{%d}\n" % int(mainRuns["n_duplicates"].sum()))
    f.write("\\newcommand{\\MinPdr}{%.2f}\n" % mainRuns["pdr_percent"].min())
    # extensions B and C
    f.write("\\newcommand{\\NumExtRuns}{%d}\n" % len(extRuns))
    f.write("\\newcommand{\\NumExtMessages}{%d}\n" % int(extRuns["n_unique"].sum()))
    if len(extRuns):
        lo, hi = extRuns["pdr_percent"].min(), extRuns["pdr_percent"].max()
        f.write("\\newcommand{\\ExtPdr}{%s}\n" % ("%.2f" % lo if round(lo, 2) == round(hi, 2) else "%.2f--%.2f" % (lo, hi)))
        f.write("\\newcommand{\\ExtDuplicates}{%d}\n" % int(extRuns["n_duplicates"].sum()))
    words = {0: "Zero", 2: "Two", 5: "Five", 10: "Ten", 20: "Twenty"}
    for _, r in adaptive.iterrows():
        w = words.get(int(r["deadband_w"]))
        if w and not pd.isna(r.get("power_reduction_percent_mean", float("nan"))):
            f.write("\\newcommand{\\Saved%s}{%.0f}\n" % (w, r["power_reduction_percent_mean"]))
            f.write("\\newcommand{\\Mae%s}{%.1f}\n" % (w, r["power_mae_w_mean"]))
            f.write("\\newcommand{\\MaePct%s}{%.1f}\n" % (w, r["power_mae_percent_mean"]))
            if not pd.isna(r.get("traffic_saved_percent", float("nan"))):
                f.write("\\newcommand{\\Traffic%s}{%.0f}\n" % (w, r["traffic_saved_percent"]))
    for _, r in sweep.iterrows():
        name = "%sD%sL%s" % ("Sweep", {5: "Five", 30: "Thirty"}.get(int(r["delay_ms"]), "X"),
                             {0: "Zero", 1: "One", 3: "Three"}.get(int(r["loss_pct"]), "X"))
        for col, suffix in [("L1_p50_ms", "Pfifty"), ("L1_p95_ms", "Pninetyfive"), ("L1_over_180ms_percent", "Late")]:
            if col + "_mean" in r and not pd.isna(r[col + "_mean"]):
                f.write("\\newcommand{\\%s%s}{%.1f}\n" % (name, suffix, r[col + "_mean"]))
    # ranges over the core runs, used in the text of the report
    for col, name, digits in [("state_percent", "StatePercent", 1), ("L1_p50_state_ms", "StateLOneMedian", 0),
                              ("L1_p95_without_state_ms", "LOnePNinetyFiveNoState", 0), ("L1_p95_ms", "LOnePNinetyFive", 0)]:
        if col in coreRuns.columns and coreRuns[col].notna().any():
            f.write("\\newcommand{\\%s}{%.*f--%.*f}\n" % (name, digits, coreRuns[col].min(), digits, coreRuns[col].max()))
    lo, hi = cond["runs"].min(), cond["runs"].max()
    f.write("\\newcommand{\\RepsPerCondition}{%s}\n" % (str(lo) if lo == hi else "%d--%d" % (lo, hi)))

print()
print("runs: %d core, %d tls, %d sweep, %d adaptive -> %s" % (
    len(coreRuns), len(tlsRuns), (runs["study"] == "sweep").sum(), (runs["study"] == "adaptive").sum(),
    os.path.join(logsDir, "summary_runs.csv")))
show = [c for c in KEYS + ["runs", "E2E_p50_ms_mean", "E2E_p95_ms_mean", "pdr_percent_mean",
                           "throughput_msg_s_mean", "wire_bytes_per_msg_mean", "cpu_mosquitto_percent_mean"]
        if c in cond.columns]
pd.set_option("display.width", 220)
print(cond[show].round(2).to_string(index=False))
