# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio
=========================
AI-powered node-based 3D content generation pipeline for Blender 5.1.
Author: mecharing (https://github.com/mecharing)

Modules:
  node_graph/  — sockets, tree, AI nodes, builder nodes, executor
  bridge/      — live-sync HTTP server for external tools (Cline)
  ui/          — workspace manager and panels

All registration is idempotent — safe to call register() multiple times
without restarting Blender (e.g., after Reload Scripts or re-enabling).
"""

bl_info = {
    "name": "Qwen4 Comfy & Node Studio",
    "author": "mecharing",
    "version": (6, 0, 0),
    "blender": (5, 0, 0),
    "location": "View3D > Sidebar > Qwen4",
    "description": "AI-powered node-based 3D content generation pipeline",
    "warning": "",
    "doc_url": "https://github.com/mecharing",
    "category": "Node",
}

import bpy

from . import bridge, node_graph, ui
from .utils import safe_register_class, safe_unregister_class

# ---------------------------------------------------------------------------
# Delayed bridge startup (bpy.context.scene is unavailable during register)
# ---------------------------------------------------------------------------

def _start_bridge_delayed():
    """Start the bridge server after registration is complete.

    Reads the port from ``bpy.data.scenes[0]`` (safe, no context needed)
    with a fallback to 8081.  Registered via ``bpy.app.timers.register``
    with a small delay so that the scene property group is fully available.
    """
    port = 8081
    if bpy.data.scenes:
        scene = bpy.data.scenes[0]
        if hasattr(scene, 'qwen4_props'):
            port = scene.qwen4_props.bridge_port
    bridge.live_sync.start_server(port)
    # Don't repeat


# ---------------------------------------------------------------------------
# Registration (idempotent — safe to call multiple times)
# ---------------------------------------------------------------------------

def register():
    """Register the Qwen4 Comfy & Node Studio add-on (idempotent)."""
    # 1. Node graph (sockets, tree, nodes, executor)
    node_graph.register()

    # 2. UI (workspace manager, panels)
    for cls in ui.workspace_manager.CLASSES:
        safe_register_class(cls)

    # 2b. Node Editor Ctrl+Enter shortcut -> qwen4.run_graph (idempotent).
    ui.workspace_manager.register_keymap()

    # 3. Start bridge server with a delay.
    #    bpy.context.scene is NOT available during addon registration
    #    (_RestrictContext), so we defer to a timer that reads the port
    #    from bpy.data.scenes[0] instead.
    #    Unregister any previous timer first (idempotent re-registration).
    try:
        bpy.app.timers.unregister(_start_bridge_delayed)
    except Exception:  # noqa: BLE001, S110
        pass
    bpy.app.timers.register(_start_bridge_delayed, first_interval=0.5)

    # 4. Start the Basalt server availability poller (status in the panel).
    bridge.basalt_server.start_polling()

    print("[Qwen4] Qwen4 Comfy & Node Studio registered")


def unregister():
    """Unregister the Qwen4 Comfy & Node Studio add-on (idempotent)."""
    # 0. Cancel delayed bridge startup if still pending
    try:
        bpy.app.timers.unregister(_start_bridge_delayed)
    except Exception:  # noqa: BLE001, S110
        pass

    # 1. Stop bridge server
    bridge.live_sync.stop_server()

    # 1b. Stop Basalt server poller + any launched process
    bridge.basalt_server.shutdown()

    # 2. UI
    ui.workspace_manager.unregister_keymap()
    for cls in reversed(ui.workspace_manager.CLASSES):
        safe_unregister_class(cls)

    # 3. Node graph
    node_graph.unregister()

    print("[Qwen4] Qwen4 Comfy & Node Studio unregistered")


if __name__ == "__main__":
    register()