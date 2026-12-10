"""
Generate the Compose file with the workload publishers.

Usage (from the repository root):
    python publishers/generate_compose.py --devices 50 > compose.workload.n50.yml
    python publishers/generate_compose.py --devices 50 --output compose.workload.n50.yml

Device mix: 40 % power / 30 % thermostat / 30 % ambient.
Every service reads the run settings from the environment of the shell that
calls "docker compose" (RUN_SEED, PUBLISH_QOS, LOAD_MODE, MQTT_TLS, MQTT_PORT,
REPORT_MODE, DEADBAND_W, RUN_ID), so one file per scale is enough for all runs.
"""
import argparse

parser = argparse.ArgumentParser()
parser.add_argument(
    "--devices",
    type=int,
    choices=[10, 50, 100],
    required=True
)
parser.add_argument(
    "--output",
    default=None,
    help="write to this file instead of stdout"
)

args = parser.parse_args()

device_count = args.devices

counts = {
    10: (4, 3, 3),
    50: (20, 15, 15),
    100: (40, 30, 30),
}

power_count, thermostat_count, ambient_count = counts[device_count]

rooms = ["livingroom", "bedroom", "kitchen"]

device_groups = [
    ("power", "power_meter", power_count, 1.0),
    ("thermostat", "thermostat", thermostat_count, 2.0),
    ("ambient", "ambient", ambient_count, 2.0),
]

lines = ["services:"]

device_index = 0

for sensor_type, prefix, count, interval in device_groups:

    for number in range(1, count + 1):

        device_index += 1

        device_id = f"{prefix}_{number:02d}"
        service_name = f"workload_{prefix}_{number:02d}"

        room = rooms[(number - 1) % len(rooms)]

        lines.extend([
            f"  {service_name}:",
            "    build: ./publishers",
            "    image: dc-project-publisher:local",
            '    restart: "no"',
            "    depends_on:",
            "      - mosquitto",
            "    cap_add:",
            "      - NET_ADMIN",
            "    environment:",
            "      MQTT_HOST: mosquitto",
            '      MQTT_PORT: "${MQTT_PORT:-1883}"',
            '      MQTT_TLS: "${MQTT_TLS:-0}"',
            '      MQTT_TLS_VERSION: "${MQTT_TLS_VERSION:-1.3}"',
            f"      DEVICE_ID: {device_id}",
            f'      DEVICE_INDEX: "{device_index}"',
            '      RUN_SEED: "${RUN_SEED:-101}"',
            f"      ROOM: {room}",
            f"      SENSOR_TYPE: {sensor_type}",
            f'      PUBLISH_INTERVAL: "{interval}"',
            '      PUBLISH_QOS: "${PUBLISH_QOS:-0}"',
            '      LOAD_MODE: "${LOAD_MODE:-steady}"',
            '      BURST_ALIGN: "${BURST_ALIGN:-wallclock}"',
            '      LOG_EACH_PUBLISH: "${LOG_EACH_PUBLISH:-false}"',
            '      REPORT_MODE: "${REPORT_MODE:-always}"',
            '      DEADBAND_W: "${DEADBAND_W:-0}"',
            "      SENT_LOG_DIR: /app/sent",
            "    volumes:",
            "      - ./logs/${RUN_ID:-manual}/sent:/app/sent",
            "      - ./mosquitto/certs:/certs:ro",
            "",
        ])

text = "\n".join(lines) + "\n"

if args.output:
    with open(args.output, "w") as handle:
        handle.write(text)
else:
    print(text, end="")
