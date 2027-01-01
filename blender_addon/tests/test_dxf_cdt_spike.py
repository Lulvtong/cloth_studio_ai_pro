"""M1 DXF-AAMA subset + constrained Delaunay spike tests.

Runs the reproducible `cloth_engine --dxf-spike` command on sample DXF files
and checks area/orientation/triangulation evidence plus failure handling.

Usage: python blender_addon/tests/test_dxf_cdt_spike.py [path/to/cloth_engine]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = Path(__file__).resolve().parents[1]
DXF_DIR = ROOT / "examples" / "garment" / "dxf"


def resolve_engine() -> str:
    if len(sys.argv) > 1:
        return sys.argv[1]
    if os.environ.get("CSP_ENGINE"):
        return os.environ["CSP_ENGINE"]
    tag = "linux-x64" if not sys.platform.startswith("win") else "windows-x64"
    bundled = ADDON_DIR / "bin" / tag / ("cloth_engine.exe" if sys.platform.startswith("win") else "cloth_engine")
    if bundled.is_file():
        return str(bundled)
    return str(ROOT / "engine" / "build-linux" / "bin" / "cloth_engine")


def run_spike(engine: str, path: Path, extra: list[str] | None = None) -> tuple[int, dict, str]:
    cmd = [engine, "--dxf-spike", str(path)] + (extra or [])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    try:
        data = json.loads(proc.stdout)
    except Exception:
        data = {}
    return proc.returncode, data, proc.stderr


def main() -> int:
    engine = resolve_engine()
    results = {}

    # 1. Rectangle + CW hole, metres (LWPOLYLINE).
    code, data, err = run_spike(engine, DXF_DIR / "rect_with_hole.dxf")
    assert code == 0 and data.get("ok") and data.get("triangulation_ok"), (code, data, err)
    assert data["unit_scale_to_m"] == 1.0 and data["units_found"] is True, data
    piece = data["pieces"][0]
    assert piece["hole_count"] == 1 and piece["notch_count"] == 1, piece
    assert piece["grainline_count"] == 1 and piece["internal_line_count"] == 1 and piece["sew_line_count"] == 1, piece
    tri = piece["triangulation"]
    assert abs(tri["area_expected_m2"] - 0.84) < 1e-9, tri
    assert tri["area_error_m2"] <= 1e-9 and tri["triangle_count"] == 8, tri
    assert tri["unconstrained_delaunay_ok"] is True and tri["min_angle_deg"] > 15.0, tri
    results["rect_with_hole"] = data
    print(f"[PASS] rect_with_hole: area={tri['area_triangulated_m2']:.4f} m2, "
          f"tris={tri['triangle_count']}, min_angle={tri['min_angle_deg']:.2f} deg")

    # 2. Concave L-shape, metres; Lawson flips must make triangulation unconstrained-Delaunay.
    code, data, err = run_spike(engine, DXF_DIR / "concave_piece.dxf")
    assert code == 0 and data.get("ok") and data.get("triangulation_ok"), (code, data, err)
    tri = data["pieces"][0]["triangulation"]
    assert abs(tri["area_expected_m2"] - 0.64) < 1e-9, tri
    assert tri["area_error_m2"] <= 1e-9 and tri["triangle_count"] == 4, tri
    assert tri["flips"] >= 1 and tri["unconstrained_delaunay_ok"] is True, tri
    assert tri["min_angle_deg"] > 20.0, tri
    results["concave_piece"] = data
    print(f"[PASS] concave_piece: area={tri['area_triangulated_m2']:.4f} m2, "
          f"tris={tri['triangle_count']}, flips={tri['flips']}, min_angle={tri['min_angle_deg']:.2f} deg")

    # 3. Legacy POLYLINE+VERTEX+SEQEND in millimetres.
    code, data, err = run_spike(engine, DXF_DIR / "legacy_polyline_mm.dxf")
    assert code == 0 and data.get("ok") and data.get("triangulation_ok"), (code, data, err)
    assert data["unit_scale_to_m"] == 0.001 and data["units_found"] is True, data
    piece = data["pieces"][0]
    assert piece["internal_line_count"] == 1 and piece["notch_count"] == 1, piece
    tri = piece["triangulation"]
    assert abs(tri["area_expected_m2"] - 0.02) < 1e-9, tri
    assert tri["area_error_m2"] <= 1e-9 and tri["triangle_count"] == 2, tri
    results["legacy_polyline_mm"] = data
    print(f"[PASS] legacy_polyline_mm: area={tri['area_triangulated_m2']:.4f} m2, "
          f"unit_scale={data['unit_scale_to_m']}")

    # 4. Output is reproducible and --out writes the same JSON.
    code2, data2, _ = run_spike(engine, DXF_DIR / "rect_with_hole.dxf")
    assert code2 == 0 and data2 == results["rect_with_hole"], "dxf-spike output is not deterministic"
    with tempfile.TemporaryDirectory(prefix="csp_dxf_") as td:
        out_path = Path(td) / "spike.json"
        code3, stdout3, _ = run_spike(engine, DXF_DIR / "rect_with_hole.dxf", ["--out", str(out_path)])
        assert code3 == 0 and out_path.is_file(), (code3, stdout3)
        assert json.loads(out_path.read_text(encoding="utf-8")) == data2
    print("[PASS] dxf-spike output deterministic and --out matches stdout JSON")

    with tempfile.TemporaryDirectory(prefix="csp_dxf_") as td:
        tmp = Path(td)

        # 5. Open layer-1 polyline is rejected with exit code 2.
        bad = tmp / "bad_open_outline.dxf"
        bad.write_text("\n".join([
            "0", "SECTION", "2", "ENTITIES",
            "0", "LWPOLYLINE", "8", "1", "90", "3", "70", "0",
            "10", "0", "20", "0", "10", "1", "20", "0", "10", "1", "20", "1",
            "0", "ENDSEC", "0", "EOF", "",
        ]), encoding="utf-8")
        code, data, _ = run_spike(engine, bad)
        assert code == 2 and data.get("ok") is False and data.get("error"), (code, data)
        assert "closed" in data["error"].lower(), data
        print("[PASS] open layer-1 outline rejected with explicit error")

        # 6. Unsupported entity is ignored and reported in warnings.
        warn = tmp / "unsupported_entity.dxf"
        warn.write_text("\n".join([
            "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "6", "0", "ENDSEC",
            "0", "SECTION", "2", "ENTITIES",
            "0", "LWPOLYLINE", "8", "1", "90", "4", "70", "1",
            "10", "0", "20", "0", "10", "0.5", "20", "0", "10", "0.5", "20", "0.5", "10", "0", "20", "0.5",
            "0", "CIRCLE", "8", "0", "10", "0.2", "20", "0.2", "40", "0.05",
            "0", "ENDSEC", "0", "EOF", "",
        ]), encoding="utf-8")
        code, data, _ = run_spike(engine, warn)
        assert code == 0 and data.get("ok"), (code, data)
        assert data["ignored_entities"] == 1 and any("CIRCLE" in w for w in data["warnings"]), data
        print("[PASS] unsupported CIRCLE ignored with warning")

    print("DXF_CDT_SPIKE_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
