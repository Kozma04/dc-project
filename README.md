# Smart-Home Energy Monitoring over MQTT: QoS, Latency Budget and TLS Cost

Group project (Data Communications), Project 1. Authors: Costin-Cosmin Dumitru, Delia Ana-Maria Neagu, Dana-Teodora Orfescu.

This README describes the whole setup from a clean Linux Mint machine to a finished measured run: what to install, in which order, what to run, and where to find every result.

## Reproduce the main result with one command

After the one-time setup (sections 3 to 5):

```bash
scripts/run_matrix.sh all
```

This runs all 135 measured runs in randomized order: 60 core runs (10/50/100 publishers x QoS 0/1 x steady/bursty x 5 seeds), 20 TLS runs (extension A), 25 adaptive-reporting runs (extension B) and 30 impairment-sweep runs (extension C), about 8.5 hours. The report's runs were made as `scripts/run_matrix.sh core && scripts/run_matrix.sh tls` (80 runs, one session) and `scripts/run_matrix.sh extensions` (55 runs, one later session). It then writes all result tables and figures: `logs/summary_conditions.csv` (mean and 95 % confidence interval per condition) and `report/generated/` (the tables and figures of the report).

## 1. What the project does

Simulated smart-home devices publish telemetry over MQTT. A bridge forwards it into a time-series database, and a dashboard shows it live. The experiments measure how the number of publishers, the MQTT QoS and bursty load affect latency, delivery and throughput, and later what TLS costs.

Data path:

```
Python/paho-mqtt publishers (Docker)  ->  Eclipse Mosquitto  ->  Python bridge  ->  InfluxDB 2.x  ->  Grafana
        (power / thermostat / ambient)         (broker)        (subscriber +        (bucket           (dashboards)
                                                                per-message CSV)     "energy")
```

* Topic pattern: `home/<room>/<device>/<metric>`
* Payload: JSON with `device_id`, `seq`, `t_pub` (nanoseconds since Unix epoch) and `value`
* Stored measurements: `power`, `temperature`, `humidity`, tagged with `device_id` and `room`, numeric field `value`
* Network impairment (20 ms delay, 5 ms jitter, 1 % loss) is applied on the publisher side only. The path broker to InfluxDB is not impaired.
* All timestamps come from the host clock (publishers, bridge and broker run on the same machine).

## 2. Repository layout

```
dc-project/
├── docker-compose.yml          infrastructure: mosquitto, influxdb, grafana, bridge (+ 3 demo publishers)
├── compose.workload.yml        10 workload publishers (workload_*): 4 power, 3 thermostat, 3 ambient
├── compose.workload.n50.yml    50 publishers: 20 / 15 / 15
├── compose.workload.n100.yml   100 publishers: 40 / 30 / 30
├── compose.run.yml             gives the bridge a RUN_ID (one CSV per run)
├── compose.tls.yml             TLS runs: broker listener 8883 with certificates, bridge over TLS
├── .env                        INFLUXDB_TOKEN (not in git, you create it)
├── bridge/                     bridge.py + Dockerfile: MQTT -> InfluxDB + per-message CSV log
├── publishers/                 publisher.py, generate_compose.py, Dockerfile (paho-mqtt, iproute2 for tc)
├── mosquitto/                  mosquitto.conf, mosquitto.tls.conf, certs/ (created by scripts/gen_certs.sh)
├── grafana/                    provisioned data source and dashboards (overview, drill-down, KPIs)
├── scripts/
│   ├── run_matrix.sh           the whole experiment matrix in randomized order + all tables and plots
│   ├── run_experiment.sh       one complete measured run (any scale, QoS, load, seed, TLS on/off)
│   ├── run_midterm.sh          the midterm run (10 devices), calls run_experiment.sh
│   ├── netem.sh                apply | status | disable  network impairment on the publisher containers
│   ├── capture.sh              start | stop  tcpdump on the docker bridge
│   ├── cpu_sample.py           CPU time of broker, bridge and InfluxDB containers, once per second
│   ├── gen_certs.sh            local CA + broker certificate for TLS
│   ├── matrix_plan.py          run order of the matrix (order seed 909)
│   └── manifest.py             reads and writes logs/<RUN_ID>/manifest.json
├── analysis/                   common.py, kpi.py, plot.py, traffic.py, summarize.py, requirements.txt
├── report/                     report.tex (documentation), figures/, generated/ (tables and plots from summarize.py)
├── logs/                       all run outputs (see section 8)
├── start.sh                    starts the demo stack and prints live MQTT messages
├── start_experiment.sh         starts infrastructure + the 10 workload_* publishers
├── activate_conda_env.sh       conda activate dc_project
└── screenshots/
```

## 3. Install, in this order

Everything below is for Linux Mint (Ubuntu based). Run it in a terminal.

### 3.1 System packages

```bash
sudo apt update
sudo apt install -y git wget curl ca-certificates unzip openssl \
  tcpdump tshark iproute2
```

When the installer asks "Should non-superusers be able to capture packets?" answer Yes.

### 3.2 Docker and Docker Compose

```bash
sudo apt install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
```

If `docker-compose-v2` is not found (older Mint 21), install Docker from the official repository instead: https://docs.docker.com/engine/install/ubuntu/ (use the Ubuntu codename from `/etc/os-release`, not the Mint codename) and install `docker-ce` plus `docker-compose-plugin`.

### 3.3 Let your user run Docker without sudo

```bash
sudo usermod -aG docker $USER
newgrp docker          # applies it to this terminal; a full logout/login applies it everywhere
docker ps              # must work without an error (an empty table is fine)
docker compose version
```

### 3.4 Anaconda

```bash
cd ~/Downloads
wget https://repo.anaconda.com/archive/Anaconda3-2024.10-1-Linux-x86_64.sh
bash Anaconda3-2024.10-1-Linux-x86_64.sh
```

Press Enter to scroll the license, type `yes`, accept the default location, and answer `yes` to "initialize conda". Close the terminal and open a new one, then check `conda --version`. If conda is not found: `~/anaconda3/bin/conda init bash && source ~/.bashrc`.

Optional: `conda config --set auto_activate_base false`.

### 3.5 Get the code

```bash
mkdir -p ~/Desktop/Dc_project && cd ~/Desktop/Dc_project
git clone https://github.com/Kozma04/dc-project.git
cd dc-project
chmod 755 scripts/*.sh scripts/*.py start.sh start_experiment.sh
```

To update later: `git pull` (if you have local changes, `git stash` first, then `git stash pop`).

### 3.6 Python environment (for the analysis scripts only)

The publishers and the bridge run inside Docker and install their own Python packages. On the host you only need pandas, numpy and matplotlib for the analysis.

```bash
conda create -n dc_project python=3.12 -y
conda activate dc_project
pip install -r analysis/requirements.txt
python -c "import pandas, matplotlib; print('ok')"
```

Without conda, a virtual environment in the repository works the same way; the run scripts find `.venv` by themselves:

```bash
sudo apt install -y python3-venv python3-pip
python3 -m venv .venv
.venv/bin/pip install -r analysis/requirements.txt
```

With conda, use `source activate_conda_env.sh` (or `conda activate dc_project`) in every new terminal before running the analysis or `scripts/run_midterm.sh`. The prompt must start with `(dc_project)`.

## 4. Configuration: the .env file

`docker-compose.yml` starts InfluxDB with a fixed admin token (`DOCKER_INFLUXDB_INIT_ADMIN_TOKEN`), organization `dc_project` and bucket `energy`. The bridge reads the token from an `.env` file in the repo root, so `.env` has to contain exactly the same value.

Create it without typing or showing the token:

```bash
cd ~/Desktop/Dc_project/dc-project
TOKEN=$(grep 'DOCKER_INFLUXDB_INIT_ADMIN_TOKEN' docker-compose.yml | head -1 | sed 's/.*ADMIN_TOKEN:[[:space:]]*//' | tr -d '"\r ')
echo "INFLUXDB_TOKEN=$TOKEN" > .env
grep -c INFLUXDB_TOKEN .env          # must print 1
```

Rules:

* Never commit `.env` to git.
* InfluxDB applies the token only when its data volume is created for the first time. If it was started before with another token, reset it once: `docker compose down -v` (this deletes the InfluxDB and Grafana data).
* Do not paste tokens or passwords into chats or tickets. The compose file contains development credentials (InfluxDB and Grafana users); treat the repository as internal.

## 5. Pre-flight check

Run this before every session, from the repo root, with `(dc_project)` active:

```bash
docker ps                                                  # no permission error
python -c "import pandas, matplotlib; print('ok')"
which tcpdump tshark curl openssl                          # all print a path
ls scripts/run_matrix.sh scripts/run_experiment.sh scripts/capture.sh scripts/netem.sh compose.run.yml
grep -c INFLUXDB_TOKEN .env                                # prints 1
```

## 6. Running things

### 6.1 Quick look: the demo stack

```bash
docker compose up -d --build
docker compose ps                         # all services "running"
docker compose logs bridge --tail 20      # "Bridge subscribed to home/#"
docker exec -it dc_mosquitto mosquitto_sub -h localhost -p 1883 -t 'home/#' -v     # live MQTT messages, Ctrl+C to leave
docker compose down                       # stop (add -v to also delete the data volumes)
```

This starts the infrastructure and the three demo publishers (`publisher_power`, `publisher_thermostat`, `publisher_ambient`). The measured runs remove the demo publishers first, because they use the same MQTT client ids as the workload publishers.

### 6.2 One measured run

```bash
conda activate dc_project
cd ~/Desktop/Dc_project/dc-project
scripts/run_experiment.sh                                             # 10 publishers, QoS 0, steady, seed 101
N=50  PUBLISH_QOS=1 LOAD_MODE=bursty RUN_SEED=202 scripts/run_experiment.sh
N=100 PUBLISH_QOS=1 TLS=1 STUDY=tls scripts/run_experiment.sh         # with TLS
scripts/run_midterm.sh                                                # the midterm run (10 s settling)
```

| Variable | Values | Default |
|---|---|---|
| `N` | 10, 50, 100 publishers | 10 |
| `PUBLISH_QOS` | 0, 1 | 0 |
| `LOAD_MODE` | steady, bursty (5x rate for 10 s every 60 s) | steady |
| `RUN_SEED` | run seed S; each publisher uses S + its device index | 101 |
| `TLS` | 0, 1 (publishers and bridge use TLS 1.3 on port 8883) | 0 |
| `STUDY` | label stored in the manifest (`core`, `tls`, `sweep`, `adaptive`, `demo`) | core |
| `NETEM_DELAY` / `NETEM_JITTER` / `NETEM_LOSS` | netem impairment of the publishers (extension C) | 20ms / 5ms / 1% |
| `REPORT_MODE` | always, deadband: power meters send only when the value changed by >= `DEADBAND_W` (extension B) | always |
| `DEADBAND_W` | dead-band in watts | 0 |
| `SETTLE` / `DURATION` | seconds discarded / seconds measured | 15 / 120 |
| `NETEM` | on, off (off is for debugging only) | on |

What the script does:

1. Creates a `RUN_ID` such as `core_n50_q1_bursty_s202_tls0_1116163045` and writes `logs/<RUN_ID>/manifest.json`.
2. Removes old publisher containers, starts InfluxDB and Grafana, and recreates Mosquitto and the bridge, so every run starts with a fresh broker. The bridge opens `logs/messages_<RUN_ID>.csv`.
3. Starts the CPU sampler and `tcpdump` on the Docker bridge (asks for the sudo password once).
4. Starts the publishers and waits until every one of them has published. Then it applies netem (20 ms, 5 ms jitter, 1 % loss, seed S + device index where `tc` supports it).
5. Fixes the measured window: it starts `SETTLE` seconds after netem is active and lasts `DURATION` seconds. In bursty mode the start is moved to 10 s before the next burst, so every bursty run contains the same two bursts. The window limits are stored in the manifest.
6. Saves the netem counters and the container logs, stops the publishers and the capture, and removes the publisher containers.
7. Computes the KPIs and the latency plot of the run.

A run takes about 3 minutes (bursty runs up to one minute more). Mosquitto, InfluxDB, Grafana and the bridge keep running afterwards. Stop them with:

```bash
docker compose -f docker-compose.yml -f compose.workload.yml -f compose.run.yml down
```

### 6.3 The whole matrix

```bash
scripts/run_matrix.sh plan      # print the randomized run order, run nothing
scripts/run_matrix.sh core      # 60 runs: 10/50/100 publishers x QoS 0/1 x steady/bursty x seeds 101, 202, 303, 404, 505
scripts/run_matrix.sh tls       # 20 runs: 50/100 publishers, QoS 1, steady, TLS off/on x 5 seeds
scripts/run_matrix.sh sweep     # 30 runs, extension C: 50 publishers, QoS 1, steady, loss 0/1/3 % x delay 5/30 ms x 5 seeds
scripts/run_matrix.sh adaptive  # 25 runs, extension B: 50 publishers, QoS 1, steady, dead-band 0/2/5/10/20 W x 5 seeds
scripts/run_matrix.sh extensions  # sweep, then adaptive (about 3.5 hours)
scripts/run_matrix.sh all       # core, tls, sweep, adaptive (about 8.5 hours), then all tables and plots
SEEDS="101 202 303" scripts/run_matrix.sh core     # only three repetitions (quicker test)
```

The run order is shuffled with the fixed order seed 909 and saved in `logs/matrix_plan_<study>.csv`. The script can be stopped with Ctrl+C and started again: runs that already have a complete manifest are skipped (`FORCE=1` repeats them). A run that fails is tried a second time. At the end it calls `analysis/summarize.py`.

Do not use the computer for other heavy work while the matrix runs, and keep it on mains power: all timestamps and the CPU numbers come from this one machine.

### 6.4 TLS

```bash
scripts/gen_certs.sh            # once: local CA and broker certificate in mosquitto/certs/ (not in git)
TLS=1 N=50 PUBLISH_QOS=1 scripts/run_experiment.sh
```

In a TLS run the broker uses `mosquitto/mosquitto.tls.conf` (extra listener 8883), and the publishers and the bridge connect to 8883 and check the broker certificate against `ca.crt`. The certificate is issued for the name `mosquitto`. The negotiated protocol and cipher are printed by every client and stored in the manifest (`tls_negotiated`). `MQTT_TLS_VERSION=1.2` selects TLS 1.2 instead of 1.3.

### 6.5 Running the pieces separately

Start publishers by hand (infrastructure + the 10 workload publishers):

```bash
./start_experiment.sh
```

Other scales: `python publishers/generate_compose.py --devices 50 --output compose.workload.n50.yml` (the files for 50 and 100 are already in the repository).

Network impairment on the running publisher containers (any scale):

```bash
scripts/netem.sh apply        # 20 ms delay, 5 ms jitter, 1 % random loss on eth0
scripts/netem.sh status
scripts/netem.sh disable
# overrides: NETEM_DELAY=50ms NETEM_JITTER=10ms NETEM_LOSS=2% NETEM_SEED=101 scripts/netem.sh apply
```

Packet capture and CPU sampling around a run:

```bash
scripts/capture.sh start logs/test1       # before the publishers start
scripts/capture.sh stop  logs/test1       # after they stopped
python scripts/cpu_sample.py --out logs/test1/cpu.csv --duration 60 dc_mosquitto dc_bridge dc_influxdb
```

Analysis:

```bash
python analysis/kpi.py  --manifest logs/<RUN_ID>/manifest.json     # one run made with run_experiment.sh
python analysis/plot.py --manifest logs/<RUN_ID>/manifest.json
python analysis/summarize.py logs                                  # all complete core and tls runs
# older logs without a manifest window:
python analysis/kpi.py     logs/messages_<RUN_ID>.csv --settle 10 --duration 120
python analysis/plot.py    logs/messages_<RUN_ID>.csv --settle 10 --duration 120
python analysis/traffic.py logs/messages_<RUN_ID>.csv
```

## 7. Where to see what

| What | Where |
|---|---|
| Live dashboards | Grafana, http://localhost:3000 (login: see `GF_SECURITY_ADMIN_USER` / `GF_SECURITY_ADMIN_PASSWORD` in `docker-compose.yml`), folder "DC project": `DC 1 - Overview`, `DC 2 - Device drill-down`, `DC 3 - Pipeline KPIs` |
| Raw time series | InfluxDB UI, http://localhost:8086 (org `dc_project`, bucket `energy`, measurements `power`, `temperature`, `humidity`) |
| Live MQTT messages | `docker exec -it dc_mosquitto mosquitto_sub -h localhost -p 1883 -t 'home/#' -v` |
| Bridge activity | `docker compose logs -f bridge` (prints device, seq, metric and L1 per message) |
| Publisher activity | `docker compose logs <service>` e.g. `workload_power_meter_01` (set `LOG_EACH_PUBLISH=true` for one line per message) |
| Run results | the `logs/` folder (section 8) |

The services listen on `127.0.0.1` only, so the web UIs are reachable from the same machine.

The three dashboards and their data source (`InfluxDB-Flux`) are provisioned from the `grafana/` folder when the Grafana container starts; nothing has to be clicked together. If the panels are empty after an update, recreate the container once: `docker compose up -d --force-recreate grafana`. Dashboards made by hand earlier stay in the Grafana volume.

* Overview: active devices, total power, power per room, temperature and humidity per room, stored messages per second, and peak/off-peak: energy and average power in peak hours (07:00-22:00) and off-peak hours (22:00-07:00, Romanian time), plus the highest total power.
* Device drill-down: room and device selectors; power, temperature, humidity and L1 per device; last value and sequence number per device.
* Pipeline KPIs: L1 p50/p95 in 10 s windows, PDR, throughput, the worst L2 per write batch, batch size and bridge backlog. The PDR panel uses the sequence numbers of the power meters and ambient sensors and works for any time range. For past runs, set the dashboard's auto-refresh to Off: over several hours of data the latency and PDR panels need more than 5 s to compute.

The KPI dashboard is a live view. The numbers in the report come from the per-message CSV log.

## 8. Output files (all in `logs/`)

`<RUN_ID>` looks like `core_n50_q1_bursty_s202_tls0_1116163045`.

| File | Content |
|---|---|
| `messages_<RUN_ID>.csv` | one row per received message: `device_id, seq, t_pub, t_sub, t_db_ack, topic, qos, value, mqtt_dup, run_id` (timestamps in ns) |
| `messages_<RUN_ID>_kpi.csv` | KPIs of the run: latency L1, L2, end-to-end (p50, p95), PDR, offered load, throughput, duplicates, bytes per message, CPU |
| `<RUN_ID>_latency_p50_p95.png` | p50/p95 latency over time (10 s windows) |
| `<RUN_ID>/manifest.json` | run configuration and evidence: scale, QoS, load, seed, TLS, measured window (`t_start_ns`, `t_end_ns`), exact netem command, tc, Docker, Mosquitto and kernel versions, git commit, failure counters, `status` |
| `<RUN_ID>/sent/<device>.csv` | publisher-side log, one row per publish call: `device_id, seq, t_pub, metric, qos, rc` |
| `<RUN_ID>/cpu.csv` | cumulative CPU seconds of the broker, bridge and InfluxDB containers, one sample per second |
| `<RUN_ID>/capture.pcap` | packet capture (open with Wireshark or tshark) |
| `<RUN_ID>/capture_iface.txt`, `capture_filter.txt`, `tcpdump_version.txt`, `tcpdump.log` | how the capture was done |
| `<RUN_ID>/netem_apply.txt`, `netem_status.txt` | the applied qdisc command per container and the qdisc counters at the end of the run |
| `<RUN_ID>/publishers.log`, `bridge.log`, `mosquitto.log` | container logs of the run |
| `matrix_plan_core.csv`, `matrix_plan_tls.csv` | randomized run order |
| `summary_runs.csv` | one row per complete run |
| `summary_conditions.csv` | mean, standard deviation and 95 % confidence interval per condition |
| `summary_tls_delta.csv` | paired TLS on minus off differences |

`analysis/summarize.py` also writes the plots and LaTeX tables of the report to `report/generated/`.

Keep the raw logs and manifests of every run you report. The packet captures are large (`*.pcap` is ignored by git); keep them on disk until the report is final. Files written by containers belong to root; `sudo chown -R $USER:$USER logs` fixes that.

## 9. How the numbers are defined

* Measured window: only messages whose `t_pub` lies in `[t_start_ns, t_end_ns)` of the manifest are analysed. The window starts `SETTLE` seconds (15 s, 11 % of the run) after netem is active on all publishers, so connection set-up and the unimpaired first seconds are discarded.
* L1 = (t_sub - t_pub) / 1e6 ms: publisher to subscriber (bridge). `t_sub` is taken in the MQTT callback, before anything else happens.
* L2 = (t_db_ack - t_sub) / 1e6 ms: bridge receive to acknowledged InfluxDB write. A writer thread takes the messages from a queue and writes everything that is waiting in one synchronous request; `t_db_ack` is taken when that request returns, so it is a real database acknowledgement. L2 therefore includes the waiting time in the bridge queue. With `BATCH_MAX=1` the bridge writes one message per request, as in the midterm version. Thermostat state messages are not written to InfluxDB, so their `t_db_ack` is empty.
* End-to-end = (t_db_ack - t_pub) / 1e6 ms.
* p50 and p95 are computed from the per-message records of a run. Grafana refresh time is not a latency metric.
* PDR = 100 x unique received sequence IDs / published sequence IDs. "Published" comes from the publisher sent logs: every publish call inside the window counts, also when the client library refused it. Duplicates (same `device_id` and `seq`) are counted separately and never raise PDR above 100 %. The publishers keep one sequence counter per device, also for thermostat state messages.
* Offered load = published messages per second. Throughput = unique messages per second at the subscriber.
* Traffic proxy = captured bytes per unique delivered message, from `tcpdump` on the Docker bridge with the filter `tcp port 1883 or tcp port 8883`, frames inside the measured window, both directions (publishers to broker and broker to bridge), including Ethernet/IP/TCP headers, TLS records and ACKs, same rule for all runs.
* Broker CPU = CPU time (user + system) used by the Mosquitto container inside the measured window divided by the window length, in percent of one core. Also reported per delivered message (ms of CPU per message).
* Per condition: mean over the repetitions (seeds) and a 95 % confidence interval, mean ± t(0.975, n-1) x s / sqrt(n). With five repetitions t = 2.776.
* TLS cost: difference TLS on minus TLS off for the same scale and seed (paired), mean and 95 % confidence interval over the seeds.

Limits to state in the report:

* MQTT runs over TCP, so a packet dropped by netem is retransmitted. The 1 % loss shows up as latency (p95 and above), not as missing messages.
* Wire bytes are counted on the Docker bridge, after netem already dropped packets on the publisher side: a retransmitted segment is counted once, when it gets through.
* netem acts on the publisher egress only (data and the publishers' ACKs towards the broker). Packets from the broker to the publishers (TCP ACKs, QoS 1 PUBACKs) are not impaired.
* Publishers, broker, bridge and database share one machine and one clock. Latencies below about 1 ms are in the range of scheduling noise.
* The netem seed is only used if `tc` and the kernel support it (iproute2 and Linux 6.6 or newer). `netem_apply.txt` shows the command that was really applied.

## 10. Experiment plan

Reduced core matrix: 3 publisher scales (10, 50, 100) x 2 QoS (0, 1) x 2 loads (steady, bursty) = 12 combinations, 5 repetitions each (seeds 101, 202, 303, 404, 505) = 60 runs of 120 s. Run order is randomized with the fixed order seed 909.

* Device mix: 40 % power / 30 % thermostat / 30 % ambient (10: 4/3/3, 50: 20/15/15, 100: 40/30/30).
* Power: 1 Hz, 250 B JSON. Thermostat: 0.5 Hz plus state-change messages. Ambient: 0.5 Hz, 100 B JSON.
* Bursty: each device reports at 5x its base rate for 10 s every 60 s.
* Publisher PRNG seed = run seed + numeric device index; netem seed = the same value where supported. Subscriber subscribes at QoS 1.
* Bursts start at every full wall-clock minute on all devices; the measured window starts 10 s before a burst.
* Extension A, TLS follow-up (after the core matrix): scales 50 and 100, QoS 1, steady load, TLS off and on, 5 seeds each (20 runs). Compare p50/p95, bytes per delivered message and broker CPU.
* Extension B, adaptive reporting: 50 publishers, QoS 1, steady; the power meters send on change with a dead-band of 0, 2, 5, 10 or 20 W, 5 seeds each (25 runs). Every generated sample is logged in `logs/<RUN_ID>/sent/samples/`. Reported: power messages saved (%), total traffic saved against dead-band 0 (%), and the reconstruction error MAE (W) when the subscriber holds the last received value.
* Extension C, impairment sweep: 50 publishers, QoS 1, steady; netem loss 0, 1, 3 % x delay 5, 30 ms (jitter 5 ms), 5 seeds each (30 runs). Reported: L1 p50/p95/p99, share of messages more than 180 ms late, E2E p95 and PDR.

Everything in this plan is implemented: `scripts/run_matrix.sh all` runs all four studies and builds the tables and plots (`table_adaptive.tex`, `fig_adaptive.png`, `table_sweep.tex`, `fig_sweep.png` for the extensions). All runs of one matrix should be made in one uninterrupted session (mains power, no sleep, no other heavy work), so that the machine's speed is the same for every compared run.

## 11. Final checklist

* [ ] `docker compose down -v` and a fresh start work without manual steps (repeatability from a clean start)
* [ ] `scripts/run_experiment.sh` completes; sanity check of `logs/messages_<RUN_ID>_kpi.csv`: `n_duplicates` is 0 at QoS 0, `pdr_percent` is 100 or very close (TCP repairs the 1 % loss), `L1_p50_ms` is around 20 to 30 ms (20 ms netem delay)
* [ ] `logs/<RUN_ID>/netem_apply.txt` shows the `tc` command for every publisher and `netem_status.txt` shows dropped packets
* [ ] `scripts/run_matrix.sh all` finished with "0 failed"; `logs/summary_runs.csv` has 60 core, 20 tls, 30 sweep and 25 adaptive rows
* [ ] TLS runs: `tls_negotiated` in the manifest says `TLSv1.3`
* [ ] `report/generated/` contains the tables and figures; `report/report.pdf` is rebuilt (`cd report && latexmk -g -pdf report.tex`; needs `sudo apt install -y texlive-latex-extra texlive-fonts-recommended lmodern latexmk`)
* [ ] Grafana shows the three dashboards with live data during the demo
* [ ] Raw logs, manifests and captures of the reported runs are kept
* [ ] Changes are pushed to GitHub (never `.env`, never `mosquitto/certs/*.key`)

## 12. Troubleshooting

| Symptom | Fix |
|---|---|
| `permission denied` for `docker` / `docker.sock` | `sudo usermod -aG docker $USER && newgrp docker`; log out and in if it persists; `sudo systemctl enable --now docker` |
| `Permission denied` when running a script | `chmod 755 scripts/*.sh` or run with `bash scripts/run_midterm.sh`. Do not use `chmod =X` (it removes read/write) |
| `conda: command not found` | `~/anaconda3/bin/conda init bash && source ~/.bashrc`, then open a new terminal |
| "INFLUXDB_TOKEN is not set" or the bridge cannot authenticate | `.env` is missing or does not match `DOCKER_INFLUXDB_INIT_ADMIN_TOKEN`; fix `.env`, then `docker compose down -v` and start again |
| `docker compose logs bridge` shows "Influx write failed" | check the token, org (`dc_project`), bucket (`energy`) and that the `influxdb` container is running |
| `tc` / netem errors | rebuild the publisher image (`docker compose -f docker-compose.yml -f compose.workload.yml build`), the workload services need `NET_ADMIN` (already set). "Specified qdisc kind is unknown" means the host kernel has no netem module: `sudo modprobe sch_netem` (on Mint/Ubuntu: `sudo apt install -y linux-modules-extra-$(uname -r)`). WSL2 and some cloud kernels do not have it |
| "only X of N publishers are publishing" | look at `docker compose -f docker-compose.yml -f compose.workload.n100.yml logs --tail 5`; on a small machine start fewer things besides the run |
| TLS run: `certificate verify failed` in the bridge or publisher log | recreate the certificates with `scripts/gen_certs.sh --force` and start the run again |
| `failed to bind host port 127.0.0.1:1883` | another Mosquitto runs on the host: `sudo systemctl stop mosquitto` |
| Capture interface not found | the script looks up the network of the `dc_mosquitto` container; start the stack before capturing; check `docker network ls` |
| `tshark` not found at the end of the run | `sudo apt install -y tshark`; KPIs and plot are still valid, only `traffic.csv` is missing |
| `L1` negative warning in the KPI script | publisher and bridge clocks differ; all containers must run on the same host |
| Stuck run (Ctrl+C) | `docker compose -f docker-compose.yml -f compose.workload.n100.yml -f compose.run.yml down --remove-orphans` and `sudo pkill tcpdump` |
| Files in `logs/` owned by root | `sudo chown -R $USER:$USER logs` (happens if the stack was started with `sudo`) |

## 13. Team responsibilities

* Costin-Cosmin Dumitru (Kozma04): infrastructure and observability (Docker Compose, Mosquitto, InfluxDB buckets and tags, Grafana data source and dashboards, deployment instructions, clean-start repeatability).
* Delia Ana-Maria Neagu (delianeagu06): workload and network (sensor mix and rates, 10/50/100 publishers, QoS and load modes, seeds, `tc netem`, TLS comparison, broker CPU).
* Dana-Teodora Orfescu (oddity112 & doty): instrumentation and analysis (bridge and CSV log, KPI calculation and duplicate handling, `tcpdump`/`tshark` capture, plots, report integration).
* Shared: run manifest and data schema, reviewing each other's results, preserving raw logs and configuration, validating the final demo.
