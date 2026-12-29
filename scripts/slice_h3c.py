#!/usr/bin/env python3
"""Headless Bambu Studio CLI slicer wrapper for Bambu Lab H3C.

Features:
- Accepts .step / .stp (auto-converted via GemCAD build123d venv), .stl, .obj, .3mf, etc.
- Recursively flattens Bambu Studio profile `inherits` and `include` JSON chains so
  real H3C start/end/toolchange G-code and filament density/IDs are preserved.
- Supports repeatable `--override KEY=VALUE` process overrides for rapid AI iterations.
- Keeps Bambu Studio's G-code conflict checks enabled (never passes --no-check).
- Extracts `Metadata/plate_1.png` and parses structured slice metrics (time, weight,
  filament length, layer count) with optional `--json` stdout output.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BAMBU_CLI = Path(
    os.environ.get("BAMBU_STUDIO_CLI", "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio")
).expanduser()
BAMBU_DATADIR = Path(
    os.environ.get("BAMBU_STUDIO_DATADIR", str(Path.home() / "Library/Application Support/BambuStudio"))
).expanduser()
BBL_PROFILES = Path(
    os.environ.get(
        "BAMBU_PROFILES_DIR",
        "/Applications/BambuStudio.app/Contents/Resources/profiles/BBL",
    )
).expanduser()
PROFILE_DIRS = [
    BBL_PROFILES / "machine",
    BBL_PROFILES / "process",
    BBL_PROFILES / "filament",
]
DEFAULT_OUT_DIR = PROJECT_ROOT / "out"


def _find_cad_python() -> Path:
    """Resolve Python executable containing `build123d` for optional STEP -> STL conversion."""
    env_candidates = [
        os.environ.get("CAD_PYTHON", ""),
        os.environ.get("GEMCAD_OPENSOURCE_PYTHON", ""),
    ]
    for raw in env_candidates:
        if raw.strip():
            cand = Path(raw.strip()).expanduser()
            if cand.is_file():
                return cand

    home = Path.home()
    known_venvs = [
        home / ".gemini/antigravity/plugin_data/cad/venv/bin/python",
        home / ".cache/gemcad/venv/bin/python",
        PROJECT_ROOT / ".venv/bin/python",
    ]
    for cand in known_venvs:
        if cand.is_file():
            return cand

    return Path(sys.executable)


def _find_profile_json(spec: str, preferred_subdir: str) -> Path:
    """Resolve a profile name (with/without .json) or explicit file path."""
    cand = Path(spec).expanduser()
    if cand.is_file():
        return cand.resolve()

    name = spec if spec.endswith(".json") else f"{spec}.json"
    search_order = [BBL_PROFILES / preferred_subdir] + [
        d for d in PROFILE_DIRS if d.name != preferred_subdir
    ]
    for directory in search_order:
        path = directory / name
        if path.is_file():
            return path.resolve()

    raise FileNotFoundError(
        f"Profile '{spec}' not found under {BBL_PROFILES / preferred_subdir} or as a file path."
    )


def _flatten_profile(path: Path, _seen: set[Path] | None = None) -> dict:
    """Recursively merge `inherits` -> `include` -> self, matching Bambu Studio precedence."""
    seen = set() if _seen is None else _seen
    resolved = path.resolve()
    if resolved in seen:
        return {}
    seen.add(resolved)

    data = json.loads(resolved.read_text(encoding="utf-8"))
    merged: dict = {}

    # 1. Lowest priority: parent `inherits` chain
    parent_name = data.get("inherits")
    if isinstance(parent_name, str) and parent_name.strip():
        try:
            parent_path = _find_profile_json(parent_name.strip(), resolved.parent.name)
            merged.update(_flatten_profile(parent_path, seen))
        except FileNotFoundError:
            pass

    # 2. Middle priority: `include` template files in order
    includes = data.get("include")
    if isinstance(includes, list):
        for inc in includes:
            if isinstance(inc, str) and inc.strip():
                try:
                    inc_path = _find_profile_json(inc.strip(), resolved.parent.name)
                    merged.update(_flatten_profile(inc_path, seen))
                except FileNotFoundError:
                    pass

    # 3. Highest priority: fields defined directly on this profile
    merged.update(data)
    merged.pop("inherits", None)
    merged.pop("include", None)
    return merged


def _convert_step_to_stl(step_path: Path, out_stl: Path) -> None:
    """Convert .step/.stp to .stl via build123d."""
    cad_python = _find_cad_python()
    code = (
        "import sys\n"
        "from build123d import import_step, export_stl\n"
        "shape = import_step(sys.argv[1])\n"
        "export_stl(shape, sys.argv[2])\n"
    )
    proc = subprocess.run(
        [str(cad_python), "-c", code, str(step_path), str(out_stl)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0 or not out_stl.is_file():
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(
            f"STEP->STL conversion failed using '{cad_python}' (exit {proc.returncode}). "
            f"Install `build123d` or set CAD_PYTHON=/path/to/python with build123d.\n{detail}"
        )


def _apply_overrides(profile: dict, overrides: list[str]) -> dict[str, str]:
    """Apply repeatable KEY=VALUE overrides to the flattened process JSON."""
    applied: dict[str, str] = {}
    for item in overrides:
        if "=" not in item:
            raise ValueError(f"Invalid override '{item}'; expected KEY=VALUE.")
        key, raw_val = item.split("=", 1)
        key = key.strip()
        val = raw_val.strip()
        if not key:
            raise ValueError(f"Invalid override '{item}'; key cannot be empty.")

        existing = profile.get(key)
        if isinstance(existing, list):
            if val.startswith("["):
                profile[key] = json.loads(val)
            else:
                profile[key] = [v.strip() for v in val.split(",")]
        else:
            profile[key] = val
        applied[key] = val
    return applied


def _format_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "unknown"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    return f"{m}m {s}s"


def _parse_3mf_metrics(gcode_3mf: Path, preview_out: Path) -> dict:
    """Extract slice metrics and plate_1.png preview from a sliced .gcode.3mf."""
    metrics: dict = {
        "prediction_s": None,
        "prediction_human": "unknown",
        "filament_weight_g": None,
        "filament_length_m": None,
        "layer_count": None,
        "max_z_mm": None,
        "support_used": None,
        "filament_type": None,
        "filament_id": None,
        "printer_model": None,
        "preview_png": None,
        "gcode_present": False,
        "gcode_bytes": 0,
    }

    with zipfile.ZipFile(gcode_3mf, "r") as zf:
        names = set(zf.namelist())

        if "Metadata/plate_1.png" in names:
            preview_out.write_bytes(zf.read("Metadata/plate_1.png"))
            metrics["preview_png"] = str(preview_out)

        if "Metadata/project_settings.config" in names:
            try:
                cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
                metrics["printer_model"] = cfg.get("printer_model")
            except Exception:
                pass

        if "Metadata/slice_info.config" in names:
            xml_text = zf.read("Metadata/slice_info.config").decode("utf-8", "replace")
            root = ET.fromstring(xml_text)
            plate = root.find("plate")
            if plate is not None:
                for meta in plate.findall("metadata"):
                    k = meta.attrib.get("key")
                    v = meta.attrib.get("value", "")
                    if k == "prediction" and v:
                        metrics["prediction_s"] = int(float(v))
                        metrics["prediction_human"] = _format_duration(metrics["prediction_s"])
                    elif k == "weight" and v:
                        metrics["filament_weight_g"] = float(v)
                    elif k == "support_used":
                        metrics["support_used"] = v.lower() == "true"

                fil = plate.find("filament")
                if fil is not None:
                    if fil.attrib.get("used_m"):
                        metrics["filament_length_m"] = float(fil.attrib["used_m"])
                    if fil.attrib.get("used_g") and metrics["filament_weight_g"] is None:
                        metrics["filament_weight_g"] = float(fil.attrib["used_g"])
                    metrics["filament_type"] = fil.attrib.get("type") or None
                    metrics["filament_id"] = fil.attrib.get("tray_info_idx") or None

        if "Metadata/plate_1.gcode" in names:
            info = zf.getinfo("Metadata/plate_1.gcode")
            metrics["gcode_present"] = info.file_size > 0
            metrics["gcode_bytes"] = info.file_size
            header = zf.read("Metadata/plate_1.gcode")[:8192].decode("utf-8", "replace")

            m_layers = re.search(r";\s*total layer number:\s*(\d+)", header)
            if m_layers:
                metrics["layer_count"] = int(m_layers.group(1))
            m_z = re.search(r";\s*max_z_height:\s*([0-9.]+)", header)
            if m_z:
                metrics["max_z_mm"] = float(m_z.group(1))

    return metrics


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Slice CAD models headlessly for Bambu Lab H3C via BambuStudio CLI."
    )
    parser.add_argument("input_model", help="Path to .step/.stp/.stl/.obj/.3mf file")
    parser.add_argument(
        "--nozzle",
        choices=("0.2", "0.4", "0.6", "0.8"),
        default="0.4",
        help="H3C nozzle diameter in mm (default: 0.4)",
    )
    parser.add_argument(
        "--process",
        default="0.20mm Standard @BBL H3C",
        help="Process profile name or JSON path (default: '0.20mm Standard @BBL H3C')",
    )
    parser.add_argument(
        "--filament",
        default="Bambu PLA Basic @BBL H3C",
        help="Filament profile name or JSON path (default: 'Bambu PLA Basic @BBL H3C')",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUT_DIR),
        help=f"Output directory (default: {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--override",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Repeatable process override, e.g. --override sparse_infill_density=25%%",
    )
    parser.add_argument(
        "--arrange",
        type=int,
        choices=(0, 1),
        default=1,
        help="Auto-arrange objects on build plate (default: 1)",
    )
    parser.add_argument(
        "--orient",
        type=int,
        choices=(0, 1),
        default=0,
        help="Auto-orient objects before slicing (default: 0)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit machine-readable JSON summary to stdout",
    )
    parser.add_argument(
        "--no-register",
        action="store_true",
        help="Do not auto-register the finished slice job into dashboard/data/jobs.json",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if not BAMBU_CLI.is_file():
        print(f"Error: BambuStudio CLI not found at {BAMBU_CLI}", file=sys.stderr)
        return 1

    input_path = Path(args.input_model).expanduser().resolve()
    if not input_path.is_file():
        print(f"Error: Input model not found: {input_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = input_path.stem
    gcode_3mf_name = f"{stem}.gcode.3mf"
    gcode_3mf_path = out_dir / gcode_3mf_name
    slicedata_dir = out_dir / f"{stem}_slicedata"
    preview_png_path = out_dir / f"{stem}_plate.png"

    if slicedata_dir.exists():
        shutil.rmtree(slicedata_dir)
    slicedata_dir.mkdir(parents=True, exist_ok=True)

    machine_name = f"Bambu Lab H3C {args.nozzle} nozzle"
    machine_src = _find_profile_json(machine_name, "machine")
    process_src = _find_profile_json(args.process, "process")
    filament_src = _find_profile_json(args.filament, "filament")

    machine_flat = _flatten_profile(machine_src)
    process_flat = _flatten_profile(process_src)
    filament_flat = _flatten_profile(filament_src)
    applied_overrides = _apply_overrides(process_flat, args.override)

    with tempfile.TemporaryDirectory(prefix="slice_h3c_") as tmp_str:
        tmp_dir = Path(tmp_str)
        machine_json = tmp_dir / "machine.json"
        process_json = tmp_dir / "process.json"
        filament_json = tmp_dir / "filament.json"
        machine_json.write_text(json.dumps(machine_flat, ensure_ascii=False), encoding="utf-8")
        process_json.write_text(json.dumps(process_flat, ensure_ascii=False), encoding="utf-8")
        filament_json.write_text(json.dumps(filament_flat, ensure_ascii=False), encoding="utf-8")

        model_for_slicer = input_path
        converted_from_step = False
        if input_path.suffix.lower() in {".step", ".stp"}:
            tmp_stl = tmp_dir / f"{stem}.stl"
            _convert_step_to_stl(input_path, tmp_stl)
            model_for_slicer = tmp_stl
            converted_from_step = True

        cmd = [
            str(BAMBU_CLI),
            "--datadir",
            str(BAMBU_DATADIR),
            "--load-settings",
            f"{machine_json};{process_json}",
            "--load-filaments",
            str(filament_json),
            "--arrange",
            str(args.arrange),
            "--orient",
            str(args.orient),
            "--ensure-on-bed",
            "--slice",
            "0",
            "--outputdir",
            str(out_dir),
            "--export-3mf",
            gcode_3mf_name,
            "--export-slicedata",
            str(slicedata_dir),
            "--debug",
            "2",
            str(model_for_slicer),
        ]

        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not gcode_3mf_path.is_file():
            err = (proc.stderr or "") + "\n" + (proc.stdout or "")
            print(f"Error: BambuStudio CLI failed (exit {proc.returncode}):\n{err.strip()}", file=sys.stderr)
            return proc.returncode or 1

    metrics = _parse_3mf_metrics(gcode_3mf_path, preview_png_path)
    summary = {
        "status": "ok" if metrics["gcode_present"] else "error",
        "input_model": str(input_path),
        "converted_from_step": converted_from_step,
        "output_3mf": str(gcode_3mf_path),
        "output_3mf_bytes": gcode_3mf_path.stat().st_size,
        "slicedata_dir": str(slicedata_dir),
        "machine": machine_flat.get("name", machine_name),
        "process": process_flat.get("name", args.process),
        "filament": filament_flat.get("name", args.filament),
        "overrides": applied_overrides,
        **metrics,
    }

    if metrics["gcode_present"] and not args.no_register:
        try:
            project_root = Path(__file__).resolve().parent.parent
            if str(project_root) not in sys.path:
                sys.path.insert(0, str(project_root))
            from dashboard.state import register_slice_job

            reg = register_slice_job(summary, source="cli")
            summary["job_id"] = reg.get("id")
        except Exception as exc:
            print(f"Warning: failed to register slice job in dashboard: {exc}", file=sys.stderr)

    if args.emit_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"Sliced OK -> {summary['output_3mf']} ({summary['output_3mf_bytes']:,} bytes)")
        print(f"  Machine  : {summary['machine']} (model={summary['printer_model']})")
        print(f"  Process  : {summary['process']}")
        print(f"  Filament : {summary['filament']} (id={summary['filament_id']}, type={summary['filament_type']})")
        if applied_overrides:
            print(f"  Overrides: {applied_overrides}")
        print(f"  Time     : {summary['prediction_human']} ({summary['prediction_s']} s)")
        print(f"  Filament : {summary['filament_weight_g']} g / {summary['filament_length_m']} m")
        print(f"  Layers   : {summary['layer_count']} (max Z = {summary['max_z_mm']} mm)")
        print(f"  Support  : {summary['support_used']}")
        if summary["preview_png"]:
            print(f"  Preview  : {summary['preview_png']}")

    return 0 if metrics["gcode_present"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
