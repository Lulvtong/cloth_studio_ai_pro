"""M1 GarmentDocument v1 contract tests.

Validates the frozen minimal schema and sample document with both:
  1. Python jsonschema (structural/type/range constraints), and
  2. the C++ validator `cloth_engine --validate-garment` (geometry/cross references).

Usage: python blender_addon/tests/test_garment_schema.py [path/to/cloth_engine]
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "garment_document_v1.schema.json"
EXAMPLE_PATH = ROOT / "examples" / "garment" / "rect_two_piece_v1.json"

try:
    from jsonschema import Draft202012Validator
except Exception as exc:  # pragma: no cover
    print(f"[FAIL] jsonschema unavailable: {exc}")
    sys.exit(2)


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


def validate_cpp(engine: str, doc_path: Path) -> dict:
    proc = subprocess.run([engine, "--validate-garment", str(doc_path)],
                          capture_output=True, text=True, timeout=30)
    if proc.returncode not in (0, 2):
        raise AssertionError(f"C++ validator crashed ({proc.returncode}): {proc.stderr}")
    result = json.loads(proc.stdout)
    result["_exit_code"] = proc.returncode
    return result


def validate_schema(schema: dict, doc: dict) -> list:
    return [f"{e.json_path}: {e.message}" for e in Draft202012Validator(schema).iter_errors(doc)]


def write_doc(doc: dict, tmp: Path, name: str) -> Path:
    path = tmp / name
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main() -> int:
    engine = resolve_engine()
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    doc = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)

    # 1. Golden sample passes both validators.
    errs = validate_schema(schema, doc)
    assert not errs, f"schema rejected golden example: {errs}"
    res = validate_cpp(engine, EXAMPLE_PATH)
    assert res["ok"] is True and res["_exit_code"] == 0, res
    assert res["schema"] == "csp.garment/v1", res
    assert res["garment_id"] == "rect_two_piece_demo", res
    assert res["counts"] == {"fabrics": 1, "pieces": 2, "seams": 1, "pins": 1}, res
    assert res["errors"] == [] and res["warnings"] == [], res
    print("[PASS] golden example passes jsonschema and C++ validator:", res["counts"])

    with tempfile.TemporaryDirectory(prefix="csp_garment_") as td:
        tmp = Path(td)

        # 2. Wrong schema id: both validators reject.
        bad = copy.deepcopy(doc)
        bad["schema"] = "csp.garment/v0"
        p = write_doc(bad, tmp, "bad_schema.json")
        assert validate_schema(schema, bad), "jsonschema should reject wrong schema id"
        r = validate_cpp(engine, p)
        assert r["ok"] is False and r["_exit_code"] == 2, r
        assert any("schema" in e["path"] for e in r["errors"]), r
        print("[PASS] wrong schema id rejected")

        # 3. Unknown fabric_id: JSON Schema cannot check cross-ref; C++ must reject.
        bad = copy.deepcopy(doc)
        bad["pieces"][0]["fabric_id"] = "missing_fabric"
        assert not validate_schema(schema, bad), "JSON Schema should not check cross-references"
        r = validate_cpp(engine, write_doc(bad, tmp, "bad_fabric.json"))
        assert r["ok"] is False and any("fabric_id" in e["path"] for e in r["errors"]), r
        print("[PASS] unknown fabric_id rejected by C++ validator")

        # 4. Clockwise outline: structural schema passes, geometric C++ check rejects.
        bad = copy.deepcopy(doc)
        bad["pieces"][0]["pattern"]["outline"] = list(reversed(bad["pieces"][0]["pattern"]["outline"]))
        assert not validate_schema(schema, bad), "JSON Schema is not expected to compute polygon orientation"
        r = validate_cpp(engine, write_doc(bad, tmp, "bad_outline.json"))
        assert r["ok"] is False and any("counter-clockwise" in e["message"] for e in r["errors"]), r
        print("[PASS] clockwise outline rejected by C++ validator")

        # 5. Pin index out of range: structural schema passes, C++ rejects.
        bad = copy.deepcopy(doc)
        bad["pins"][0]["vertex_indices"] = [0, 99]
        assert not validate_schema(schema, bad), "JSON Schema does not know mesh length"
        r = validate_cpp(engine, write_doc(bad, tmp, "bad_pin.json"))
        assert r["ok"] is False and any("vertex_indices" in e["path"] for e in r["errors"]), r
        print("[PASS] out-of-range pin index rejected by C++ validator")

        # 6. Rest length mismatch produces a warning but stays valid.
        warn = copy.deepcopy(doc)
        warn["seams"][0]["rest_length_m"] = 3.0
        r = validate_cpp(engine, write_doc(warn, tmp, "warn_rest.json"))
        assert r["ok"] is True and r["_exit_code"] == 0, r
        assert any("rest_length_m" in w["path"] for w in r["warnings"]), r
        print("[PASS] rest_length_m mismatch reported as warning without rejecting")

        # 7. Unknown extra fields are tolerated (forward compatibility).
        extra = copy.deepcopy(doc)
        extra["future_field"] = {"anything": [1, 2, 3]}
        extra["pieces"][0]["future_piece_field"] = True
        assert not validate_schema(schema, extra), "schema should allow forward-compatible extra fields"
        r = validate_cpp(engine, write_doc(extra, tmp, "extra_fields.json"))
        assert r["ok"] is True and r["_exit_code"] == 0, r
        print("[PASS] unknown fields tolerated for forward compatibility")

    print("GARMENT_SCHEMA_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
