#!/usr/bin/env python3
"""
CPU sampler for containers (broker CPU observations).

    python scripts/cpu_sample.py --out logs/<RUN_ID>/cpu.csv dc_mosquitto dc_bridge dc_influxdb

Runs on the host until it receives SIGTERM/SIGINT (or --duration seconds) and
writes one row per container and sample:

    t_ns, container, cpu_s, rss_kb, source

cpu_s is the CUMULATIVE CPU time (user + system, seconds) used by the container
so far, so the average load between two samples is
    100 * (cpu_s2 - cpu_s1) / (t2 - t1)      [% of one CPU core].
Source of the counter, in this order:
    cgroup2 : /sys/fs/cgroup/<container cgroup>/cpu.stat   (all processes of the container)
    cgroup1 : /sys/fs/cgroup/cpu,cpuacct/<...>/cpuacct.usage
    proc    : /proc/<pid>/stat of the container's main process and its children
No root rights are needed. Only the Python standard library is used.
"""
import argparse
import os
import signal
import subprocess
import sys
import time

TICK = os.sysconf("SC_CLK_TCK")
stop = False


def on_signal(signum, frame):
    global stop
    stop = True


def main_pid(container):
    out = subprocess.run(["docker", "inspect", "-f", "{{.State.Pid}}", container],
                         capture_output=True, text=True)
    pid = out.stdout.strip()
    return int(pid) if out.returncode == 0 and pid.isdigit() and int(pid) > 0 else None


def cgroup_file(pid):
    """Return (kind, path) of a readable cumulative CPU counter for the cgroup of pid."""
    try:
        lines = open(f"/proc/{pid}/cgroup").read().splitlines()
    except OSError:
        return None
    for line in lines:
        _, controllers, path = line.split(":", 2)
        if controllers == "":                                   # cgroup v2
            candidate = os.path.join("/sys/fs/cgroup", path.lstrip("/"), "cpu.stat")
            if path not in ("", "/") and os.access(candidate, os.R_OK):
                return ("cgroup2", candidate)
        elif "cpuacct" in controllers.split(","):               # cgroup v1
            for mount in ("cpu,cpuacct", "cpuacct,cpu", "cpuacct"):
                candidate = os.path.join("/sys/fs/cgroup", mount, path.lstrip("/"), "cpuacct.usage")
                if path not in ("", "/") and os.access(candidate, os.R_OK):
                    return ("cgroup1", candidate)
    return None


def proc_cpu(pid):
    """utime + stime of one process in seconds (includes all its threads)."""
    with open(f"/proc/{pid}/stat") as handle:
        fields = handle.read().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / TICK, int(fields[1])   # cpu seconds, parent pid


def proc_tree_cpu(root):
    """CPU seconds of root and all its descendants that are alive now."""
    parents, cpu = {}, {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            seconds, ppid = proc_cpu(int(name))
        except (OSError, IndexError, ValueError):
            continue
        parents[int(name)] = ppid
        cpu[int(name)] = seconds
    total = 0.0
    for pid in cpu:
        walk = pid
        while walk in parents and walk != root and walk > 1:
            walk = parents[walk]
        if walk == root:
            total += cpu[pid]
    return total


def rss_kb(pid):
    try:
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return ""


def read_cpu(pid, source):
    if source and source[0] == "cgroup2":
        for line in open(source[1]):
            if line.startswith("usage_usec"):
                return int(line.split()[1]) / 1e6
    if source and source[0] == "cgroup1":
        return int(open(source[1]).read()) / 1e9
    return proc_tree_cpu(pid)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("containers", nargs="+")
    parser.add_argument("--out", required=True)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--duration", type=float, default=0.0, help="stop after N seconds (0 = until SIGTERM)")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    targets = {}
    for name in args.containers:
        pid = main_pid(name)
        if pid is None:
            print(f"cpu_sample: container {name} is not running, skipped", file=sys.stderr)
            continue
        targets[name] = (pid, cgroup_file(pid))
    if not targets:
        sys.exit("cpu_sample: nothing to sample")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    started = time.monotonic()
    next_tick = started
    with open(args.out, "w", buffering=1) as out:
        out.write("t_ns,container,cpu_s,rss_kb,source\n")
        while not stop:
            for name, (pid, source) in targets.items():
                try:
                    cpu = read_cpu(pid, source)
                except (OSError, ValueError):
                    continue                                    # container went away
                kind = source[0] if source else "proc"
                out.write(f"{time.time_ns()},{name},{cpu:.6f},{rss_kb(pid)},{kind}\n")
            if args.duration and time.monotonic() - started >= args.duration:
                break
            next_tick += args.interval
            while not stop and time.monotonic() < next_tick:
                time.sleep(min(0.1, max(0.0, next_tick - time.monotonic())))


if __name__ == "__main__":
    main()
