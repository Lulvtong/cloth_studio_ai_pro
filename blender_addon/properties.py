"""RNA properties for Cloth Studio AI Pro (Blender 5.2+)."""
from __future__ import annotations

import bpy

# Starting presets. These are engineering starting points, NOT measured material
# constants; calibrate with real samples on the target machine before production.
MATERIAL_PRESETS = {
    "COTTON": {
        "label": "棉布 Cotton（起步预设）",
        "density": 0.20,
        "stretch_compliance": 1.0e-5,
        "bend_compliance": 1.0e-4,
        "shear_compliance": 3.0e-5,
        "warp_compliance": 8.0e-6,
        "weft_compliance": 1.4e-5,
        "friction": 0.60,
        "thickness": 0.0010,
    },
    "SILK": {
        "label": "丝绸 Silk（起步预设）",
        "density": 0.08,
        "stretch_compliance": 5.0e-6,
        "bend_compliance": 6.0e-4,
        "shear_compliance": 1.0e-4,
        "warp_compliance": 4.0e-6,
        "weft_compliance": 7.0e-6,
        "friction": 0.25,
        "thickness": 0.0003,
    },
    "DENIM": {
        "label": "牛仔布 Denim（起步预设）",
        "density": 0.40,
        "stretch_compliance": 3.0e-6,
        "bend_compliance": 2.0e-5,
        "shear_compliance": 1.5e-5,
        "warp_compliance": 2.0e-6,
        "weft_compliance": 4.0e-6,
        "friction": 0.55,
        "thickness": 0.0012,
    },
    "WOOL": {
        "label": "羊毛 Wool（起步预设）",
        "density": 0.35,
        "stretch_compliance": 2.0e-5,
        "bend_compliance": 2.0e-4,
        "shear_compliance": 6.0e-5,
        "warp_compliance": 1.5e-5,
        "weft_compliance": 2.5e-5,
        "friction": 0.50,
        "thickness": 0.0020,
    },
    "LEATHER": {
        "label": "皮革 Leather（起步预设）",
        "density": 0.80,
        "stretch_compliance": 1.0e-5,
        "bend_compliance": 5.0e-5,
        "shear_compliance": 2.0e-5,
        "warp_compliance": 8.0e-6,
        "weft_compliance": 1.2e-5,
        "friction": 0.70,
        "thickness": 0.0015,
    },
    "KNIT": {
        "label": "针织物 Knit（起步预设）",
        "density": 0.25,
        "stretch_compliance": 2.0e-4,
        "bend_compliance": 8.0e-4,
        "shear_compliance": 3.0e-4,
        "warp_compliance": 1.5e-4,
        "weft_compliance": 2.5e-4,
        "friction": 0.50,
        "thickness": 0.0025,
    },
    "SYNTHETIC": {
        "label": "轻薄合成纤维 Synthetic（起步预设）",
        "density": 0.12,
        "stretch_compliance": 5.0e-5,
        "bend_compliance": 8.0e-4,
        "shear_compliance": 1.5e-4,
        "warp_compliance": 4.0e-5,
        "weft_compliance": 6.0e-5,
        "friction": 0.35,
        "thickness": 0.0005,
    },
    "CHIFFON": {
        "label": "雪纺 Chiffon（估算预设）",
        "density": 0.05,
        "stretch_compliance": 8.0e-5,
        "bend_compliance": 1.5e-3,
        "shear_compliance": 1.5e-4,
        "warp_compliance": 6.0e-5,
        "weft_compliance": 1.0e-4,
        "friction": 0.20,
        "thickness": 0.0002,
    },
    "CANVAS": {
        "label": "帆布 Canvas（估算预设）",
        "density": 0.55,
        "stretch_compliance": 1.0e-5,
        "bend_compliance": 5.0e-5,
        "shear_compliance": 1.0e-5,
        "warp_compliance": 7.0e-6,
        "weft_compliance": 1.5e-5,
        "friction": 0.65,
        "thickness": 0.0018,
    },
    "NYLON": {
        "label": "尼龙 Nylon（估算预设）",
        "density": 0.10,
        "stretch_compliance": 4.0e-5,
        "bend_compliance": 4.0e-4,
        "shear_compliance": 8.0e-5,
        "warp_compliance": 3.0e-5,
        "weft_compliance": 5.0e-5,
        "friction": 0.30,
        "thickness": 0.0005,
    },
    "CUSTOM": {"label": "自定义 Custom", "density": 0.2, "stretch_compliance": 1e-5,
               "bend_compliance": 1e-4, "shear_compliance": 5e-5,
               "warp_compliance": 1e-5, "weft_compliance": 1e-5, "friction": 0.4, "thickness": 0.001},
}

_PRESET_ITEMS = [(k, v["label"], v["label"]) for k, v in MATERIAL_PRESETS.items()]


def _on_preset_update(self, context):
    preset = MATERIAL_PRESETS.get(self.material_preset)
    if preset is None or self.material_preset == "CUSTOM":
        return
    self.density = preset["density"]
    self.stretch_compliance = preset["stretch_compliance"]
    self.bend_compliance = preset["bend_compliance"]
    self.shear_compliance = preset.get("shear_compliance", 5.0e-5)
    self.warp_compliance = preset.get("warp_compliance", preset["stretch_compliance"])
    self.weft_compliance = preset.get("weft_compliance", preset["stretch_compliance"])
    self.friction = preset["friction"]
    self.thickness = preset["thickness"]


class ClothStudioProperties(bpy.types.PropertyGroup):
    # --- Engine ---
    engine_path: bpy.props.StringProperty(
        name="Engine 路径",
        description="留空则自动使用扩展自带的 bin/<platform>/cloth_engine(.exe)",
        subtype="FILE_PATH",
        default="",
    )
    backend: bpy.props.EnumProperty(
        name="后端",
        items=[
            ("auto", "自动 Auto（GPU 优先）", "检测到任意厂商 OpenCL GPU（无需 CUDA）时自动用显卡解算约束，否则 CPU"),
            ("opencl", "OpenCL GPU（无需 CUDA）", "通过 OpenCL 1.2 使用 NVIDIA/AMD/Intel 显卡解算布料约束；不可用时自动回退 CPU"),
            ("cpu", "CPU", "CPU XPBD 参考求解器"),
            ("cuda", "CUDA（仅探测）", "CUDA 目前仅做设备探测与最小 kernel 自测，求解回退 CPU"),
        ],
        default="auto",
    )
    inverse_target: bpy.props.PointerProperty(
        name="目标形状物体",
        description="与当前布料顶点数一致的目标形状网格（建议复制粘土布料后摆成目标形态），逆向拟合会反复模拟并反求静置形状",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == "MESH",
    )
    inverse_iterations: bpy.props.IntProperty(name="逆向迭代次数", default=6, min=1, max=30)
    inverse_steps: bpy.props.IntProperty(name="每轮模拟帧数", default=8, min=1, max=60)
    inverse_learning_rate: bpy.props.FloatProperty(name="静置形状修正系数", default=0.5, min=0.05, max=1.0, precision=2)
    inverse_status: bpy.props.StringProperty(name="逆向拟合状态", default="", options={"SKIP_SAVE"})
    seam_object_a: bpy.props.PointerProperty(
        name="布料 A（缝线边）",
        description="要缝合的第一块布料网格（需与布料 B 一同加入布料集合参与模拟）",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == "MESH",
    )
    seam_object_b: bpy.props.PointerProperty(
        name="布料 B（缝线边）",
        description="要缝合的第二块布料网格（需与布料 A 一同加入布料集合参与模拟）",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == "MESH",
    )
    seam_max_distance: bpy.props.FloatProperty(
        name="自动配对最大距离 (m)", default=0.03, min=0.0005, max=1.0, precision=3)
    seam_compliance: bpy.props.FloatProperty(
        name="缝线柔度 (m/N)", default=0.00005, min=0.0, max=1.0, precision=6,
        description="XPBD 缝线约束柔度：0 为刚性缝合，越大越松；常用 1e-5 ~ 1e-3")
    seam_pairs_json: bpy.props.StringProperty(
        name="缝线顶点对", default="",
        description="自动生成的缝线顶点对（对象名 + 局部顶点索引），随 .blend 保存")
    seam_status: bpy.props.StringProperty(name="缝线状态", default="", options={"SKIP_SAVE"})
    # --- Quality diagnostics (filled from engine FRAME_RESULT stats) ---
    diag_stretch_max: bpy.props.FloatProperty(name="最大拉伸率", default=1.0, options={"SKIP_SAVE"})
    diag_stretch_min: bpy.props.FloatProperty(name="最小拉伸率", default=1.0, options={"SKIP_SAVE"})
    diag_stretch_mean: bpy.props.FloatProperty(name="平均拉伸率", default=1.0, options={"SKIP_SAVE"})
    diag_seam_max: bpy.props.FloatProperty(name="最大缝线误差 (m)", default=0.0, options={"SKIP_SAVE"})
    diag_seam_mean: bpy.props.FloatProperty(name="平均缝线误差 (m)", default=0.0, options={"SKIP_SAVE"})
    diag_seam_count: bpy.props.IntProperty(name="缝线约束数", default=0, options={"SKIP_SAVE"})
    diag_shear_count: bpy.props.IntProperty(name="剪切约束数", default=0, options={"SKIP_SAVE"})
    diag_collision_depth: bpy.props.FloatProperty(name="最大碰撞深度 (m)", default=0.0, options={"SKIP_SAVE"})
    diag_self_depth: bpy.props.FloatProperty(name="最大自碰撞深度 (m)", default=0.0, options={"SKIP_SAVE"})
    diag_stretch_count: bpy.props.IntProperty(name="拉伸边约束数", default=0, options={"SKIP_SAVE"})
    diag_stable: bpy.props.BoolProperty(name="数值稳定", default=True, options={"SKIP_SAVE"})
    diag_status: bpy.props.StringProperty(name="诊断摘要", default="尚未运行模拟", options={"SKIP_SAVE"})
    diag_engine_rss_mb: bpy.props.FloatProperty(
        name="引擎当前内存 (MB)", default=0.0, min=0.0, options={"SKIP_SAVE"},
        description="引擎进程当前 RSS（不含 Blender）；0 表示尚未取得或读取失败")
    diag_engine_peak_mb: bpy.props.FloatProperty(
        name="引擎峰值内存 (MB)", default=0.0, min=0.0, options={"SKIP_SAVE"},
        description="引擎进程启动以来的峰值 RSS（不含 Blender）")
    export_dir: bpy.props.StringProperty(
        name="导出目录", default="//csp_export", subtype="DIR_PATH",
        description="导出资产包（版型/缝线/材质 JSON、缓存 OBJ 序列、质检报告）的目录")
    export_max_frames: bpy.props.IntProperty(
        name="最多导出帧数", default=60, min=1, max=2000,
        description="从烘焙缓存导出 OBJ 序列时的最大帧数上限，避免一次写出过多文件")
    state_text: bpy.props.StringProperty(name="状态", default="未启动", options={"SKIP_SAVE"})
    engine_info: bpy.props.StringProperty(name="引擎信息", default="", options={"SKIP_SAVE"})
    scene_info: bpy.props.StringProperty(name="场景信息", default="", options={"SKIP_SAVE"})
    stats_text: bpy.props.StringProperty(name="统计", default="", options={"SKIP_SAVE"})
    progress_text: bpy.props.StringProperty(name="进度", default="", options={"SKIP_SAVE"})
    last_error: bpy.props.StringProperty(name="最近错误", default="", options={"SKIP_SAVE"})
    last_error_detail: bpy.props.StringProperty(name="最近错误技术详情", default="", options={"SKIP_SAVE"})
    last_warning: bpy.props.StringProperty(
        name="最近告警", default="", options={"SKIP_SAVE"},
        description="引擎推送的非致命告警（例如 OpenCL 运行时失败已自动回退 CPU）")
    log_path: bpy.props.StringProperty(name="日志", default="", options={"SKIP_SAVE"})

    # --- Cloth object / generator ---
    cloth_object: bpy.props.PointerProperty(
        name="布料对象",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == "MESH",
    )
    cloth_collection: bpy.props.PointerProperty(
        name="布料集合",
        description="集合内所有网格对象会合并为同一块布料一起模拟（各对象独立保留网格，可同时模拟上衣/袖子/裙摆等多件衣物并开启自碰撞）；留空时使用上面的“布料对象”",
        type=bpy.types.Collection,
    )
    enable_pins: bpy.props.BoolProperty(
        name="固定点（Pin）",
        description="开启：按 csp_pin_indices / 顶点组 ClothStudio_Pin / 最高 Z 自动固定布料；关闭：不固定任何点，布料自由下落",
        default=True,
    )
    grid_nx: bpy.props.IntProperty(name="横向分段 X", default=16, min=2, max=256)
    grid_ny: bpy.props.IntProperty(name="纵向分段 Y", default=16, min=2, max=256)
    cloth_size: bpy.props.FloatProperty(name="布料尺寸 (m)", default=1.0, min=0.05, max=20.0)
    cloth_height: bpy.props.FloatProperty(name="初始高度 Z (m)", default=1.2, min=0.05, max=20.0)

    # Blender 渲染材质（与物理参数分离）
    render_color: bpy.props.FloatVectorProperty(
        name="渲染颜色",
        subtype="COLOR",
        size=3,
        min=0.0,
        max=1.0,
        default=(0.12, 0.35, 0.75),
    )

    # --- Physics ---
    dt: bpy.props.FloatProperty(name="时间步 dt (s)", default=1.0 / 60.0, min=0.0001, max=0.05)
    substeps: bpy.props.IntProperty(name="子步", default=4, min=1, max=32)
    iterations: bpy.props.IntProperty(name="迭代次数", default=8, min=1, max=32)
    damping: bpy.props.FloatProperty(name="速度阻尼", default=0.01, min=0.0, max=0.95)
    gravity_z: bpy.props.FloatProperty(name="重力 Z (m/s²)", default=-9.81, min=-100.0, max=0.0)
    preview_every: bpy.props.IntProperty(name="预览间隔帧", default=1, min=1, max=10)
    realtime_priority: bpy.props.BoolProperty(
        name="实时优先（自动调速）",
        description="帧耗时过高时自动减少内部子步/迭代/碰撞遍数，让模拟和抓取保持实时跟手；性能足够时自动恢复你设置的完整质量。时间步长和布料物理参数不变",
        default=True,
    )
    frame_end_bake: bpy.props.IntProperty(name="烘焙结束帧", default=60, min=0, max=100000)

    material_preset: bpy.props.EnumProperty(
        name="材质预设",
        items=_PRESET_ITEMS,
        default="COTTON",
        update=_on_preset_update,
    )
    density: bpy.props.FloatProperty(name="密度 (kg/m²)", default=0.20, min=0.0001, max=100.0)
    stretch_compliance: bpy.props.FloatProperty(
        name="拉伸柔量 (m/N)", default=1.0e-5, min=0.0, max=1e4, precision=8
    )
    bend_compliance: bpy.props.FloatProperty(
        name="弯曲柔量 (m/N)", default=1.0e-4, min=0.0, max=1e4, precision=8
    )
    shear_compliance: bpy.props.FloatProperty(
        name="剪切柔量 (m/N)", default=5.0e-5, min=0.0, max=1e4, precision=8,
        description="四边形对角剪切约束的 XPBD 柔量；越小越抗剪切，估算预设值需按真实面料校准",
    )
    anisotropic: bpy.props.BoolProperty(
        name="各向异性拉伸（经/纬）", default=False,
        description="开启后按经向/纬向方向混合不同的拉伸柔量（P0-06 原型）；关闭时使用单一拉伸柔量",
    )
    warp_axis: bpy.props.EnumProperty(
        name="经向轴", items=[("X", "Blender X 轴", "经向沿 Blender 世界 X 轴"),
                             ("Y", "Blender Y 轴", "经向沿 Blender 世界 Y 轴")], default="X",
    )
    warp_compliance: bpy.props.FloatProperty(name="经向拉伸柔量 (m/N)", default=1.0e-5, min=0.0, max=1e4, precision=8)
    weft_compliance: bpy.props.FloatProperty(name="纬向拉伸柔量 (m/N)", default=1.0e-5, min=0.0, max=1e4, precision=8)
    friction: bpy.props.FloatProperty(name="摩擦", default=0.3, min=0.0, max=1.0)
    thickness: bpy.props.FloatProperty(name="布料厚度 (m)", default=0.001, min=0.0, max=0.1, precision=5)

    # --- Collision ---
    add_ground: bpy.props.BoolProperty(name="添加地面碰撞", default=True)
    ground_z: bpy.props.FloatProperty(name="地面高度 Z (m)", default=0.0, min=-20.0, max=20.0)
    add_sphere: bpy.props.BoolProperty(name="添加球体碰撞", default=False)
    sphere_radius: bpy.props.FloatProperty(name="球半径 (m)", default=0.22, min=0.01, max=5.0)
    sphere_center_x: bpy.props.FloatProperty(name="球心 X", default=0.0)
    sphere_center_y: bpy.props.FloatProperty(name="球心 Y", default=0.0)
    sphere_center_z: bpy.props.FloatProperty(name="球心 Z", default=0.35)
    collision_thickness: bpy.props.FloatProperty(name="碰撞厚度 (m)", default=0.002, min=0.0, max=0.1, precision=5)
    collision_iterations: bpy.props.IntProperty(
        name="碰撞迭代", default=1, min=1, max=8,
        description="每个约束迭代中碰撞与自碰撞的求解遍数",
    )
    self_collision: bpy.props.BoolProperty(
        name="自碰撞",
        description="开启布料自碰撞（空间哈希 + 顶点/三角面检测），防止布料折叠穿过自身",
        default=True,
    )
    self_collision_thickness: bpy.props.FloatProperty(
        name="自碰撞厚度 (m)", default=0.004, min=0.0001, max=0.05, precision=5,
        description="布料与自身之间的最小分离距离",
    )
    collision_collection: bpy.props.PointerProperty(
        name="碰撞集合",
        description="集合内的网格对象会作为静态三角网格碰撞体提交给独立引擎（布料对象本身除外）",
        type=bpy.types.Collection,
    )
    grab_active: bpy.props.BoolProperty(
        name="抓取模式运行中",
        default=False,
        options={"SKIP_SAVE"},
    )
    grab_radius: bpy.props.FloatProperty(
        name="抓取半径 (m)", default=0.08, min=0.005, max=1.0, precision=4,
        description="鼠标抓取时随光标一起移动的布料区域半径",
    )

    # --- Cache / playback ---
    cache_path: bpy.props.StringProperty(
        name="缓存文件",
        description=".cspc 缓存文件路径",
        subtype="FILE_PATH",
        default="",
    )
    use_cache_playback: bpy.props.BoolProperty(
        name="时间轴读取缓存",
        description="开启后帧变化和渲染前从 .cspc 按帧号读取几何，不依赖引擎进程",
        default=False,
    )
    cache_status: bpy.props.StringProperty(name="缓存状态", default="", options={"SKIP_SAVE"})
    cache_busy: bpy.props.BoolProperty(name="缓存校验进行中", default=False, options={"SKIP_SAVE"})


CLASSES = (ClothStudioProperties,)


def register_properties():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.cloth_studio = bpy.props.PointerProperty(type=ClothStudioProperties)


def unregister_properties():
    if hasattr(bpy.types.Scene, "cloth_studio"):
        del bpy.types.Scene.cloth_studio
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
