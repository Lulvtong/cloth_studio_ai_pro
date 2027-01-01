"""Workspace-level operators for the v0.10.0 hybrid workbench."""
from __future__ import annotations

import bpy


class CLOTHSTUDIO_OT_open_workbench(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.open_workbench"
    bl_label = "打开 Cloth Studio 工作台"
    bl_description = (
        "切换到 Cloth Studio 独立工作区：宽侧栏承载六模块完整工作台，"
        "3D 视口保留为实时布料预览；不修改场景数据"
    )
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = context.scene.cloth_studio
        try:
            from ..ui import workspace
            info = workspace.open_workbench(context, props)
        except Exception as exc:  # noqa: BLE001 - surface a readable operator error
            props.last_error = f"打开工作台失败: {exc}"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        if info.get("created"):
            self.report({"INFO"}, "已创建 Cloth Studio 工作台并切换到完整工作区")
        else:
            self.report({"INFO"}, "已切换到 Cloth Studio 工作台")
        if info.get("warnings"):
            self.report({"WARNING"}, "工作台模板不可用，已使用单列回退布局")
        return {"FINISHED"}


class CLOTHSTUDIO_OT_leave_workbench(bpy.types.Operator):
    bl_idname = "cloth_studio_ai_pro.leave_workbench"
    bl_label = "返回布局"
    bl_description = (
        "返回进入工作台前的工作区，并在 3D 视口侧栏保留轻量快速面板"
    )
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = context.scene.cloth_studio
        try:
            from ..ui import workspace
            info = workspace.leave_workbench(context, props)
        except Exception as exc:  # noqa: BLE001
            props.last_error = f"返回布局失败: {exc}"
            self.report({"ERROR"}, props.last_error)
            return {"CANCELLED"}
        self.report({"INFO"}, f"已返回工作区：{info.get('workspace', '')}")
        return {"FINISHED"}


CLASSES = (
    CLOTHSTUDIO_OT_open_workbench,
    CLOTHSTUDIO_OT_leave_workbench,
)
