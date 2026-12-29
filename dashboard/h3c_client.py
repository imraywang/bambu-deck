"""Bambu Lab H3C printer status & optional LAN Developer Mode MQTT connector.

Honest-by-default: when `.env` is absent or `paho-mqtt` is not installed, reports
`offline_local` mode with `None` live telemetry values (never fabricates temperatures
or progress percentages).
"""

from __future__ import annotations

import json
from pathlib import Path
import ssl
import threading
import time

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"

H3C_SPECS = {
    "model": "Bambu Lab H3C",
    "model_id": "N10",
    "build_volume_mm": [330, 320, 325],
    "build_volume_label": "330 × 320 × 325 mm",
    "toolhead_system": "SwapTek™ 9 独立打印头",
    "ams_system": "AMS 3H（9 槽位密封烘干）",
    "max_nozzle_temp_c": 350,
    "max_bed_temp_c": 120,
    "active_chamber_temp_c": 65,
    "active_dryer_temp_c": 85,
}

_MQTT_LOCK = threading.Lock()
_MQTT_CLIENT = None
_MQTT_STARTED = False
_LIVE_STATE: dict = {
    "connected": False,
    "last_seen": None,
    "error": None,
    "telemetry": {
        "gcode_state": None,
        "nozzle_temp_c": None,
        "nozzle_target_c": None,
        "bed_temp_c": None,
        "bed_target_c": None,
        "chamber_temp_c": None,
        "progress_pct": None,
        "remaining_min": None,
        "active_task": None,
        "layer_num": None,
        "total_layer_num": None,
    },
}


def load_env_config() -> dict[str, str]:
    """Minimal stdlib .env parser for H3C_IP / H3C_SERIAL / H3C_ACCESS_CODE."""
    cfg: dict[str, str] = {}
    if ENV_FILE.is_file():
        for raw_line in ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def _try_start_mqtt(cfg: dict[str, str]) -> None:
    global _MQTT_STARTED, _MQTT_CLIENT
    with _MQTT_LOCK:
        if _MQTT_STARTED:
            return
        _MQTT_STARTED = True

    ip = cfg.get("H3C_IP", "")
    serial = cfg.get("H3C_SERIAL", "")
    code = cfg.get("H3C_ACCESS_CODE", "")
    if not (ip and serial and code):
        return

    try:
        import paho.mqtt.client as mqtt  # type: ignore
    except ImportError:
        with _MQTT_LOCK:
            _LIVE_STATE["error"] = "检测到 .env 配置，但未安装 paho-mqtt 客户端库（可选运行 uv pip install paho-mqtt）。"
        return

    def on_connect(client, userdata, flags, rc, properties=None):
        if rc == 0:
            with _MQTT_LOCK:
                _LIVE_STATE["connected"] = True
                _LIVE_STATE["error"] = None
            client.subscribe(f"device/{serial}/report")
            client.publish(
                f"device/{serial}/request",
                json.dumps({"pushing": {"sequence_id": "0", "command": "pushall"}}),
            )
        else:
            with _MQTT_LOCK:
                _LIVE_STATE["connected"] = False
                _LIVE_STATE["error"] = f"MQTT 连接失败（rc={rc}），请核对 Access Code 与开发者模式。"

    def on_disconnect(client, userdata, rc, properties=None):
        with _MQTT_LOCK:
            _LIVE_STATE["connected"] = False

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", "replace"))
            prt = payload.get("print")
            if not isinstance(prt, dict):
                return
            with _MQTT_LOCK:
                t = _LIVE_STATE["telemetry"]
                for src_k, dst_k in (
                    ("gcode_state", "gcode_state"),
                    ("nozzle_temper", "nozzle_temp_c"),
                    ("nozzle_target_temper", "nozzle_target_c"),
                    ("bed_temper", "bed_temp_c"),
                    ("bed_target_temper", "bed_target_c"),
                    ("chamber_temper", "chamber_temp_c"),
                    ("mc_percent", "progress_pct"),
                    ("mc_remaining_time", "remaining_min"),
                    ("subtask_name", "active_task"),
                    ("layer_num", "layer_num"),
                    ("total_layer_num", "total_layer_num"),
                ):
                    if src_k in prt:
                        t[dst_k] = prt[src_k]
                _LIVE_STATE["last_seen"] = int(time.time())
                _LIVE_STATE["connected"] = True
        except Exception:
            pass

    try:
        client = mqtt.Client()
        client.username_pw_set("bblp", code)
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        client.connect_async(ip, 8883, keepalive=30)
        client.loop_start()
        with _MQTT_LOCK:
            _MQTT_CLIENT = client
    except Exception as exc:
        with _MQTT_LOCK:
            _LIVE_STATE["connected"] = False
            _LIVE_STATE["error"] = f"无法连接 {ip}:8883 ({exc})"


def get_printer_status(slots: list[dict]) -> dict:
    """Return H3C hardware info, slot configuration, and honest LAN/offline telemetry."""
    cfg = load_env_config()
    ip = cfg.get("H3C_IP", "")
    serial = cfg.get("H3C_SERIAL", "")
    code = cfg.get("H3C_ACCESS_CODE", "")
    lan_configured = bool(ip and serial and code)

    if lan_configured:
        _try_start_mqtt(cfg)

    with _MQTT_LOCK:
        connected = bool(_LIVE_STATE["connected"]) if lan_configured else False
        error = _LIVE_STATE["error"] if lan_configured else None
        last_seen = _LIVE_STATE["last_seen"]
        telemetry = dict(_LIVE_STATE["telemetry"])

    if not lan_configured:
        mode = "offline_local"
        status_label = "未连接实机 · 本地配置模式"
        hint = "在 H3C 屏幕开启 LAN Only + Developer Mode，并按 .env.example 配置 .env 后即可读取实时温度与进度。"
    elif connected:
        mode = "lan_mqtt"
        status_label = telemetry.get("gcode_state") or "已连接实机（LAN）"
        hint = f"已通过局域网 MQTT 接入 {ip}:8883"
    else:
        mode = "lan_mqtt"
        status_label = "正在等待实机连接"
        hint = error or f"正在尝试连接 {ip}:8883 …"

    return {
        "specs": H3C_SPECS,
        "lan_configured": lan_configured,
        "lan_ip": ip if lan_configured else None,
        "connected": connected,
        "mode": mode,
        "status_label": status_label,
        "hint": hint,
        "error": error,
        "last_seen": last_seen,
        "telemetry": telemetry,
        "slots": slots,
        "loaded_count": sum(1 for s in slots if s.get("loaded")),
    }
