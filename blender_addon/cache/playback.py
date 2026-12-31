"""Blender frame-change / render-pre handlers for .cspc cache playback."""
from __future__ import annotations

import bpy
from bpy.app.handlers import persistent

from .. import runtime


@persistent
def cloth_studio_frame_change_post(scene, depsgraph=None):
    props = getattr(scene, "cloth_studio", None)
    if props is None or not props.use_cache_playback:
        return
    try:
        runtime.apply_cache_frame(scene, props, int(scene.frame_current))
    except Exception as exc:
        props.cache_status = f"缓存播放异常: {exc}"


@persistent
def cloth_studio_render_pre(scene, depsgraph=None):
    props = getattr(scene, "cloth_studio", None)
    if props is None or not props.use_cache_playback:
        return
    try:
        runtime.apply_cache_frame(scene, props, int(scene.frame_current))
    except Exception as exc:
        props.cache_status = f"渲染前读取缓存失败: {exc}"


def register_handlers():
    unregister_handlers()
    if cloth_studio_frame_change_post not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(cloth_studio_frame_change_post)
    if cloth_studio_render_pre not in bpy.app.handlers.render_pre:
        bpy.app.handlers.render_pre.append(cloth_studio_render_pre)


def unregister_handlers():
    for handler_list, fn in (
        (bpy.app.handlers.frame_change_post, cloth_studio_frame_change_post),
        (bpy.app.handlers.render_pre, cloth_studio_render_pre),
    ):
        while fn in handler_list:
            handler_list.remove(fn)
