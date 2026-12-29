#!/usr/bin/env python3
"""Local HTTP server and REST API for the Bambu Lab H3C Web Dashboard.

Uses only the Python standard library (compatible with Python 3.13 / 3.15).
Run:
    python3 dashboard/server.py --host 127.0.0.1 --port 8787
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, unquote, urlparse

# Ensure package imports work when executed directly as `python3 dashboard/server.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dashboard.h3c_client import get_printer_status
from dashboard.state import (
    MODEL_EXTS,
    MODELS_DIR,
    ROOT,
    delete_job,
    get_job,
    list_h3c_profiles,
    list_jobs,
    load_slots,
    save_slots,
    scan_models,
    seed_existing_slices,
    start_slice_job,
    update_job,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB


def _format_duration_total(seconds: int) -> str:
    h, rem = divmod(max(0, seconds), 3600)
    m, _ = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m"
    return f"{m}m"


def _compute_kpis(models: list[dict], jobs: list[dict]) -> dict:
    active_jobs = [j for j in jobs if j.get("queue_stage") in {"slicing", "ready", "printing"}]
    ready_count = sum(1 for j in jobs if j.get("queue_stage") == "ready")
    printing_count = sum(1 for j in jobs if j.get("queue_stage") == "printing")
    slicing_count = sum(1 for j in jobs if j.get("queue_stage") == "slicing")
    done_count = sum(1 for j in jobs if j.get("queue_stage") == "done")
    total_time_s = sum(int(j["prediction_s"]) for j in active_jobs if j.get("prediction_s") is not None)
    total_weight_g = round(
        sum(float(j["filament_weight_g"]) for j in active_jobs if j.get("filament_weight_g") is not None),
        2,
    )
    return {
        "model_count": len(models),
        "queue_total": len(active_jobs),
        "slicing_count": slicing_count,
        "ready_count": ready_count,
        "printing_count": printing_count,
        "done_count": done_count,
        "total_jobs": len(jobs),
        "total_time_s": total_time_s,
        "total_time_human": _format_duration_total(total_time_s),
        "total_weight_g": total_weight_g,
    }


def _sanitize_upload_filename(raw_name: str) -> str:
    base = Path(unquote(raw_name).replace("\\", "/")).name.strip()
    if not base or base in {".", ".."}:
        raise ValueError("Invalid filename.")
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", base)
    ext = Path(cleaned).suffix.lower()
    if ext not in MODEL_EXTS or cleaned.lower().endswith(".gcode.3mf"):
        raise ValueError(f"仅支持上传 {', '.join(sorted(MODEL_EXTS))} 模型文件（不含 .gcode.3mf）。")
    return cleaned


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "BambuH3CDashboard/1.0"

    def log_message(self, fmt: str, *args) -> None:
        # Keep stdout clean; log only errors or mutating actions
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    def _send_json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, message: str, status: int = 400) -> None:
        self._send_json({"error": message}, status=status)

    def _read_json_body(self) -> dict:
        length_hdr = self.headers.get("Content-Length", "0")
        try:
            length = int(length_hdr)
        except ValueError:
            raise ValueError("Invalid Content-Length.")
        if length <= 0 or length > 5 * 1024 * 1024:
            raise ValueError("Empty or oversized JSON payload.")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _serve_file(self, path: Path, content_type: str | None = None, as_attachment: bool = False) -> None:
        if not path.is_file():
            self._send_error_json("File not found.", status=404)
            return
        ctype = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if as_attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        else:
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self._serve_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
            return

        if path.startswith("/static/"):
            rel = path[len("/static/") :]
            target = (STATIC_DIR / rel).resolve()
            try:
                target.relative_to(STATIC_DIR.resolve())
            except ValueError:
                self._send_error_json("Forbidden.", status=403)
                return
            self._serve_file(target)
            return

        if path == "/api/overview":
            slots = load_slots()
            models = scan_models()
            jobs = list_jobs()
            self._send_json(
                {
                    "printer": get_printer_status(slots),
                    "kpis": _compute_kpis(models, jobs),
                    "models": models,
                    "jobs": jobs,
                    "profiles": list_h3c_profiles(),
                }
            )
            return

        if path == "/api/models":
            self._send_json({"models": scan_models()})
            return

        if path == "/api/jobs":
            self._send_json({"jobs": list_jobs()})
            return

        if path == "/api/printer":
            self._send_json(get_printer_status(load_slots()))
            return

        if path == "/api/profiles":
            self._send_json(list_h3c_profiles())
            return

        if path == "/api/preview":
            rel_list = qs.get("path")
            if not rel_list or not rel_list[0]:
                self._send_error_json("Missing path parameter.", status=400)
                return
            target = (ROOT / unquote(rel_list[0])).resolve()
            try:
                target.relative_to(ROOT)
            except ValueError:
                self._send_error_json("Forbidden path.", status=403)
                return
            if target.suffix.lower() not in {".png", ".svg"}:
                self._send_error_json("Only .png and .svg previews are served.", status=400)
                return
            self._serve_file(target)
            return

        m_dl = re.fullmatch(r"/api/jobs/([^/]+)/download", path)
        if m_dl:
            job = get_job(m_dl.group(1))
            if not job or not job.get("output_3mf"):
                self._send_error_json("Job or .gcode.3mf artifact not found.", status=404)
                return
            target = (ROOT / job["output_3mf"]).resolve()
            try:
                target.relative_to(ROOT)
            except ValueError:
                self._send_error_json("Forbidden path.", status=403)
                return
            self._serve_file(target, "application/octet-stream", as_attachment=True)
            return

        self._send_error_json(f"Unknown route: {path}", status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/models/upload":
            raw_names = qs.get("filename")
            if not raw_names or not raw_names[0]:
                self._send_error_json("Missing ?filename=... query parameter.", status=400)
                return
            try:
                safe_name = _sanitize_upload_filename(raw_names[0])
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    raise ValueError("Empty upload body.")
                if length > MAX_UPLOAD_BYTES:
                    raise ValueError("File exceeds 100 MB limit.")
                data = self.rfile.read(length)
            except ValueError as exc:
                self._send_error_json(str(exc), status=400)
                return

            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            dest = (MODELS_DIR / safe_name).resolve()
            try:
                dest.relative_to(MODELS_DIR.resolve())
            except ValueError:
                self._send_error_json("Invalid destination path.", status=403)
                return
            dest.write_bytes(data)
            self._send_json(
                {
                    "status": "ok",
                    "filename": safe_name,
                    "path": str(dest.relative_to(ROOT)),
                    "size_bytes": len(data),
                    "models": scan_models(),
                },
                status=201,
            )
            return

        if path == "/api/jobs/slice":
            try:
                body = self._read_json_body()
                model = str(body.get("model", "")).strip()
                nozzle = str(body.get("nozzle", "0.4")).strip()
                process = str(body.get("process", "0.20mm Standard @BBL H3C")).strip()
                filament = str(body.get("filament", "Bambu PLA Basic @BBL H3C")).strip()
                overrides = body.get("overrides") or {}
                slot_index = body.get("slot_index")
                job = start_slice_job(
                    model_rel_path=model,
                    nozzle=nozzle,
                    process=process,
                    filament=filament,
                    overrides=overrides if isinstance(overrides, dict) else {},
                    slot_index=slot_index if isinstance(slot_index, int) else None,
                )
            except (ValueError, FileNotFoundError) as exc:
                self._send_error_json(str(exc), status=400)
                return
            self._send_json({"status": "accepted", "job": job}, status=202)
            return

        self._send_error_json(f"Unknown route: {path}", status=404)

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        m = re.fullmatch(r"/api/jobs/([^/]+)", parsed.path)
        if not m:
            self._send_error_json("Unknown route.", status=404)
            return
        try:
            body = self._read_json_body()
            updated = update_job(m.group(1), body)
        except ValueError as exc:
            self._send_error_json(str(exc), status=400)
            return
        if updated is None:
            self._send_error_json("Job not found.", status=404)
            return
        self._send_json({"status": "ok", "job": updated})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/printer/slots":
            try:
                body = self._read_json_body()
                slots = body.get("slots")
                saved = save_slots(slots)  # type: ignore[arg-type]
            except ValueError as exc:
                self._send_error_json(str(exc), status=400)
                return
            self._send_json({"status": "ok", "slots": saved})
            return
        self._send_error_json("Unknown route.", status=404)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        m = re.fullmatch(r"/api/jobs/([^/]+)", parsed.path)
        if not m:
            self._send_error_json("Unknown route.", status=404)
            return
        if not delete_job(m.group(1)):
            self._send_error_json("Job not found.", status=404)
            return
        self._send_json({"status": "ok"})


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the local Bambu Lab H3C Web Dashboard.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787)")
    args = parser.parse_args()

    # Ensure initial data files exist and import existing CLI slices
    load_slots()
    seed_existing_slices()

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"Bambu Lab H3C Dashboard listening at http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard server.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
