"""v0.2.4 test: grab-mode modal passes through Blender navigation events (MMB/wheel) and panel clicks."""
from __future__ import annotations
import importlib, sys
from pathlib import Path
from types import SimpleNamespace
import bpy

ROOT = str(Path(__file__).resolve().parents[1]); sys.path.insert(0, ROOT)
import blender_addon  # type: ignore
blender_addon.register()
try:
    op_mod = importlib.import_module("blender_addon.operators.main")
    runtime = blender_addon.runtime
    op_cls = op_mod.CLOTHSTUDIO_OT_grab_cloth
    released = []
    orig_rel = runtime.enqueue_release_grab
    runtime.enqueue_release_grab = lambda c: released.append(c)

    class FakeClient:
        connected = True
    class FakeOp:
        _client = FakeClient()
        _grabbing = False
        _region = SimpleNamespace(type="WINDOW", x=0, y=0, width=800, height=600)
        _rv3d = object()
        _props = SimpleNamespace(last_error="", grab_active=True)
        _area = SimpleNamespace(header_text_set=lambda t: None, tag_redraw=lambda: None)
        finished = False
        def _mouse_in_viewport(self, e): return op_cls._mouse_in_viewport(self, e)
        def _local_mouse(self, e, region=None): return op_cls._local_mouse(e, region or self._region)
        def _mode_header(self): pass
        def _finish(self, context, release=False):
            if release and self._client is not None: runtime.enqueue_release_grab(self._client)
            self.finished = True
        def report(self, *a): pass

    op = FakeOp(); ctx = SimpleNamespace()
    def ev(type="MOUSEMOVE", value="NOTHING", mouse_x=400, mouse_y=300):
        return SimpleNamespace(type=type, value=value, mouse_x=mouse_x, mouse_y=mouse_y)
    assert op_cls.modal(op, ctx, ev(type="MIDDLEMOUSE", value="PRESS")) == {"PASS_THROUGH"}, "MMB orbit must pass through"
    assert op_cls.modal(op, ctx, ev(type="MIDDLEMOUSE", value="RELEASE")) == {"PASS_THROUGH"}
    assert op_cls.modal(op, ctx, ev()) == {"PASS_THROUGH"}, "mouse move without grab must pass through (orbit drag)"
    assert op_cls.modal(op, ctx, ev(type="WHEELUPMOUSE", value="PRESS")) == {"PASS_THROUGH"}, "wheel zoom must pass through"
    assert op_cls.modal(op, ctx, ev(type="WHEELDOWNMOUSE", value="PRESS")) == {"PASS_THROUGH"}
    # Left click outside the viewport (on sidebar/timeline) must reach Blender UI.
    evt = ev(type="LEFTMOUSE", value="PRESS"); evt.mouse_x = 900
    assert op_cls.modal(op, ctx, evt) == {"PASS_THROUGH"}, "UI click outside viewport must pass through"
    # MMB while grabbing releases the cloth and starts navigation.
    op._grabbing = True
    assert op_cls.modal(op, ctx, ev(type="MIDDLEMOUSE", value="PRESS")) == {"PASS_THROUGH"}
    assert op._grabbing is False and len(released) == 1, "MMB during grab should release and pass through"
    # Esc / right click inside viewport still exit.
    op2 = FakeOp()
    assert op_cls.modal(op2, ctx, ev(type="ESC", value="PRESS")) == {"FINISHED"}
    op3 = FakeOp(); op3._grabbing = True
    assert op_cls.modal(op3, ctx, ev(type="RIGHTMOUSE", value="PRESS")) == {"FINISHED"}
    runtime.enqueue_release_grab = orig_rel
    print("GRAB_NAV_OK")
finally:
    blender_addon.unregister()
