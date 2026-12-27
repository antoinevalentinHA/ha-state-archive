#!/usr/bin/env python3
"""
publish_audit_mqtt.py

Publish a compact audit verdict to MQTT.

This module is intentionally generic:
- no Home Assistant instance-specific path;
- no private topic;
- no embedded credentials;
- no audit logic;
- no report content publishing.
"""

import argparse
import json
import os
import re
import sys
import time
import threading
from datetime import UTC, datetime

import paho.mqtt.client as mqtt


DEFAULT_TOPIC = "ha_state_archive/audit/state"
CONTRACT_VERSION = "1.0.0"
STRICT_FRESHNESS_SECONDS = 5 * 60
MQTT_KEEPALIVE_SECONDS = 30
MQTT_CONNECT_TIMEOUT_SECONDS = 10
MQTT_PUBLISH_TIMEOUT_SECONDS = 10
# 40: the audit ran, but could not conclude. The verdict is `unknown`.
VERDICTS_BY_RETURN_CODE = {0: ("ok",), 30: ("degraded", "critical"), 40: ("unknown",)}
VALID_AUDIT_RETURN_CODES = tuple(VERDICTS_BY_RETURN_CODE)


def log_error(message: str) -> None:
    print(f"[publish_audit_mqtt] {message}", file=sys.stderr)


def now_iso_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


_ENV_LINE_RE = re.compile(
    r'^\s*([A-Z_][A-Z0-9_]*)\s*=\s*"([^"\n]*)"\s*$'
)

_REQUIRED_MQTT_KEYS = (
    "MQTT_HOST",
    "MQTT_PORT",
    "MQTT_USERNAME",
    "MQTT_PASSWORD",
)


def load_mqtt_config(path: str | None) -> dict:
    """
    Load MQTT configuration from environment variables or from a strict env file.

    Expected env file format:

        MQTT_HOST="127.0.0.1"
        MQTT_PORT="1883"
        MQTT_USERNAME="user"
        MQTT_PASSWORD="password"

    Optional keys: MQTT_TLS ("true" or "false") and MQTT_CA_FILE.
    """

    values = {}

    if path is not None:
        if not os.path.exists(path):
            raise FileNotFoundError(f"MQTT config file not found: {path}")

        try:
            with open(path, "r", encoding="utf-8") as file:
                for number, line in enumerate(file, start=1):
                    line = line.rstrip("\n")

                    if not line or line.lstrip().startswith("#"):
                        continue

                    match = _ENV_LINE_RE.match(line)

                    if match is None:
                        # Never echo the line: it may hold a password.
                        log_error(
                            f'{path}: line {number} ignored, expected KEY="value"'
                        )
                        continue

                    values[match.group(1)] = match.group(2)
        except OSError as error:
            raise ValueError(f"failed to read MQTT config file: {error}") from error

    for key in (*_REQUIRED_MQTT_KEYS, "MQTT_TLS", "MQTT_CA_FILE"):
        if key not in values and key in os.environ:
            values[key] = os.environ[key]

    missing = [
        key
        for key in _REQUIRED_MQTT_KEYS
        if key not in values or values[key] == ""
    ]

    if missing:
        raise ValueError(f"missing MQTT configuration keys: {', '.join(missing)}")

    try:
        port = int(values["MQTT_PORT"])
    except ValueError as error:
        raise ValueError(f"MQTT_PORT is not numeric: {values['MQTT_PORT']!r}") from error

    tls = values.get("MQTT_TLS", "").lower() or "false"
    if tls not in ("true", "false"):
        # A typo must not silently send the credentials in clear text.
        raise ValueError('MQTT_TLS must be "true" or "false"')

    return {
        "host": values["MQTT_HOST"],
        "port": port,
        "username": values["MQTT_USERNAME"],
        "password": values["MQTT_PASSWORD"],
        "tls": tls == "true",
        "ca_file": values.get("MQTT_CA_FILE") or None,
    }


_REQUIRED_VERDICT_KEYS = (
    "contract_version",
    "engine_version",
    "published_at",
    "audited_version",
    "verdict",
    "total_anomalies",
    "anomaly_categories",
    "report_path",
)


def read_verdict_json(path: str):
    """
    Read and validate the compact audit verdict JSON.

    Returns:
        tuple: (data, mtime, present, valid)
    """

    if not os.path.exists(path):
        return None, None, False, False

    try:
        mtime = int(os.path.getmtime(path))
    except OSError as error:
        log_error(f"failed to stat verdict JSON: {error}")
        return None, None, True, False

    try:
        with open(path, "r", encoding="utf-8") as file:
            content = file.read()
    except OSError as error:
        log_error(f"failed to read verdict JSON: {error}")
        return None, mtime, True, False

    try:
        data = json.loads(content)
    except (json.JSONDecodeError, ValueError) as error:
        log_error(f"invalid verdict JSON: {error}")
        return None, mtime, True, False

    if not isinstance(data, dict):
        log_error("verdict JSON root is not an object")
        return None, mtime, True, False

    missing = [key for key in _REQUIRED_VERDICT_KEYS if key not in data]

    if missing:
        log_error(f"missing verdict JSON keys: {', '.join(missing)}")
        return None, mtime, True, False

    if data.get("verdict") not in ("ok", "degraded", "critical", "error", "unknown"):
        log_error(f"invalid verdict value: {data.get('verdict')!r}")
        return None, mtime, True, False

    return data, mtime, True, True


def build_nominal_payload(verdict_data: dict) -> str:
    return json.dumps(verdict_data, ensure_ascii=False)


def build_error_payload(
    reason: str,
    detail: str = "",
    engine_version=None,
    audited_version=None,
) -> str:
    payload = {
        "contract_version": CONTRACT_VERSION,
        "engine_version": engine_version,
        "published_at": now_iso_utc(),
        "audited_version": audited_version,
        "verdict": "error",
        "total_anomalies": None,
        "error_reason": reason,
        "error_detail": detail,
    }

    return json.dumps(payload, ensure_ascii=False)


def mqtt_close(client) -> None:
    """Disconnect first: loop_stop() alone waits forever for a message that the
    broker never acknowledged."""
    try:
        client.disconnect()
    except Exception:
        pass

    client.loop_stop()


def mqtt_connect(config: dict):
    answered = threading.Event()
    connect_result = {"rc": None}

    def on_connect(client, userdata, flags, rc):
        connect_result["rc"] = rc
        answered.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
    client.on_connect = on_connect
    client.username_pw_set(config["username"], config["password"])
    if config.get("tls"):
        client.tls_set(ca_certs=config.get("ca_file"))
    client.connect(
        config["host"],
        config["port"],
        keepalive=MQTT_KEEPALIVE_SECONDS,
    )
    client.loop_start()

    if not answered.wait(timeout=MQTT_CONNECT_TIMEOUT_SECONDS):
        mqtt_close(client)

        raise RuntimeError("MQTT connect timeout: CONNACK not received")

    if connect_result["rc"] != 0:
        mqtt_close(client)

        raise RuntimeError(f"MQTT connection refused: rc={connect_result['rc']}")

    return client


def mqtt_publish_sync(client, topic: str, payload: str, qos: int) -> bool:
    info = client.publish(topic, payload, qos=qos, retain=True)

    try:
        info.wait_for_publish(timeout=MQTT_PUBLISH_TIMEOUT_SECONDS)
    except (RuntimeError, ValueError) as error:
        log_error(f"publish wait failed: {error}")
        return False

    return info.is_published()


def decide_payload(
    verdict_json_path: str,
    audit_return_code: int,
    strict_freshness: bool,
):
    if audit_return_code not in VALID_AUDIT_RETURN_CODES:
        return (
            build_error_payload(
                reason="audit_engine_unexpected_exit_code",
                detail=f"exit_code={audit_return_code}",
            ),
            f"error/audit_engine_unexpected_exit_code(rc={audit_return_code})",
        )

    data, mtime, present, valid = read_verdict_json(verdict_json_path)

    if not present:
        return (
            build_error_payload(reason="verdict_json_missing"),
            "error/verdict_json_missing",
        )

    if not valid:
        return (
            build_error_payload(
                reason="verdict_json_malformed",
                detail=f"path={verdict_json_path}",
            ),
            "error/verdict_json_malformed",
        )

    if data["verdict"] not in VERDICTS_BY_RETURN_CODE[audit_return_code]:
        # The file of another run: this one could not write its own.
        return (
            build_error_payload(
                reason="verdict_json_stale",
                detail=f"exit_code={audit_return_code}, verdict={data['verdict']}",
            ),
            "error/verdict_json_stale(verdict does not match the exit code)",
        )

    if strict_freshness:
        age_seconds = int(time.time()) - mtime

        # A date in the future says nothing about the age.
        if age_seconds > STRICT_FRESHNESS_SECONDS or age_seconds < -60:
            return (
                build_error_payload(
                    reason="verdict_json_stale",
                    detail=(
                        f"age_s={age_seconds}, "
                        f"threshold_s={STRICT_FRESHNESS_SECONDS}"
                    ),
                    engine_version=data.get("engine_version"),
                    audited_version=data.get("audited_version"),
                ),
                f"error/verdict_json_stale(age={age_seconds}s)",
            )

    return (
        build_nominal_payload(data),
        f"nominal/{data['verdict']}",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="publish_audit_mqtt",
        description="Publish a compact audit verdict to MQTT.",
    )
    parser.add_argument(
        "--verdict-json",
        help="Path to the compact audit verdict JSON file.",
    )
    parser.add_argument(
        "--audit-rc",
        type=int,
        help="Audit command return code. Expected values: 0, 30 or 40.",
    )
    parser.add_argument(
        "--error-reason",
        choices=("extraction_failed", "no_version_available"),
        help=(
            "Publish an error verdict because no audit could run. "
            "Replaces --verdict-json and --audit-rc."
        ),
    )
    parser.add_argument(
        "--error-detail",
        default="",
        help="Short detail published with --error-reason.",
    )
    parser.add_argument(
        "--mqtt-env",
        default=None,
        help="Optional path to a strict MQTT env file.",
    )
    parser.add_argument(
        "--topic",
        default=DEFAULT_TOPIC,
        help=f"MQTT topic. Default: {DEFAULT_TOPIC}",
    )
    parser.add_argument(
        "--qos",
        type=int,
        default=1,
        choices=(0, 1, 2),
        help="MQTT QoS level. Default: 1.",
    )
    parser.add_argument(
        "--strict-freshness",
        action="store_true",
        help=(
            "Reject verdict JSON files older than "
            f"{STRICT_FRESHNESS_SECONDS} seconds."
        ),
    )

    args = parser.parse_args(argv)
    if args.error_reason is None and (args.verdict_json is None or args.audit_rc is None):
        parser.error("--verdict-json and --audit-rc are required without --error-reason")

    try:
        mqtt_config = load_mqtt_config(args.mqtt_env)
    except (FileNotFoundError, ValueError) as error:
        log_error(f"configuration error: {error}")
        return 2

    if args.error_reason is not None:
        payload = build_error_payload(reason=args.error_reason, detail=args.error_detail)
        decision = f"error/{args.error_reason}"
    else:
        payload, decision = decide_payload(
            verdict_json_path=args.verdict_json,
            audit_return_code=args.audit_rc,
            strict_freshness=args.strict_freshness,
        )
    log_error(f"decision: {decision}")

    try:
        client = mqtt_connect(mqtt_config)
    except Exception as error:
        log_error(f"MQTT connect failed: {type(error).__name__}: {error}")
        return 1

    exit_code = 0

    try:
        published = mqtt_publish_sync(
            client=client,
            topic=args.topic,
            payload=payload,
            qos=args.qos,
        )

        if not published:
            log_error(f"publish not acknowledged on topic {args.topic}")
            exit_code = 1
        else:
            log_error(f"published on {args.topic} ({len(payload)} bytes)")
    finally:
        mqtt_close(client)

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
