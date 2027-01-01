"""v0.9.0 property tests for runtime animated-collider + pin-follow scheduling.

Runs without Blender by loading blender_addon/runtime.py with a minimal bpy
stub. This directly exercises the code that used to skip all collider mesh
updates while the Blender timeline was playing and that left pins fixed at
their initial world coordinates.
"""
from __future__ import annotations

import importlib
import math
import sys
import types
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = ROOT / "blender_addon"


# ---------------------------------------------------------------------------
# Minimal mathutils.Matrix stand-in (only what runtime._engine_delta_matrix uses)
# ---------------------------------------------------------------------------
class _FakeMatrix:
    def __init__(self, rows):
        self.rows = [[float(v) for v in row] for row in rows]

    def __matmul__(self, other):
        a = np.asarray(self.rows, dtype=np.float64)
        b = np.asarray(other.rows, dtype=np.float64)
        return _FakeMatrix(a @ b)

    def inverted(self):
        a = np.asarray(self.rows, dtype=np.float64)
        # affine 4x4 inverse; fall back to pseudoinverse for safety
        try:
            inv = np.linalg.inv(a)
        except np.linalg.LinAlgError:
            inv = np.linalg.pinv(a)
        return _FakeMatrix(inv.tolist())

    def __iter__(self):
        return iter(self.rows)

    def __array__(self, dtype=None):
        return np.asarray(self.rows, dtype=dtype or np.float64)

    def __getitem__(self, item):
        if isinstance(item, tuple):
            r, c = item
            return self.rows[r][c]
        return self.rows[item]


def _install_stubs():
    """Install fake bpy + mathutils so runtime.py imports without Blender."""
    if "blender_addon.runtime" in sys.modules:
        return sys.modules["blender_addon.runtime"]
    bpy = types.ModuleType("bpy")
    bpy.app = types.SimpleNamespace(
        timers=types.SimpleNamespace(is_registered=lambda f: False, register=lambda *a, **k: None),
        version=(5, 2, 6),
    )
    bpy.data = types.SimpleNamespace(
        objects={},
        collections=types.SimpleNamespace(get=lambda name: None),
    )
    bpy.context = types.SimpleNamespace()
    bpy.path = types.SimpleNamespace(abspath=lambda p: p)
    bpy.types = types.SimpleNamespace()
    sys.modules["bpy"] = bpy
    if "mathutils" not in sys.modules:
        mu = types.ModuleType("mathutils")
        mu.Matrix = _FakeMatrix
        mu.Vector = tuple
        sys.modules["mathutils"] = mu
    pkg = sys.modules.get("blender_addon")
    if pkg is None:
        pkg = types.ModuleType("blender_addon")
        pkg.__path__ = [str(ADDON_DIR)]
        sys.modules["blender_addon"] = pkg
    return importlib.import_module("blender_addon.runtime")


class _FakeVerts:
    def __init__(self, coords):
        self.coords = np.asarray(coords, dtype=np.float32).reshape(-1, 3)

    def __len__(self):
        return int(self.coords.shape[0])

    def foreach_get(self, _attr, out):
        flat = self.coords.ravel()
        out[:] = flat[: len(out)]


class _FakeMesh:
    def __init__(self, coords):
        self.vertices = _FakeVerts(coords)
        self.shape_keys = None


class _FakePoseBone:
    def __init__(self, angle):
        self.matrix = [
            [math.cos(angle), -math.sin(angle), 0.0, 0.0],
            [math.sin(angle), math.cos(angle), 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]


class _FakeArmature:
    def __init__(self, angle):
        self.pose = types.SimpleNamespace(bones=[_FakePoseBone(angle)])


class _FakeMod:
    def __init__(self, arm):
        self.type = "ARMATURE"
        self.object = arm


class _FakeObj:
    def __init__(self, name, local_coords, matrix_rows=None, arm=None):
        self.name = name
        self.type = "MESH"
        self.data = _FakeMesh(local_coords)
        self.matrix_world = _FakeMatrix(matrix_rows or np.eye(4).tolist())
        self.modifiers = [_FakeMod(arm)] if arm is not None else []

    def evaluated_get(self, _depsgraph):
        return self

    def to_mesh(self):
        return self.data

    def to_mesh_clear(self):
        pass


class _FakeViewLayer:
    def update(self):
        pass


class _FakeScene:
    def __init__(self, frame=0):
        self.frame_current = frame
        self.frame_start = 0
        self.frame_end = 60


class _FakeContext:
    def __init__(self, scene):
        self.scene = scene
        self.view_layer = _FakeViewLayer()

    def evaluated_depsgraph_get(self):
        return self


class _FakeColl:
    def __init__(self, objs):
        self.all_objects = list(objs)


class _FakeProps:
    def __init__(self, coll, pin_follow=True):
        self.collision_collection = coll
        self.cloth_collection = None
        self.cloth_object = None
        self.enable_pins = True
        self.pin_follow_collider = pin_follow


class _FakeClient:
    def __init__(self):
        self.connected = True
        self.scene_id = "fake_scene"
        self.state = "RUNNING"


def _engine_coords(local_coords, matrix_rows):
    mat = np.asarray(matrix_rows, dtype=np.float64)
    co = np.asarray(local_coords, dtype=np.float64).reshape(-1, 3)
    world = co @ mat[:3, :3].T + mat[:3, 3]
    eng = np.empty_like(world)
    eng[:, 0] = world[:, 0]
    eng[:, 1] = world[:, 2]
    eng[:, 2] = -world[:, 1]
    return eng.astype(np.float32)


def run_case(seed: int) -> dict:
    runtime = _install_stubs()
    rng = np.random.default_rng(1000 + int(seed))
    # A small skinned character stand-in: 6x4 vertex sheet in the XZ plane.
    # Sheet stands vertically in Blender world XZ (y=0), spanning z=-0.25..0.25.
    base_local = np.array(
        [[x, 0.0, z] for z in np.linspace(-0.25, 0.25, 4) for x in np.linspace(-0.3, 0.3, 6)],
        dtype=np.float32,
    )
    arm = _FakeArmature(0.0)
    collider = _FakeObj("Body", base_local.copy(), arm=arm)
    coll = _FakeColl([collider])
    props = _FakeProps(coll, pin_follow=True)
    scene = _FakeScene(frame=1)
    ctx = _FakeContext(scene)
    client = _FakeClient()

    # Skirt cloth: top row pins sit 3 cm outside the "waist" skin.
    n_cloth = 48
    cloth_rest = np.zeros((n_cloth, 3), dtype=np.float32)
    cloth_rest[:, 0] = rng.uniform(-0.32, 0.32, n_cloth)
    cloth_rest[:, 1] = rng.uniform(0.0, 0.25, n_cloth)   # Blender y (depth offset)
    cloth_rest[:, 2] = rng.uniform(-0.4, 0.25, n_cloth)  # Blender z (height)
    pin_indices = sorted(rng.choice(n_cloth, size=8, replace=False).tolist())
    # Pin cloth points 3 cm outside the collider skin so bindings stay within 0.35 m.
    for k, pi in enumerate(pin_indices):
        bp = base_local[(k * 3) % len(base_local)]
        cloth_rest[pi] = [float(bp[0]), float(bp[1] + 0.03), float(bp[2])]
    scene_payload = {"pins": [{"indices": pin_indices, "mode": "fixed"}]}
    initial_mesh = [{
        "id": "collection:Body",
        "name": "Body",
        "positions": _engine_coords(base_local, np.eye(4)).ravel().tolist(),
    }]
    runtime._setup_collider_follow(initial_mesh, cloth_rest.ravel().tolist(), scene_payload)
    runtime.reset_collider_tracking(ctx, props)
    # reset_collider_tracking resets sigs; follow state must stay bound.
    runtime._collider_rest_positions["Body"] = _engine_coords(base_local, np.eye(4))
    runtime._collider_current_positions["Body"] = _engine_coords(base_local, np.eye(4)).copy()

    tasks = []
    orig_enqueue = runtime._enqueue_sync
    orig_playing = runtime._animation_playing

    def capture(kind, cl, payload):
        if kind == "deform":
            payload = {"colliders": {e["id"]: e for e in payload.get("colliders", [])},
                       "pin_targets": payload.get("pin_targets")}
        tasks.append((kind, payload))

    runtime._enqueue_sync = capture
    runtime._animation_playing = lambda _ctx=None: True
    try:
        # Animate: every frame shifts the collider skin in engine world space by a
        # seeded translation in Z (world Y) plus X, and rotates one pose bone.
        base_translation = rng.uniform(0.08, 0.2) * np.array([rng.choice([-1.0, 1.0]), 0.0, rng.uniform(-0.3, 0.3)])
        deltas = []
        pin_targets_seen = []
        deform_positions = []
        for step in range(4):
            scene.frame_current += 1
            delta_world = base_translation * (step + 1) * 0.5  # Blender world x, y, z
            # world shift in Blender coords (x, y=0, z): convert to our sheet plane:
            # sheet lies in XZ; use X shift and sheet-plane Z shift = blender Z.
            matrix_rows = np.eye(4)
            matrix_rows[0, 3] = float(delta_world[0])
            matrix_rows[2, 3] = float(delta_world[2])
            collider.matrix_world = _FakeMatrix(matrix_rows.tolist())
            arm.pose.bones[0] = _FakePoseBone(0.15 * (step + 1) * (1 if seed % 2 == 0 else -1))
            tasks.clear()
            n = runtime.sync_moving_colliders(ctx, props, client)
            assert n >= 1, f"seed={seed} frame {step}: animated collider produced no update"
            defer = [t for t in tasks if t[0] == "deform"]
            assert defer, f"seed={seed} frame {step}: expected deform task, got {[t[0] for t in tasks]}"
            payload = defer[-1][1]
            entries = list(payload["colliders"].values())
            assert len(entries) == 1 and entries[0]["id"] == "collection:Body", entries
            expected = _engine_coords(base_local, matrix_rows)
            got = np.asarray(entries[0]["positions"], dtype=np.float32).reshape(-1, 3)
            assert got.shape == expected.shape, (got.shape, expected.shape)
            assert float(np.abs(got - expected).max()) < 1e-4, "deform positions mismatch"
            deform_positions.append(got.copy())
            pins = payload.get("pin_targets")
            assert pins is not None, f"seed={seed} frame {step}: pin_targets missing"
            pins = np.asarray(pins, dtype=np.float32).reshape(-1, 3)
            assert pins.shape[0] == len(pin_indices), (pins.shape, len(pin_indices))
            rest_pins = cloth_rest[pin_indices]
            # Engine-space displacement of the world translation.
            eng_delta = np.array([delta_world[0], delta_world[2], 0.0], dtype=np.float32)
            err = float(np.abs((pins - rest_pins) - eng_delta[None, :]).max())
            assert err < 2e-3, f"seed={seed} frame {step}: pins did not follow whole-body translation, err={err}"
            pin_targets_seen.append(pins.copy())
        # Consecutive frames must actually carry different collider & pin arrays.
        assert float(np.abs(deform_positions[-1] - deform_positions[0]).max()) > 0.02
        moved_pin = float(np.abs(pin_targets_seen[-1] - pin_targets_seen[0]).max())
        assert moved_pin > 0.02
    finally:
        runtime._enqueue_sync = orig_enqueue
        runtime._animation_playing = orig_playing

    # Rigid-only collider (no deform modifiers): must take the tiny transform
    # path, never the deform path, and pins must still follow the rigid delta.
    rigid = _FakeObj("RigidBody", base_local.copy(), arm=None)
    coll.all_objects = [rigid]
    props2 = _FakeProps(coll, pin_follow=True)
    scene2 = _FakeScene(frame=1)
    ctx2 = _FakeContext(scene2)
    runtime._setup_collider_follow(
        [{"id": "collection:RigidBody", "name": "RigidBody",
          "positions": _engine_coords(base_local, np.eye(4)).ravel().tolist()}],
        cloth_rest.ravel().tolist(), scene_payload,
    )
    runtime.reset_collider_tracking(ctx2, props2)
    runtime._collider_rest_positions["RigidBody"] = _engine_coords(base_local, np.eye(4))
    runtime._collider_current_positions["RigidBody"] = _engine_coords(base_local, np.eye(4)).copy()
    tasks2 = []
    runtime._enqueue_sync = lambda kind, cl, payload: tasks2.append((kind, payload))
    runtime._animation_playing = lambda _ctx=None: True
    try:
        scene2.frame_current += 1
        m = np.eye(4); m[0, 3] = 0.1; m[2, 3] = 0.05
        rigid.matrix_world = _FakeMatrix(m.tolist())
        n2 = runtime.sync_moving_colliders(ctx2, props2, client)
        kinds = [t[0] for t in tasks2]
        assert n2 == 1, f"rigid update queue count={n2}"
        assert "transforms" in kinds and "deform" not in kinds, kinds
        pin_tasks = [t for t in tasks2 if t[0] == "pins"]
        assert pin_tasks, f"rigid move did not update pins: {kinds}"
        pins = np.asarray(pin_tasks[-1][1], dtype=np.float32).reshape(-1, 3)
        exp = np.array([0.1, 0.05, 0.0], dtype=np.float32)
        err2 = float(np.abs((pins - cloth_rest[pin_indices]) - exp[None, :]).max())
        assert err2 < 2e-3, f"rigid pin follow error {err2}"
    finally:
        runtime._enqueue_sync = orig_enqueue
        runtime._animation_playing = orig_playing

    return {
        "collider_vertices": int(base_local.shape[0]),
        "pins": len(pin_indices),
        "deform_tasks": 4,
        "pin_target_travel_m": round(moved_pin, 4),
        "rigid_tasks": kinds,
        "rigid_pin_error_m": round(err2, 5),
    }


class _FakeClothObj:
    """Object stand-in for _resolve_part_pins auto-pin coverage tests."""
    def __init__(self, polygons=None):
        self.vertex_groups = types.SimpleNamespace(get=lambda _name: None)
        self.data = types.SimpleNamespace(polygons=polygons or [])
        self.store = {}

    def get(self, key, default=None):
        return self.store.get(key, default)

    def __setitem__(self, key, value):
        self.store[key] = value


def run_pin_band_case(seed: int) -> dict:
    runtime = _install_stubs()
    rng = np.random.default_rng(3000 + seed)
    n_ring = 20 + int(seed) * 2
    # Open skirt tube: sloped top waistband ring (z varies ±2 cm) + bottom ring,
    # connected by side quads. Top ring is a separate open boundary loop.
    theta = np.linspace(0.0, 2.0 * math.pi, n_ring, endpoint=False)
    ring_z = 1.02 + 0.02 * np.sin(theta + 0.4 * seed)
    bottom_z = 0.28 + 0.01 * np.cos(theta + 0.2 * seed)
    world_z = list(ring_z) + list(bottom_z)
    n = len(world_z)
    quads = []
    for i in range(n_ring):
        j = (i + 1) % n_ring
        quads.append(types.SimpleNamespace(vertices=(i, j, n_ring + j, n_ring + i)))
    obj = _FakeClothObj(quads)
    # Simulate an old v0.8.2 auto snapshot (only 4 highest verts, no rule version).
    old_top = np.argsort(world_z)[-4:]
    obj["csp_pin_snapshot"] = ",".join(str(int(i)) for i in old_top)
    pins = runtime._resolve_part_pins(obj, n, world_z)
    expected_ring = list(range(n_ring))
    required_ring = set(expected_ring)
    errs = []
    if not required_ring.issubset(set(pins)):
        errs.append(f"top waistband ring not fully pinned: missing={sorted(required_ring - set(pins))}")
    if len(pins) != len(expected_ring):
        errs.append(f"pin ring mismatch: got={len(pins)} expected={len(expected_ring)}")
    if int(obj.get("csp_pin_rule_version", 0)) != 2:
        errs.append("pin rule version not stamped")
    # A current-version snapshot must be trusted (explicit user pin edits survive).
    obj2 = _FakeClothObj()
    chosen = [1, 5, 9]
    obj2["csp_pin_snapshot"] = ",".join(str(i) for i in chosen)
    obj2["csp_pin_rule_version"] = 2
    pins2 = runtime._resolve_part_pins(obj2, n, world_z)
    if pins2 != chosen:
        errs.append(f"current snapshot not honoured: {pins2} != {chosen}")
    # Plain square grid must still auto-pin exactly its top row.
    grid_z = [z for z in np.linspace(1.0, 0.0, 17) for _ in range(8)]
    obj3 = _FakeClothObj()
    pins3 = runtime._resolve_part_pins(obj3, len(grid_z), grid_z)
    top_row = [i for i, z in enumerate(grid_z) if z >= 1.0 - 1e-6]
    if pins3 != top_row:
        errs.append(f"flat grid top row mismatch: {len(pins3)} vs {len(top_row)}")
    if errs:
        raise AssertionError("; ".join(errs))
    return {
        "ring_vertices": n_ring, "pinned": len(pins), "expected_top_band": len(expected_ring),
        "old_snapshot_size": 4, "legacy_snapshot_migrated": bool(len(pins) > 4),
        "current_snapshot_honoured": pins2 == chosen, "grid_top_row": len(pins3),
    }


def run_client_encoding_case(seed: int) -> dict:
    """P13: real EngineClient must encode (N,3)/(P,3) ndarrays as 3N/3P floats.

    Regression: runtime passes 2D float32 arrays from _extract_collider_positions
    and _compute_pin_targets. len() returned N/P, so on the real Konark skirt
    (N=14232) vertex_count was 4744 and server rejected every deform update;
    pin targets of shape (64,3) failed 64 % 3 != 0 in the worker thread. The
    engine therefore never received collider positions or pin targets at all.
    """
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from blender_addon.bridge.client import EngineClient  # noqa: E402

    rng = np.random.default_rng(7000 + seed)
    n = 24 + int(seed) * 3
    n_pins = 5 + int(seed) * 2
    calls = []

    def fake_call(name, payload, binary=b"", timeout=None):
        calls.append((name, dict(payload), bytes(binary)))
        return {"status": "ok"}

    client = EngineClient.__new__(EngineClient)
    client.call = fake_call
    pos = rng.normal(size=(n, 3)).astype(np.float32)
    pins = rng.normal(size=(n_pins, 3)).astype(np.float32)
    resp = client.update_collider_deform([{"id": "collection:Beta_Surface", "positions": pos}],
                                         pin_targets=pins)
    assert resp["status"] == "ok", resp
    assert len(calls) == 1 and calls[0][0] == "UPDATE_COLLIDER_DEFORM"
    _name, payload, binary = calls[0]
    assert payload["colliders"][0]["id"] == "collection:Beta_Surface"
    assert int(payload["colliders"][0]["vertex_count"]) == n, payload
    assert int(payload["pin_count"]) == n_pins, payload
    expected_bytes = (n + n_pins) * 3 * 4
    assert len(binary) == expected_bytes, (len(binary), expected_bytes)
    arr = np.frombuffer(binary, dtype="<f4").reshape(n + n_pins, 3)
    assert np.array_equal(arr[:n], pos), "collider positions bytes mismatch"
    assert np.array_equal(arr[n:], pins), "pin targets bytes mismatch"

    # Separate UPDATE_PIN_TARGETS path with 2D array.
    calls.clear()
    client.update_pin_targets(pins)
    assert len(calls) == 1 and calls[0][0] == "UPDATE_PIN_TARGETS"
    _name, payload2, binary2 = calls[0]
    assert int(payload2["pin_count"]) == n_pins, payload2
    assert len(binary2) == n_pins * 3 * 4, len(binary2)
    assert np.array_equal(np.frombuffer(binary2, dtype="<f4").reshape(n_pins, 3), pins)

    # Flat list path must remain supported.
    calls.clear()
    flat = [float(v) for v in pins.ravel()]
    client.update_pin_targets(flat)
    assert int(calls[0][1]["pin_count"]) == n_pins
    assert len(calls[0][2]) == n_pins * 3 * 4
    return {"vertices": n, "pins": n_pins, "deform_payload": payload,
            "pin_targets_bytes": len(binary2)}


def main() -> int:
    failures = 0
    for seed in (2, 5, 11):
        try:
            m = run_case(seed)
            print(f"[PASS] P11_runtime_collider_follow seed={seed} {m}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[FAIL] P11_runtime_collider_follow seed={seed} {type(exc).__name__}: {exc}")
    for seed in (1, 4, 9):
        try:
            m = run_pin_band_case(seed)
            print(f"[PASS] P12_auto_pin_waistband_band seed={seed} {m}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[FAIL] P12_auto_pin_waistband_band seed={seed} {type(exc).__name__}: {exc}")
    for seed in (1, 3, 8):
        try:
            m = run_client_encoding_case(seed)
            print(f"[PASS] P13_client_2d_array_encoding seed={seed} {m}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[FAIL] P13_client_2d_array_encoding seed={seed} {type(exc).__name__}: {exc}")
    print(f"RUNTIME_COLLIDER_FOLLOW_{'OK' if failures == 0 else 'FAILED'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
