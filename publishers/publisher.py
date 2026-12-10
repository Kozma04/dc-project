import json
import math
import os
import random
import signal
import ssl
import sys
import threading
import time

import paho.mqtt.client as mqtt

LOG_EACH_PUBLISH = (
    os.getenv("LOG_EACH_PUBLISH", "false").lower()
    in ("1", "true")
)

# Configuration supplied by Docker Compose
MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))

# TLS (optional comparison): MQTT_TLS=1 connects with TLS to MQTT_PORT (8883)
# and verifies the broker certificate against the local CA.
MQTT_TLS = os.getenv("MQTT_TLS", "0").lower() in ("1", "true")
MQTT_CA_FILE = os.getenv("MQTT_CA_FILE", "/certs/ca.crt")
MQTT_TLS_VERSION = os.getenv("MQTT_TLS_VERSION", "1.3")

if MQTT_TLS_VERSION not in ("1.2", "1.3"):
    raise ValueError("MQTT_TLS_VERSION must be 1.2 or 1.3")

# Sender-side log (one row per publish call) used for the sender-confirmed PDR.
SENT_LOG_DIR = os.getenv("SENT_LOG_DIR", "")

# Extension B (adaptive reporting) for the power meters:
#   REPORT_MODE=always    every sample is published (default)
#   REPORT_MODE=deadband  a sample is published only when it differs from the last
#                         PUBLISHED value by at least DEADBAND_W watts (send-on-change).
# Every generated sample (published or not) is written to
# <SENT_LOG_DIR>/samples/<device>.csv, so the analysis can compute the traffic
# reduction and the reconstruction error (MAE) of the power series.
REPORT_MODE = os.getenv("REPORT_MODE", "always").lower()
DEADBAND_W = float(os.getenv("DEADBAND_W", "0"))

if REPORT_MODE not in ("always", "deadband"):
    raise ValueError("REPORT_MODE must be always or deadband")
if DEADBAND_W < 0:
    raise ValueError("DEADBAND_W must be >= 0")

DEVICE_ID = os.environ["DEVICE_ID"]
ROOM = os.environ["ROOM"]
SENSOR_TYPE = os.environ["SENSOR_TYPE"].lower()

LOAD_MODE = os.getenv("LOAD_MODE", "steady").lower()
BURST_PERIOD = 60.0
BURST_DURATION = 10.0
BURST_MULTIPLIER = 5.0

if LOAD_MODE not in ("steady", "bursty"):
    raise ValueError("LOAD_MODE must be steady or bursty")

INTERVAL = float(os.getenv("PUBLISH_INTERVAL", "1.0"))
QOS = int(os.getenv("PUBLISH_QOS", "0"))

if QOS not in (0, 1):
    raise ValueError("PUBLISH_QOS must be 0 or 1")

DEVICE_INDEX = int(os.getenv("DEVICE_INDEX", "1"))
RUN_SEED = int(os.getenv("RUN_SEED", "101"))

SEED = int(
    os.getenv("SEED", str(RUN_SEED + DEVICE_INDEX))
)

rng = random.Random(SEED)

# Burst phase reference:
#   wallclock (default): bursts start at every full wall-clock minute, so all
#                        devices burst together and the runner can place the
#                        measured window at a fixed burst phase.
#   start:               bursts are counted from each publisher's own start.
BURST_ALIGN = os.getenv("BURST_ALIGN", "wallclock").lower()

if BURST_ALIGN not in ("wallclock", "start"):
    raise ValueError("BURST_ALIGN must be wallclock or start")

stop_requested = threading.Event()


def request_stop(signum, frame):
    stop_requested.set()


def wait_for_next_publish(run_start, next_deadline):
    """
    Maintain a publishing interval based on the current load mode. In bursty
    mode, publish at BURST_MULTIPLIER times the base rate for BURST_DURATION
    seconds every BURST_PERIOD seconds.
    """
    now = time.monotonic()

    if LOAD_MODE == "bursty":
        if BURST_ALIGN == "wallclock":
            phase = time.time() % BURST_PERIOD
        else:
            phase = (now - run_start) % BURST_PERIOD

        if phase < BURST_DURATION:
            interval = INTERVAL / BURST_MULTIPLIER
        else:
            interval = INTERVAL
    else:
        interval = INTERVAL

    next_deadline += interval
    # Interruptible sleep: SIGTERM (docker stop) ends the publisher at once.
    if stop_requested.wait(max(0.0, next_deadline - time.monotonic())):
        raise SystemExit(0)
    return next_deadline

def connect_mqtt():
    """Connect to Mosquitto, retrying if the broker is not ready yet."""
    while True:
        connected = threading.Event()

        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=DEVICE_ID,
            protocol=mqtt.MQTTv311,
        )

        def on_connect(client, userdata, flags, reason_code, properties):
            if reason_code.is_failure:
                print(
                    f"[{DEVICE_ID}] MQTT connection failed: {reason_code}",
                    flush=True,
                )
            else:
                tls_info = ""
                if MQTT_TLS:
                    try:
                        sock = client.socket()
                        tls_info = f" ({sock.version()}, {sock.cipher()[0]})"
                    except Exception:
                        tls_info = " (TLS)"
                print(
                    f"[{DEVICE_ID}] Connected to MQTT broker "
                    f"{MQTT_HOST}:{MQTT_PORT}{tls_info}",
                    flush=True,
                )
                connected.set()

        client.on_connect = on_connect

        if MQTT_TLS:
            context = ssl.create_default_context(cafile=MQTT_CA_FILE)
            version = (
                ssl.TLSVersion.TLSv1_2
                if MQTT_TLS_VERSION == "1.2"
                else ssl.TLSVersion.TLSv1_3
            )
            context.minimum_version = version
            context.maximum_version = version
            client.tls_set_context(context)

        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
            client.loop_start()

            if connected.wait(timeout=10):
                return client

            client.loop_stop()
            client.disconnect()
            print(f"[{DEVICE_ID}] Connection timed out; retrying", flush=True)

        except Exception as exc:
            print(f"[{DEVICE_ID}] MQTT error: {exc}", flush=True)

        if stop_requested.wait(2):
            raise SystemExit(0)


class DevicePublisher:
    def __init__(self, client):
        self.client = client
        self.seq = 0
        self.sent_log = None

        if SENT_LOG_DIR:
            os.makedirs(SENT_LOG_DIR, exist_ok=True)
            path = os.path.join(SENT_LOG_DIR, f"{DEVICE_ID}.csv")
            # Line buffered: every row is on disk even if the container is killed.
            self.sent_log = open(path, "a", buffering=1)
            if self.sent_log.tell() == 0:
                self.sent_log.write("device_id,seq,t_pub,metric,qos,rc\n")

    def publish(self, metric, value, unit=None, target_bytes=None):
        # One monotonically increasing sequence per device,
        # including thermostat state-change messages.
        seq = self.seq
        self.seq += 1
        t_pub = time.time_ns()

        payload = {
            "device_id": DEVICE_ID,
            "seq": seq,
            "t_pub": t_pub,
            "value": value,
        }

        if unit is not None:
            payload["unit"] = unit

        # Match the specified JSON payload sizes for power and
        # ambient sensors. Padding is data-size filler only.
        if target_bytes is not None:
            payload["padding"] = ""

            encoded = json.dumps(
                payload, separators=(",", ":"), ensure_ascii=True
            ).encode("utf-8")

            padding_length = target_bytes - len(encoded)

            if padding_length < 0:
                raise ValueError(
                    f"{DEVICE_ID}: base payload exceeds "
                    f"{target_bytes} bytes"
                )

            payload["padding"] = "x" * padding_length

        encoded = json.dumps(
            payload, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")

        if target_bytes is not None and len(encoded) != target_bytes:
            raise ValueError(
                f"{DEVICE_ID}: expected {target_bytes} bytes, "
                f"got {len(encoded)}"
            )

        topic = f"home/{ROOM}/{DEVICE_ID}/{metric}"

        result = self.client.publish(
            topic,
            encoded,
            qos=QOS,
            retain=False,
        )

        # Every generated sequence number is logged, also when the client
        # refused it (rc != 0), so the PDR denominator is what the device
        # tried to send.
        if self.sent_log is not None:
            self.sent_log.write(
                f"{DEVICE_ID},{seq},{t_pub},{metric},{QOS},{result.rc}\n"
            )

        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            print(f"[{DEVICE_ID}] Publish failed: {result.rc}", flush=True)
            return

        if LOG_EACH_PUBLISH:
            print(
                f"[{DEVICE_ID}] topic={topic} seq={seq} "
                f"payload_bytes={len(encoded)} qos={QOS}",
                flush=True,
            )


def run_power_meter(publisher):
    """Power meter: 1 message/s, 250-byte JSON payload."""
    sample = 0
    run_start = time.monotonic()
    next_deadline = run_start
    last_sent = None
    sample_log = None

    if SENT_LOG_DIR:
        folder = os.path.join(SENT_LOG_DIR, "samples")
        os.makedirs(folder, exist_ok=True)
        sample_log = open(os.path.join(folder, f"{DEVICE_ID}.csv"), "a", buffering=1)
        if sample_log.tell() == 0:
            sample_log.write("device_id,sample,t_gen,value,sent\n")

    while True:
        watts = round(
            420
            + 65 * math.sin(sample / 8)
            + rng.uniform(-6, 6),
            2,
        )
        t_gen = time.time_ns()

        # send-on-change: skip the sample if it is within the dead-band of the last sent value
        send = (
            REPORT_MODE == "always"
            or last_sent is None
            or abs(watts - last_sent) >= DEADBAND_W
        )

        if send:
            publisher.publish(
                metric="power",
                value=watts,
                unit="W",
                target_bytes=250,
            )
            last_sent = watts

        if sample_log is not None:
            sample_log.write(f"{DEVICE_ID},{sample},{t_gen},{watts},{int(send)}\n")

        sample += 1

        next_deadline = wait_for_next_publish(
            run_start,
            next_deadline
        )

def get_thermostat_state(temperature):
    if temperature < 20.0:
        return "heating"
    elif temperature > 22.0:
        return "cooling"
    else:
        return "idle"

def run_thermostat(publisher):
    """Thermostat: temperature at 0.5 Hz and state on transitions."""
    sample = 0
    last_state = None
    run_start = time.monotonic()
    next_deadline = run_start

    while True:
        temperature = round(
            21
            + 2 * math.sin(sample / 3)
            + rng.uniform(-0.15, 0.15),
            2,
        )

        publisher.publish(
            metric="temperature",
            value=temperature,
            unit="C",
        )

        state = get_thermostat_state(temperature)

        # Publish the initial state, then every subsequent state change.
        if state != last_state:
            publisher.publish(metric="state", value=state)
            last_state = state

        sample += 1
        next_deadline = wait_for_next_publish(
            run_start,
            next_deadline
        )


def run_ambient_sensor(publisher):
    """Ambient sensor: 0.5 messages/s, 100-byte JSON payload."""
    run_start = time.monotonic()
    next_deadline = run_start
    while True:
        humidity = round(45 + rng.uniform(-4, 4), 1)

        publisher.publish(
            metric="humidity",
            value=humidity,
            target_bytes=100,
        )

        next_deadline = wait_for_next_publish(
            run_start,
            next_deadline
        )


def main():
    # Python running as PID 1 in a container ignores SIGTERM unless a handler
    # is installed; without this "docker stop" waits 10 s and then kills.
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    client = connect_mqtt()
    publisher = DevicePublisher(client)

    print(
        f"[{DEVICE_ID}] type={SENSOR_TYPE}, "
        f"room={ROOM}, interval={INTERVAL}s, QoS={QOS}, seed={SEED}, "
        f"load={LOAD_MODE}, tls={int(MQTT_TLS)}, report={REPORT_MODE}"
        + (f" (dead-band {DEADBAND_W} W)" if REPORT_MODE == "deadband" else ""),
        flush=True,
    )

    try:
        if SENSOR_TYPE == "power":
            run_power_meter(publisher)
        elif SENSOR_TYPE == "thermostat":
            run_thermostat(publisher)
        elif SENSOR_TYPE == "ambient":
            run_ambient_sensor(publisher)
        else:
            raise ValueError(f"Unsupported SENSOR_TYPE: {SENSOR_TYPE}")
    finally:
        client.loop_stop()
        client.disconnect()
        if publisher.sent_log is not None:
            publisher.sent_log.close()
        print(
            f"[{DEVICE_ID}] stopped after {publisher.seq} messages",
            flush=True,
        )
        sys.stdout.flush()


if __name__ == "__main__":
    main()