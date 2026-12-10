"""Shared helpers for kpi.py / plot.py / traffic.py."""
import os, sys
import pandas as pd

# accepted column names -> standard name
ALIASES = {
    "device_id": ["device_id", "deviceid", "device"],
    "seq": ["seq", "sequence"],
    "t_pub": ["t_pub", "tpub"],
    "t_sub": ["t_sub", "tsub"],
    "t_db_ack": ["t_db_ack", "tdback", "t_db", "t_ack"],
}


def loadRuns(path, splitGap=20.0):
    """Read a bridge log (logs/messages_<run>.csv, or a folder containing one).
    If the file mixes several runs (old logs/messages.csv), split it wherever no message
    arrived for more than splitGap seconds (0 = do not split).
    Returns ([(runId, dataframe), ...], outDir)."""
    if os.path.isdir(path):
        files = sorted(f for f in os.listdir(path) if f.startswith("messages") and f.endswith(".csv"))
        if not files:
            sys.exit("ERROR: no messages*.csv in " + path)
        path = os.path.join(path, files[-1])
    outDir = os.path.dirname(os.path.abspath(path))
    stem = os.path.basename(path)[:-4]
    baseId = stem[len("messages_"):] if stem.startswith("messages_") else stem

    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    df = df.loc[:, ~df.columns.duplicated()]
    rename = {}
    for std, names in ALIASES.items():
        for n in names:
            if n in df.columns:
                rename[n] = std
                break
    df = df.rename(columns=rename)
    missing = [c for c in ["device_id", "seq", "t_pub", "t_sub"] if c not in df.columns]
    if missing:
        sys.exit("ERROR: " + path + " is missing columns " + str(missing) +
                 "\nFound: " + str(list(df.columns)) + "\nAdd names to ALIASES in common.py")
    if "t_db_ack" not in df.columns:
        df["t_db_ack"] = float("nan")
    for c in ["seq", "t_pub", "t_sub", "t_db_ack"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["seq", "t_pub", "t_sub"]).sort_values("t_sub").reset_index(drop=True)

    if splitGap and splitGap > 0 and len(df) > 0:
        part = (df["t_sub"].diff() > splitGap * 1e9).cumsum()
    else:
        part = pd.Series(0, index=df.index)
    runs = []
    nParts = part.max() + 1 if len(df) else 0
    for k in range(nParts):
        runId = baseId if nParts == 1 else baseId + "_r" + str(k + 1)
        runs.append((runId, df[part == k].copy()))
    return runs, outDir


def window(df, settle=0.0, duration=None):
    """Keep messages published between t0+settle and t0+settle+duration (t0 = first publish)."""
    t0 = df["t_pub"].min()
    start = t0 + settle * 1e9
    out = df[df["t_pub"] >= start]
    if duration:
        out = out[out["t_pub"] < start + duration * 1e9]
    return out.copy()


# ---------------------------------------------------------------------------
# Runs with a manifest (scripts/run_experiment.sh): absolute measured window,
# sender-confirmed PDR, wire bytes inside the window, broker CPU.
# ---------------------------------------------------------------------------
import glob, json, subprocess

# two-sided 95 % Student t quantiles for n-1 = 1..9 degrees of freedom
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262}


def ci95(values):
    """Half width of the 95 % confidence interval of the mean (NaN for fewer than 2 values)."""
    s = pd.Series(values, dtype="float64").dropna()
    n = len(s)
    if n < 2:
        return float("nan")
    return T95.get(n - 1, 1.96) * s.std(ddof=1) / n ** 0.5


def loadManifest(path):
    """path = logs/<run>/manifest.json or logs/<run>. Returns (manifest dict, run dir, logs dir)."""
    if os.path.isdir(path):
        path = os.path.join(path, "manifest.json")
    with open(path) as f:
        man = json.load(f)
    runDir = os.path.dirname(os.path.abspath(path))
    return man, runDir, os.path.dirname(runDir)


def absWindow(df, startNs, endNs):
    """Keep messages PUBLISHED inside [startNs, endNs)."""
    return df[(df["t_pub"] >= startNs) & (df["t_pub"] < endNs)].copy()


def loadSent(runDir):
    """Publisher-side logs (logs/<run>/sent/<device>.csv): one row per publish call."""
    files = sorted(glob.glob(os.path.join(runDir, "sent", "*.csv")))
    if not files:
        return None
    sent = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    return sent.drop_duplicates(subset=["device_id", "seq"])


def wireBytes(pcap, startNs=None, endNs=None):
    """Sum of frame.len / tcp.len of the frames in the pcap (optionally inside the window).
    Counting rule: ALL captured frames (capture filter in capture_filter.txt), both directions,
    including Ethernet/IP/TCP headers, TLS records and ACKs."""
    cmd = ["tshark", "-r", pcap, "-T", "fields", "-e", "frame.len", "-e", "tcp.len"]
    if startNs is not None:
        cmd += ["-Y", "frame.time_epoch >= %.6f && frame.time_epoch < %.6f" % (startNs / 1e9, endNs / 1e9)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    wire, payload, packets = 0, 0, 0
    for line in out.splitlines():
        cols = line.split("\t")
        if not cols[0]:
            continue
        wire += int(cols[0])
        payload += int(cols[1]) if len(cols) > 1 and cols[1] else 0
        packets += 1
    return wire, payload, packets


def cpuPercent(runDir, startNs, endNs):
    """Average CPU load per container inside the window, in % of one core
    (from logs/<run>/cpu.csv written by scripts/cpu_sample.py). Returns {container: (percent, cpu seconds)}."""
    path = os.path.join(runDir, "cpu.csv")
    if not os.path.exists(path):
        return {}
    cpu = pd.read_csv(path)
    cpu = cpu[(cpu["t_ns"] >= startNs) & (cpu["t_ns"] <= endNs)]
    res = {}
    for name, g in cpu.groupby("container"):
        g = g.sort_values("t_ns")
        if len(g) < 2:
            continue
        dt = (g["t_ns"].iloc[-1] - g["t_ns"].iloc[0]) / 1e9
        used = g["cpu_s"].iloc[-1] - g["cpu_s"].iloc[0]
        if dt > 0:
            res[name] = (100.0 * used / dt, used)
    return res


def runKpis(manifestPath, withTraffic=True):
    """All KPIs of one run with a manifest. Returns a dict (one row of the summary)."""
    man, runDir, logsDir = loadManifest(manifestPath)
    runId = man["run_id"]
    startNs, endNs = int(man["t_start_ns"]), int(man["t_end_ns"])
    duration = (endNs - startNs) / 1e9

    runs, _ = loadRuns(os.path.join(logsDir, "messages_" + runId + ".csv"), 0)
    full = runs[0][1] if runs else pd.DataFrame(columns=["device_id", "seq", "t_pub", "t_sub", "t_db_ack"])
    df = absWindow(full, startNs, endNs)
    nReceived = len(df)
    # QoS 1 duplicates = same (device_id, seq) more than once (one seq counter per device)
    uniq = df.drop_duplicates(subset=["device_id", "seq"], keep="first").copy()
    nUnique = len(uniq)
    uniq["L1"] = (uniq["t_sub"] - uniq["t_pub"]) / 1e6
    uniq["L2"] = (uniq["t_db_ack"] - uniq["t_sub"]) / 1e6
    uniq["E2E"] = (uniq["t_db_ack"] - uniq["t_pub"]) / 1e6

    sent = loadSent(runDir)
    if sent is not None:
        sentWin = absWindow(sent, startNs, endNs)
        nSent = len(sentWin)
        got = sentWin.merge(uniq[["device_id", "seq"]], on=["device_id", "seq"], how="inner")
        nDelivered = len(got)
        sentSource = "publisher sent log"
        nRefused = int((sentWin["rc"] != 0).sum()) if "rc" in sentWin else 0
    else:
        g = uniq.groupby("device_id")["seq"]
        nSent = int((g.max() - g.min() + 1).sum()) if nUnique else 0
        nDelivered = nUnique
        sentSource = "estimated from seq range"
        nRefused = 0
    pdr = 100.0 * nDelivered / nSent if nSent else float("nan")

    def q(col, p):
        return round(uniq[col].quantile(p), 2) if uniq[col].notna().any() else float("nan")

    row = {
        "run_id": runId, "study": man.get("study", ""), "publishers": man.get("publishers"),
        "qos": man.get("qos"), "load": man.get("load"), "seed": man.get("run_seed"), "tls": man.get("tls", 0),
        # impairment and reporting mode (older manifests: project defaults)
        "netem_delay": man.get("netem_delay", "20ms"), "netem_jitter": man.get("netem_jitter", "5ms"),
        "netem_loss": man.get("netem_loss", "1%"), "deadband_w": man.get("deadband_w", 0),
        "duration_s": duration, "devices_seen": uniq["device_id"].nunique(),
        "n_sent": nSent, "sent_source": sentSource, "n_refused_by_client": nRefused,
        "n_received": nReceived, "n_unique": nUnique, "n_duplicates": nReceived - nUnique,
        "n_dup_flag": int(df["mqtt_dup"].sum()) if "mqtt_dup" in df else 0,
        "pdr_percent": round(pdr, 3),
        "offered_msg_s": round(nSent / duration, 2), "throughput_msg_s": round(nUnique / duration, 2),
        "n_db_acked": int(uniq["E2E"].notna().sum()),
        "L1_p50_ms": q("L1", 0.50), "L1_p95_ms": q("L1", 0.95),
        "L2_p50_ms": q("L2", 0.50), "L2_p95_ms": q("L2", 0.95),
        "E2E_p50_ms": q("E2E", 0.50), "E2E_p95_ms": q("E2E", 0.95),
        "E2E_mean_ms": round(uniq["E2E"].mean(), 2) if nUnique else float("nan"),
    }

    # Tail of L1: TCP retransmissions after a netem drop show up as messages that are
    # roughly one retransmission timeout (>= 200 ms in Linux) late.
    if nUnique:
        row["L1_p99_ms"] = q("L1", 0.99)
        row["L1_over_180ms_percent"] = round(100.0 * (uniq["L1"] > 180).mean(), 3)
        slow = uniq.loc[uniq["L1"] > 60, "L1"]
        row["L1_slow_median_ms"] = round(slow.median(), 1) if len(slow) else float("nan")
        # thermostat state messages: sent right after a temperature message on the same connection
        state = uniq["topic"].astype(str).str.endswith("/state") if "topic" in uniq else None
        if state is not None and state.any():
            row["state_percent"] = round(100.0 * state.mean(), 2)
            row["L1_p50_state_ms"] = round(uniq.loc[state, "L1"].median(), 2)
            row["L1_p95_without_state_ms"] = round(uniq.loc[~state, "L1"].quantile(0.95), 2)
        # bursty load: L1 p95 inside / outside the bursts (bursts = first 10 s of every wall-clock minute)
        if man.get("load") == "bursty":
            inBurst = (uniq["t_pub"] / 1e9) % 60 < 10
            row["L1_p95_burst_ms"] = round(uniq.loc[inBurst, "L1"].quantile(0.95), 2)
            row["L1_p95_between_ms"] = round(uniq.loc[~inBurst, "L1"].quantile(0.95), 2)
        # bridge write batches: rows that share one t_db_ack were written in one request
        acked = uniq[uniq["t_db_ack"].notna()]
        if len(acked):
            sizes = acked.groupby("t_db_ack").size()
            row["batch_mean"] = round(sizes.mean(), 3)
            row["batch_single_percent"] = round(100.0 * (sizes == 1).mean(), 2)

    for name, (percent, used) in cpuPercent(runDir, startNs, endNs).items():
        short = name.replace("dc_", "")
        row["cpu_" + short + "_percent"] = round(percent, 3)
        if short == "mosquitto" and nUnique:
            row["cpu_mosquitto_ms_per_msg"] = round(1000.0 * used / nUnique, 4)

    pcap = os.path.join(runDir, "capture.pcap")
    if withTraffic and os.path.exists(pcap) and nUnique:
        try:
            wire, payload, packets = wireBytes(pcap, startNs, endNs)
            row.update({"packets": packets, "wire_bytes": wire, "tcp_payload_bytes": payload,
                        "wire_bytes_per_msg": round(wire / nUnique, 1),
                        # all captured traffic (both directions, both legs) in kbit/s
                        "wire_kbps": round(wire * 8 / duration / 1000.0, 2),
                        "tcp_payload_bytes_per_msg": round(payload / nUnique, 1)})
        except (OSError, subprocess.CalledProcessError) as exc:
            print("WARNING: no traffic statistics for", runId, "-", exc)
    row.update(adaptiveKpis(runDir, full, startNs, endNs))
    return row


def adaptiveKpis(runDir, full, startNs, endNs):
    """Extension B: traffic reduction and reconstruction error of the power series.

    Uses logs/<run>/sent/samples/<device>.csv, written by every power meter: one row per
    GENERATED sample (device_id, sample, t_gen, value, sent). The subscriber reconstructs the
    power series by holding the last RECEIVED value (zero-order hold); the error of a sample is
    |true value - held value|. MAE = mean error over the power samples generated in the window.
    """
    files = sorted(glob.glob(os.path.join(runDir, "sent", "samples", "*.csv")))
    if not files:
        return {}
    samples = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    win = samples[(samples["t_gen"] >= startNs) & (samples["t_gen"] < endNs)].copy()
    if win.empty:
        return {}

    received = full[full["topic"].astype(str).str.endswith("/power")].copy()
    received = received.drop_duplicates(subset=["device_id", "seq"])
    received["held"] = pd.to_numeric(received["value"], errors="coerce")
    received = received.dropna(subset=["held"]).sort_values("t_pub")

    win = win.sort_values("t_gen")
    # last value received with t_pub <= t_gen + 50 ms (t_pub is taken a fraction of a ms after t_gen)
    win["t_key"] = win["t_gen"] + 50_000_000
    merged = pd.merge_asof(win, received[["device_id", "t_pub", "held"]].rename(columns={"t_pub": "t_key"}),
                           on="t_key", by="device_id", direction="backward")
    known = merged.dropna(subset=["held"])
    err = (known["value"] - known["held"]).abs()

    generated, sent = len(win), int(win["sent"].sum())
    return {
        "power_generated": generated,
        "power_sent": sent,
        "power_reduction_percent": round(100.0 * (1 - sent / generated), 2),
        "power_mae_w": round(err.mean(), 3) if len(err) else float("nan"),
        "power_mae_percent": round(100.0 * err.mean() / known["value"].mean(), 3) if len(err) else float("nan"),
        "power_max_error_w": round(err.max(), 2) if len(err) else float("nan"),
    }
