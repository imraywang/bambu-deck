"""Thread-safe local state, workspace scanner, profile lister, and async CLI slice runner."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import uuid
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "dashboard" / "data"
JOBS_FILE = DATA_DIR / "jobs.json"
SLOTS_FILE = DATA_DIR / "printer_slots.json"
OUT_DIR = ROOT / "out"
MODELS_DIR = ROOT / "models"
SLICE_SCRIPT = ROOT / "scripts" / "slice_h3c.py"
BBL_PROFILES = Path(
    os.environ.get(
        "BAMBU_PROFILES_DIR",
        "/Applications/BambuStudio.app/Contents/Resources/profiles/BBL",
    )
).expanduser()

VALID_STAGES = {"slicing", "ready", "printing", "done", "failed"}
MODEL_EXTS = {".step", ".stp", ".stl", ".3mf"}

_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: object) -> object:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _rel_to_root(path: Path | str | None) -> str | None:
    if not path:
        return None
    try:
        p = Path(path).resolve()
        return str(p.relative_to(ROOT))
    except Exception:
        return None


def _resolve_inside_root(rel_path: str) -> Path:
    if not rel_path or not isinstance(rel_path, str):
        raise ValueError("Empty path.")
    candidate = (ROOT / rel_path).resolve()
    try:
        candidate.relative_to(ROOT)
    except ValueError as exc:
        raise ValueError(f"Path outside workspace root: {rel_path}") from exc
    return candidate


def _format_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "未知"
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    return f"{m}m {s}s"


def _extract_nozzle_from_machine(machine: str | None) -> str:
    if not machine:
        return "0.4"
    m = re.search(r"(\d\.\d)\s*nozzle", machine)
    return m.group(1) if m else "0.4"


def default_slots() -> list[dict]:
    """Default 9 SwapTek PrintTools (T0-T8) paired with AMS 3H slots 1-9."""
    return [
        {
            "index": 0,
            "tool": "T0",
            "ams_slot": 1,
            "nozzle": "0.4",
            "filament": "Bambu PLA Basic @BBL H3C",
            "color": "#00AE42",
            "loaded": True,
            "remaining_pct": 85,
            "note": "默认主喷头 / 原型首选",
        },
        {
            "index": 1,
            "tool": "T1",
            "ams_slot": 2,
            "nozzle": "0.4",
            "filament": "Bambu PLA Matte @BBL H3C",
            "color": "#F3F4F6",
            "loaded": True,
            "remaining_pct": 70,
            "note": "哑光外观件",
        },
        {
            "index": 2,
            "tool": "T2",
            "ams_slot": 3,
            "nozzle": "0.4",
            "filament": "Bambu PETG HF @BBL H3C",
            "color": "#3B82F6",
            "loaded": True,
            "remaining_pct": 62,
            "note": "结构与耐温外壳",
        },
        {
            "index": 3,
            "tool": "T3",
            "ams_slot": 4,
            "nozzle": "0.4",
            "filament": "Bambu Support For PLA @BBL H3C",
            "color": "#F59E0B",
            "loaded": True,
            "remaining_pct": 90,
            "note": "易拆支撑界面料",
        },
        {
            "index": 4,
            "tool": "T4",
            "ams_slot": 5,
            "nozzle": "0.2",
            "filament": "Bambu PLA Basic @BBL H3C 0.2 nozzle",
            "color": "#9CA3AF",
            "loaded": False,
            "remaining_pct": 0,
            "note": "精细小字体/微结构",
        },
        {
            "index": 5,
            "tool": "T5",
            "ams_slot": 6,
            "nozzle": "0.4",
            "filament": "Bambu ABS @BBL H3C",
            "color": "#1F2937",
            "loaded": False,
            "remaining_pct": 0,
            "note": "工程耐温（需腔温）",
        },
        {
            "index": 6,
            "tool": "T6",
            "ams_slot": 7,
            "nozzle": "0.6",
            "filament": "Bambu PETG HF @BBL H3C 0.6 nozzle",
            "color": "#EF4444",
            "loaded": False,
            "remaining_pct": 0,
            "note": "大件快速结构打印",
        },
        {
            "index": 7,
            "tool": "T7",
            "ams_slot": 8,
            "nozzle": "0.4",
            "filament": "Bambu TPU 95A HF @BBL H3C",
            "color": "#A855F7",
            "loaded": False,
            "remaining_pct": 0,
            "note": "弹性缓冲/密封圈",
        },
        {
            "index": 8,
            "tool": "T8",
            "ams_slot": 9,
            "nozzle": "0.4",
            "filament": "Bambu TPU 75A(2.85mm) @BBL H3C",
            "color": "#06B6D4",
            "loaded": False,
            "remaining_pct": 0,
            "note": "FlexFeed 2.85mm 超软通道",
        },
    ]


def load_slots() -> list[dict]:
    with _LOCK:
        data = _read_json(SLOTS_FILE, None)
        if not isinstance(data, list) or len(data) != 9:
            slots = default_slots()
            _atomic_write_json(SLOTS_FILE, slots)
            return slots
        return data


def save_slots(slots: list[dict]) -> list[dict]:
    if not isinstance(slots, list) or len(slots) != 9:
        raise ValueError("Must provide exactly 9 SwapTek / AMS 3H slots.")
    cleaned: list[dict] = []
    for i, item in enumerate(slots):
        if not isinstance(item, dict):
            raise ValueError(f"Slot {i} must be an object.")
        nozzle = str(item.get("nozzle", "0.4")).strip()
        if nozzle not in {"0.2", "0.4", "0.6", "0.8"}:
            nozzle = "0.4"
        color = str(item.get("color", "#00AE42")).strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = "#00AE42"
        pct = item.get("remaining_pct", 0)
        try:
            pct_int = max(0, min(100, int(pct)))
        except Exception:
            pct_int = 0
        loaded = bool(item.get("loaded", False))
        cleaned.append(
            {
                "index": i,
                "tool": f"T{i}",
                "ams_slot": i + 1,
                "nozzle": nozzle,
                "filament": str(item.get("filament", "")).strip() or "Bambu PLA Basic @BBL H3C",
                "color": color,
                "loaded": loaded,
                "remaining_pct": pct_int if loaded else 0,
                "note": str(item.get("note", "")).strip()[:120],
            }
        )
    with _LOCK:
        _atomic_write_json(SLOTS_FILE, cleaned)
    return cleaned


def _parse_existing_3mf(path: Path) -> dict | None:
    if not path.is_file():
        return None
    stem = path.name[:-10] if path.name.endswith(".gcode.3mf") else path.stem
    preview_path = OUT_DIR / f"{stem}_plate.png"
    summary: dict = {
        "name": stem,
        "output_3mf": _rel_to_root(path),
        "output_3mf_bytes": path.stat().st_size,
        "preview_png": _rel_to_root(preview_path) if preview_path.is_file() else None,
        "machine": "Bambu Lab H3C 0.4 nozzle",
        "nozzle": "0.4",
        "process": "0.20mm Standard @BBL H3C",
        "filament": "Bambu PLA Basic @BBL H3C",
        "filament_type": None,
        "filament_id": None,
        "overrides": {},
        "prediction_s": None,
        "prediction_human": "未知",
        "filament_weight_g": None,
        "filament_length_m": None,
        "layer_count": None,
        "max_z_mm": None,
        "support_used": False,
        "gcode_bytes": 0,
    }
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "Metadata/plate_1.png" in names and not preview_path.is_file():
                preview_path.parent.mkdir(parents=True, exist_ok=True)
                preview_path.write_bytes(zf.read("Metadata/plate_1.png"))
                summary["preview_png"] = _rel_to_root(preview_path)

            if "Metadata/project_settings.config" in names:
                cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
                summary["machine"] = cfg.get("printer_settings_id") or summary["machine"]
                summary["process"] = cfg.get("print_settings_id") or summary["process"]
                fil_list = cfg.get("filament_settings_id")
                if isinstance(fil_list, list) and fil_list:
                    summary["filament"] = fil_list[0]
                elif isinstance(fil_list, str) and fil_list:
                    summary["filament"] = fil_list
                noz_list = cfg.get("nozzle_diameter")
                if isinstance(noz_list, list) and noz_list:
                    summary["nozzle"] = str(noz_list[0])
                else:
                    summary["nozzle"] = _extract_nozzle_from_machine(summary["machine"])

            if "Metadata/slice_info.config" in names:
                xml_text = zf.read("Metadata/slice_info.config").decode("utf-8", "replace")
                root = ET.fromstring(xml_text)
                plate = root.find("plate")
                if plate is not None:
                    for meta in plate.findall("metadata"):
                        k = meta.attrib.get("key")
                        v = meta.attrib.get("value", "")
                        if k == "prediction" and v:
                            summary["prediction_s"] = int(float(v))
                            summary["prediction_human"] = _format_duration(summary["prediction_s"])
                        elif k == "weight" and v:
                            summary["filament_weight_g"] = float(v)
                        elif k == "support_used":
                            summary["support_used"] = v.lower() == "true"
                    fil = plate.find("filament")
                    if fil is not None:
                        if fil.attrib.get("used_m"):
                            summary["filament_length_m"] = float(fil.attrib["used_m"])
                        if fil.attrib.get("used_g") and summary["filament_weight_g"] is None:
                            summary["filament_weight_g"] = float(fil.attrib["used_g"])
                        summary["filament_type"] = fil.attrib.get("type") or None
                        summary["filament_id"] = fil.attrib.get("tray_info_idx") or None

            if "Metadata/plate_1.gcode" in names:
                info = zf.getinfo("Metadata/plate_1.gcode")
                summary["gcode_bytes"] = info.file_size
                header = zf.read("Metadata/plate_1.gcode")[:8192].decode("utf-8", "replace")
                m_layers = re.search(r";\s*total layer number:\s*(\d+)", header)
                if m_layers:
                    summary["layer_count"] = int(m_layers.group(1))
                m_z = re.search(r";\s*max_z_height:\s*([0-9.]+)", header)
                if m_z:
                    summary["max_z_mm"] = float(m_z.group(1))
    except Exception:
        return None

    # Find matching input model in workspace
    for ext in (".step", ".stp", ".stl", ".3mf"):
        for cand in (ROOT / f"{stem}{ext}", MODELS_DIR / f"{stem}{ext}"):
            if cand.is_file():
                summary["input_model"] = _rel_to_root(cand)
                break
        if summary.get("input_model"):
            break
    summary.setdefault("input_model", None)
    return summary


def _load_jobs_unlocked() -> list[dict]:
    data = _read_json(JOBS_FILE, [])
    return data if isinstance(data, list) else []


def seed_existing_slices() -> list[dict]:
    """On first boot (when jobs.json does not exist), import existing out/*.gcode.3mf files."""
    with _LOCK:
        if JOBS_FILE.is_file():
            return _load_jobs_unlocked()
        jobs: list[dict] = []
        if OUT_DIR.is_dir():
            for path in sorted(OUT_DIR.glob("*.gcode.3mf")):
                parsed = _parse_existing_3mf(path)
                if not parsed:
                    continue
                ts = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                jobs.append(
                    {
                        "id": f"job_{uuid.uuid4().hex[:8]}",
                        **parsed,
                        "status": "sliced",
                        "queue_stage": "ready",
                        "source": "cli",
                        "notes": "启动时自动导入既有切片",
                        "log": f"Imported existing slice: {path.name}",
                        "slot_index": 0,
                        "created_at": ts,
                        "updated_at": ts,
                    }
                )
        _atomic_write_json(JOBS_FILE, jobs)
        return jobs


def list_jobs() -> list[dict]:
    with _LOCK:
        jobs = _load_jobs_unlocked()
    return sorted(jobs, key=lambda j: j.get("created_at", ""), reverse=True)


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        for job in _load_jobs_unlocked():
            if job.get("id") == job_id:
                return job
    return None


def register_slice_job(summary: dict, source: str = "cli") -> dict:
    """Register a completed CLI slice summary into dashboard/data/jobs.json."""
    out_3mf_rel = _rel_to_root(summary.get("output_3mf")) or summary.get("output_3mf")
    input_rel = _rel_to_root(summary.get("input_model")) or summary.get("input_model")
    preview_rel = _rel_to_root(summary.get("preview_png")) or summary.get("preview_png")
    stem = Path(str(summary.get("input_model") or summary.get("output_3mf") or "model")).stem
    if stem.endswith(".gcode"):
        stem = stem[:-6]

    now = _now_iso()
    machine = summary.get("machine") or "Bambu Lab H3C 0.4 nozzle"
    overrides = summary.get("overrides") or {}

    with _LOCK:
        jobs = _load_jobs_unlocked()
        # Update existing ready/sliced job if same output_3mf and same overrides; otherwise append new entry
        existing_idx = None
        for idx, job in enumerate(jobs):
            if (
                job.get("output_3mf") == out_3mf_rel
                and job.get("overrides") == overrides
                and job.get("queue_stage") == "ready"
                and job.get("source") == source
            ):
                existing_idx = idx
                break

        record = {
            "id": jobs[existing_idx]["id"] if existing_idx is not None else f"job_{uuid.uuid4().hex[:8]}",
            "name": stem,
            "input_model": input_rel,
            "output_3mf": out_3mf_rel,
            "output_3mf_bytes": summary.get("output_3mf_bytes", 0),
            "preview_png": preview_rel,
            "machine": machine,
            "nozzle": _extract_nozzle_from_machine(machine),
            "process": summary.get("process") or "0.20mm Standard @BBL H3C",
            "filament": summary.get("filament") or "Bambu PLA Basic @BBL H3C",
            "filament_type": summary.get("filament_type"),
            "filament_id": summary.get("filament_id"),
            "overrides": overrides,
            "status": "sliced",
            "queue_stage": "ready",
            "prediction_s": summary.get("prediction_s"),
            "prediction_human": summary.get("prediction_human") or _format_duration(summary.get("prediction_s")),
            "filament_weight_g": summary.get("filament_weight_g"),
            "filament_length_m": summary.get("filament_length_m"),
            "layer_count": summary.get("layer_count"),
            "max_z_mm": summary.get("max_z_mm"),
            "support_used": bool(summary.get("support_used", False)),
            "gcode_bytes": summary.get("gcode_bytes", 0),
            "source": source,
            "slot_index": summary.get("slot_index"),
            "notes": jobs[existing_idx].get("notes", "") if existing_idx is not None else "",
            "log": f"CLI slice succeeded at {now}",
            "created_at": jobs[existing_idx]["created_at"] if existing_idx is not None else now,
            "updated_at": now,
        }
        if existing_idx is not None:
            jobs[existing_idx] = record
        else:
            jobs.append(record)
        _atomic_write_json(JOBS_FILE, jobs)
    return record


def update_job(job_id: str, patch: dict) -> dict | None:
    with _LOCK:
        jobs = _load_jobs_unlocked()
        for job in jobs:
            if job.get("id") != job_id:
                continue
            if "queue_stage" in patch:
                stage = str(patch["queue_stage"]).strip()
                if stage not in VALID_STAGES:
                    raise ValueError(f"Invalid queue_stage: {stage}")
                job["queue_stage"] = stage
            if "notes" in patch:
                job["notes"] = str(patch["notes"])[:500]
            job["updated_at"] = _now_iso()
            _atomic_write_json(JOBS_FILE, jobs)
            return job
    return None


def delete_job(job_id: str) -> bool:
    with _LOCK:
        jobs = _load_jobs_unlocked()
        new_jobs = [j for j in jobs if j.get("id") != job_id]
        if len(new_jobs) == len(jobs):
            return False
        _atomic_write_json(JOBS_FILE, new_jobs)
        return True


def start_slice_job(
    model_rel_path: str,
    nozzle: str = "0.4",
    process: str = "0.20mm Standard @BBL H3C",
    filament: str = "Bambu PLA Basic @BBL H3C",
    overrides: dict[str, str] | None = None,
    slot_index: int | None = None,
) -> dict:
    """Create a slicing job and run scripts/slice_h3c.py asynchronously."""
    abs_model = _resolve_inside_root(model_rel_path)
    if not abs_model.is_file():
        raise FileNotFoundError(f"Model not found: {model_rel_path}")
    if abs_model.suffix.lower() not in MODEL_EXTS:
        raise ValueError(f"Unsupported model format: {abs_model.suffix}")
    if nozzle not in {"0.2", "0.4", "0.6", "0.8"}:
        raise ValueError(f"Unsupported nozzle size: {nozzle}")

    clean_overrides: dict[str, str] = {}
    if isinstance(overrides, dict):
        for k, v in overrides.items():
            kk = str(k).strip()
            vv = str(v).strip()
            if kk and vv != "":
                clean_overrides[kk] = vv

    job_id = f"job_{uuid.uuid4().hex[:8]}"
    now = _now_iso()
    # Keep distinct job output dir so previous slices aren't clobbered
    job_out_dir = OUT_DIR / "jobs" / job_id

    job = {
        "id": job_id,
        "name": abs_model.stem,
        "input_model": _rel_to_root(abs_model),
        "output_3mf": None,
        "output_3mf_bytes": 0,
        "preview_png": None,
        "machine": f"Bambu Lab H3C {nozzle} nozzle",
        "nozzle": nozzle,
        "process": process,
        "filament": filament,
        "filament_type": None,
        "filament_id": None,
        "overrides": clean_overrides,
        "status": "slicing",
        "queue_stage": "slicing",
        "prediction_s": None,
        "prediction_human": "切片中…",
        "filament_weight_g": None,
        "filament_length_m": None,
        "layer_count": None,
        "max_z_mm": None,
        "support_used": False,
        "gcode_bytes": 0,
        "source": "web",
        "slot_index": slot_index,
        "notes": "",
        "log": f"[{now}] Queued CLI slice for {abs_model.name}",
        "created_at": now,
        "updated_at": now,
    }

    with _LOCK:
        jobs = _load_jobs_unlocked()
        jobs.append(job)
        _atomic_write_json(JOBS_FILE, jobs)

    def _worker() -> None:
        cmd = [
            sys.executable,
            str(SLICE_SCRIPT),
            str(abs_model),
            "--nozzle",
            nozzle,
            "--process",
            process,
            "--filament",
            filament,
            "--output-dir",
            str(job_out_dir),
            "--no-register",
            "--json",
        ]
        for k, v in clean_overrides.items():
            cmd.extend(["--override", f"{k}={v}"])

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()
            if proc.returncode != 0:
                raise RuntimeError(stderr or stdout or f"Exited with code {proc.returncode}")
            summary = json.loads(stdout)
            if summary.get("status") != "ok":
                raise RuntimeError(stderr or stdout or "Slicer returned non-ok status.")

            with _LOCK:
                jobs = _load_jobs_unlocked()
                for item in jobs:
                    if item.get("id") == job_id:
                        item.update(
                            {
                                "output_3mf": _rel_to_root(summary.get("output_3mf")),
                                "output_3mf_bytes": summary.get("output_3mf_bytes", 0),
                                "preview_png": _rel_to_root(summary.get("preview_png")),
                                "machine": summary.get("machine", item["machine"]),
                                "process": summary.get("process", item["process"]),
                                "filament": summary.get("filament", item["filament"]),
                                "filament_type": summary.get("filament_type"),
                                "filament_id": summary.get("filament_id"),
                                "status": "sliced",
                                "queue_stage": "ready",
                                "prediction_s": summary.get("prediction_s"),
                                "prediction_human": summary.get("prediction_human"),
                                "filament_weight_g": summary.get("filament_weight_g"),
                                "filament_length_m": summary.get("filament_length_m"),
                                "layer_count": summary.get("layer_count"),
                                "max_z_mm": summary.get("max_z_mm"),
                                "support_used": bool(summary.get("support_used", False)),
                                "gcode_bytes": summary.get("gcode_bytes", 0),
                                "log": f"[{_now_iso()}] Command: {' '.join(cmd)}\n\n{stdout}",
                                "updated_at": _now_iso(),
                            }
                        )
                        break
                _atomic_write_json(JOBS_FILE, jobs)
        except Exception as exc:
            with _LOCK:
                jobs = _load_jobs_unlocked()
                for item in jobs:
                    if item.get("id") == job_id:
                        item.update(
                            {
                                "status": "failed",
                                "queue_stage": "failed",
                                "prediction_human": "失败",
                                "log": f"[{_now_iso()}] ERROR: {exc}\nCommand: {' '.join(cmd)}",
                                "updated_at": _now_iso(),
                            }
                        )
                        break
                _atomic_write_json(JOBS_FILE, jobs)

    thread = threading.Thread(target=_worker, daemon=True, name=f"slice-{job_id}")
    thread.start()
    return job


def scan_models() -> list[dict]:
    """Scan workspace root (non-recursive) and models/ (recursive) for CAD/mesh files."""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    for p in ROOT.iterdir():
        if p.is_file() and p.suffix.lower() in MODEL_EXTS and not p.name.endswith(".gcode.3mf"):
            files.append(p)
    for p in MODELS_DIR.rglob("*"):
        if p.is_file() and p.suffix.lower() in MODEL_EXTS and not p.name.endswith(".gcode.3mf"):
            files.append(p)

    # Group by stem + directory so e.g. h3c_calibration_card.step/.stl appear as one card
    groups: dict[tuple[Path, str], dict] = {}
    for p in sorted(files):
        key = (p.parent, p.stem)
        grp = groups.setdefault(
            key,
            {
                "name": p.stem,
                "folder": _rel_to_root(p.parent) or ".",
                "files": [],
                "primary_model": None,
                "formats": [],
                "cad_script": None,
                "preview_png": None,
                "total_size_bytes": 0,
                "updated_at": None,
            },
        )
        ext = p.suffix.lower()
        stat = p.stat()
        rel = _rel_to_root(p)
        grp["files"].append({"path": rel, "ext": ext, "size_bytes": stat.st_size})
        if ext not in grp["formats"]:
            grp["formats"].append(ext)
        grp["total_size_bytes"] += stat.st_size
        mtime_iso = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
        if not grp["updated_at"] or mtime_iso > grp["updated_at"]:
            grp["updated_at"] = mtime_iso

    # Attach companion script, previews, primary model, and latest slice job
    jobs = list_jobs()
    jobs_by_name: dict[str, dict] = {}
    for job in jobs:
        nm = job.get("name")
        if nm and nm not in jobs_by_name:
            jobs_by_name[nm] = job

    priority = {".step": 0, ".stp": 1, ".3mf": 2, ".stl": 3}
    models: list[dict] = []
    for (folder, stem), grp in sorted(groups.items(), key=lambda kv: kv[1]["updated_at"] or "", reverse=True):
        grp["files"].sort(key=lambda f: priority.get(f["ext"], 9))
        grp["primary_model"] = grp["files"][0]["path"]
        grp["formats"].sort(key=lambda e: priority.get(e, 9))

        script_cand = folder / f"{stem}.py"
        if script_cand.is_file():
            grp["cad_script"] = _rel_to_root(script_cand)

        latest_job = jobs_by_name.get(stem)
        preview_cands = []
        if latest_job and latest_job.get("preview_png"):
            preview_cands.append(ROOT / latest_job["preview_png"])
        preview_cands.extend(
            [
                OUT_DIR / f"{stem}_plate.png",
                folder / f"{stem}_views.png",
            ]
        )
        for cand in preview_cands:
            if cand.is_file():
                grp["preview_png"] = _rel_to_root(cand)
                break

        grp["latest_slice"] = (
            {
                "id": latest_job["id"],
                "queue_stage": latest_job["queue_stage"],
                "prediction_human": latest_job.get("prediction_human"),
                "filament_weight_g": latest_job.get("filament_weight_g"),
                "layer_count": latest_job.get("layer_count"),
                "nozzle": latest_job.get("nozzle"),
                "filament": latest_job.get("filament"),
            }
            if latest_job
            else None
        )
        models.append(grp)

    return models


def list_h3c_profiles() -> dict:
    """List official Bambu Lab H3C process and filament presets installed locally."""
    processes: list[str] = []
    filaments: list[str] = []
    if BBL_PROFILES.is_dir():
        proc_dir = BBL_PROFILES / "process"
        if proc_dir.is_dir():
            for p in sorted(proc_dir.glob("*H3C*.json")):
                if "template" in p.name.lower():
                    continue
                processes.append(p.stem)
        fil_dir = BBL_PROFILES / "filament"
        if fil_dir.is_dir():
            for p in sorted(fil_dir.glob("*H3C*.json")):
                if "template" in p.name.lower():
                    continue
                filaments.append(p.stem)
    return {
        "nozzles": ["0.2", "0.4", "0.6", "0.8"],
        "processes": processes or ["0.20mm Standard @BBL H3C"],
        "filaments": filaments or ["Bambu PLA Basic @BBL H3C"],
    }
