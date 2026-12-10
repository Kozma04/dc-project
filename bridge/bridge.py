import os
import json
import time
import csv
import queue
import signal
import ssl
import threading
import paho.mqtt.client as mqtt
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
# TLS comparison: MQTT_TLS=1 connects with TLS (port 8883) and verifies the
# broker certificate against the local CA (scripts/gen_certs.sh).
MQTT_TLS = os.getenv("MQTT_TLS", "0").lower() in ("1", "true")
MQTT_CA_FILE = os.getenv("MQTT_CA_FILE", "/certs/ca.crt")
MQTT_TLS_VERSION = os.getenv("MQTT_TLS_VERSION", "1.3")
INFLUX_URL = os.getenv("INFLUX_URL", "http://influxdb:8086")
INFLUX_TOKEN = os.environ["INFLUXDB_TOKEN"]
INFLUX_ORG = os.getenv("INFLUX_ORG", "dc_project")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "energy")
# Largest number of messages written to InfluxDB in one synchronous request.
# 1 = one request per message (the midterm behaviour).
BATCH_MAX = max(1, int(os.getenv("BATCH_MAX", "500")))

# One CSV per run: logs/messages_<RUN_ID>.csv  (RUN_ID comes from compose.run.yml;
# if it is empty a timestamp is used, so runs never get mixed in one file)
RUN_ID = os.getenv("RUN_ID") or time.strftime("run_%Y%m%d_%H%M%S")
LOG_PATH = f"/app/logs/messages_{RUN_ID}.csv"
os.makedirs("/app/logs", exist_ok=True)
log_file = open(LOG_PATH, "a", newline="", buffering=1)
writer = csv.writer(log_file)
if log_file.tell() == 0:
    writer.writerow([
        "device_id", "seq", "t_pub", "t_sub",
        "t_db_ack", "topic", "qos", "value",
        "mqtt_dup", "run_id"
    ])

influx = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
# SYNCHRONOUS write = the call returns only after InfluxDB answered,
# so t_db_ack is a real database acknowledgement.
write_api = influx.write_api(write_options=SYNCHRONOUS)

# The MQTT callback only timestamps the message and puts it in this queue.
# A single writer thread does the database write and the CSV row. This keeps
# t_sub (and therefore L1) independent of the database speed: with one
# synchronous write per message inside the callback (about 7 ms each) the
# bridge could not follow more than roughly 150 messages/s, and the waiting
# time would have been counted as network latency.
inbox = queue.Queue()
stopping = threading.Event()


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        print(f"MQTT connection failed: {reason_code}", flush=True)
        return
    client.subscribe("home/#", qos=1)
    tls_info = ""
    if MQTT_TLS:
        try:
            sock = client.socket()
            tls_info = f" [{sock.version()}, {sock.cipher()[0]}]"
        except Exception:
            tls_info = " [TLS]"
    print(
        f"Bridge subscribed to home/# on {MQTT_HOST}:{MQTT_PORT}{tls_info} (run {RUN_ID})",
        flush=True,
    )


def on_message(client, userdata, msg):
    t_sub = time.time_ns()   # first thing: arrival timestamp
    inbox.put((t_sub, msg.topic, msg.payload, msg.qos, int(msg.dup)))


def parse(item):
    """Validate one queued message. Returns (csv_fields, point_or_None)."""
    t_sub, topic, raw, qos, dup = item
    payload = json.loads(raw.decode("utf-8"))
    device_id = payload["device_id"]
    seq = int(payload["seq"])
    t_pub = int(payload["t_pub"])
    value = payload["value"]
    parts = topic.split("/")
    if len(parts) != 4 or parts[0] != "home":
        raise ValueError(f"Invalid topic: {topic}")
    _, room, topic_device, metric = parts
    if topic_device != device_id:
        raise ValueError("Topic device_id does not match payload")

    point = None
    # State transitions are logged but not written as a numeric measurement.
    if metric in ("power", "temperature", "humidity"):
        point = (
            Point(metric)
            .tag("device_id", device_id)
            .tag("room", room)
            .field("value", float(value))
            .field("seq", seq)
            .field("l1_ms", (t_sub - t_pub) / 1e6)   # for the Grafana KPI dashboard
            .time(t_pub, WritePrecision.NS)
        )
    return [device_id, seq, t_pub, t_sub, topic, qos, value, dup], point


def writer_loop():
    last_stats = None   # statistics of the previous batch, stored with the next one
    while True:
        try:
            first = inbox.get(timeout=0.5)
        except queue.Empty:
            if stopping.is_set():
                return
            continue
        batch = [first]
        while len(batch) < BATCH_MAX:
            try:
                batch.append(inbox.get_nowait())
            except queue.Empty:
                break

        rows, points = [], []
        for item in batch:
            try:
                fields, point = parse(item)
            except Exception as exc:
                print(f"Bridge error: {exc}", flush=True)
                continue
            rows.append((fields, point is not None))
            if point is not None:
                points.append(point)

        if last_stats is not None:
            points.append(
                Point("bridge_stats")
                .field("l2_ms", last_stats[0])
                .field("batch_size", last_stats[1])
                .field("queue_depth", last_stats[2])
                .time(last_stats[3], WritePrecision.NS)
            )

        t_db_ack = ""   # stays empty for messages that are not written to the DB
        n_data = sum(1 for _, has_point in rows if has_point)
        if points:
            try:
                write_api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=points)
                t_db_ack = time.time_ns()   # DB acknowledged the whole batch
            except Exception as exc:
                print(f"Influx write failed: {exc}", flush=True)   # rows are still logged

        oldest_t_sub = None
        for fields, has_point in rows:
            device_id, seq, t_pub, t_sub, topic, qos, value, dup = fields
            ack = t_db_ack if has_point else ""
            writer.writerow([device_id, seq, t_pub, t_sub, ack, topic, qos, value, dup, RUN_ID])
            if has_point and (oldest_t_sub is None or t_sub < oldest_t_sub):
                oldest_t_sub = t_sub

        if t_db_ack != "" and n_data > 0:
            # worst L2 of this batch (oldest message), batch size, backlog left in the queue
            last_stats = ((t_db_ack - oldest_t_sub) / 1e6, n_data, inbox.qsize(), t_db_ack)
        else:
            last_stats = None


client = mqtt.Client(
    callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
    client_id="dc_influx_bridge"
)
client.on_connect = on_connect
client.on_message = on_message

if MQTT_TLS:
    context = ssl.create_default_context(cafile=MQTT_CA_FILE)
    version = ssl.TLSVersion.TLSv1_2 if MQTT_TLS_VERSION == "1.2" else ssl.TLSVersion.TLSv1_3
    context.minimum_version = version
    context.maximum_version = version
    client.tls_set_context(context)


def request_stop(signum, frame):
    # docker stop: leave the MQTT loop, then let the writer empty the queue
    stopping.set()
    client.disconnect()


signal.signal(signal.SIGTERM, request_stop)
signal.signal(signal.SIGINT, request_stop)

writer_thread = threading.Thread(target=writer_loop, name="influx-writer")
writer_thread.start()

print(f"Connecting bridge to Mosquitto at {MQTT_HOST}:{MQTT_PORT} (tls={int(MQTT_TLS)})...", flush=True)
while not stopping.is_set():
    try:
        client.connect(MQTT_HOST, MQTT_PORT, 60)
        break
    except Exception as exc:   # broker not ready yet (or certificate problem)
        print(f"MQTT connect error: {exc}; retrying", flush=True)
        time.sleep(2)

if not stopping.is_set():
    client.loop_forever()

stopping.set()
writer_thread.join(timeout=10)
log_file.close()
print("Bridge stopped", flush=True)
