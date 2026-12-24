# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Custom node tree (ComfyUI-style).

Qwen4NodeTree is a standalone NodeTree data-block that hosts the
AI / builder node graph.  Instances are created via
``bpy.data.node_groups.new(name, type='Qwen4NodeTree')``.
"""

import bpy

from ..utils import (
    safe_del_scene_property,
    safe_register_class,
    safe_set_scene_property,
    safe_unregister_class,
)

# ---------------------------------------------------------------------------
# Node tree type
# ---------------------------------------------------------------------------

class Qwen4NodeTree(bpy.types.NodeTree):
    """Root node-tree type for the Qwen4 Comfy pipeline."""
    bl_idname = "Qwen4NodeTree"
    bl_label = "Qwen4 Node Tree"
    bl_icon = 'NODETREE'
    bl_width_default = 200

    def init(self, context):
        """Called once when the tree data-block is created."""
        # Tree-level interface sockets (optional, for future I/O bridging)
        # Using Blender 5.1 API: ng.interface.new_socket(...)
        # Only add the socket if the interface does not already have it
        existing = {item.name for item in self.interface.items_tree}
        if "Result" not in existing:
            self.interface.new_socket(
                name="Result",
                in_out='OUTPUT',
                socket_type='NodeSocketString',
            )


# ---------------------------------------------------------------------------
# Scene property group — stores the active tree reference
# ---------------------------------------------------------------------------

class Qwen4SceneProps(bpy.types.PropertyGroup):
    """Per-scene settings for the Qwen4 pipeline."""

    tree_name: bpy.props.StringProperty(
        name="Tree Name",
        description="Name of the Qwen4NodeTree data-block",
        default="Qwen4Tree",
        subtype='NONE',
    )
    llm_url: bpy.props.StringProperty(
        name="LLM API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    llm_model: bpy.props.StringProperty(
        name="LLM Model",
        description="Model identifier sent to the API",
        default="qwen4",
        subtype='NONE',
    )
    bridge_port: bpy.props.IntProperty(
        name="Bridge Port",
        description="Port for the live-sync HTTP bridge",
        default=8081,
        min=1024,
        max=65535,
    )
    bridge_running: bpy.props.BoolProperty(
        name="Bridge Running",
        default=False,
    )
    is_running: bpy.props.BoolProperty(
        name="Graph Running",
        description="True while the node graph is being executed (non-blocking)",
        default=False,
    )
    last_status: bpy.props.StringProperty(
        name="Last Status",
        description="Status message of the last graph execution",
        default="",
        subtype='NONE',
    )
    auto_backup: bpy.props.BoolProperty(
        name="Авто-бэкап перед запуском",
        description="Save a scene backup (qwen4_pre_run_backup.blend) before each graph execution",
        default=True,
    )
    qwen4_force_run: bpy.props.BoolProperty(
        name="Force (bypass cache)",
        description="Bypass execution cache and re-execute all nodes",
        default=False,
    )


# ---------------------------------------------------------------------------
# Helper: get or create the main tree
# ---------------------------------------------------------------------------

def get_or_create_tree(name: str = "Qwen4Tree") -> bpy.types.NodeTree:
    """Return the Qwen4NodeTree named *name*, creating it if absent."""
    tree = bpy.data.node_groups.get(name)
    if tree is None or tree.bl_idname != "Qwen4NodeTree":
        # Remove conflicting data-block if it exists with wrong type
        if tree is not None:
            bpy.data.node_groups.remove(tree)
        tree = bpy.data.node_groups.new(name=name, type='Qwen4NodeTree')
    return tree


def get_active_tree(context: bpy.types.Context) -> bpy.types.NodeTree:
    """Return the tree referenced by the current scene, or create one."""
    scene = context.scene
    tree_name = scene.qwen4_props.tree_name if hasattr(scene, 'qwen4_props') else "Qwen4Tree"
    return get_or_create_tree(tree_name)


# ---------------------------------------------------------------------------
# Registration (idempotent — safe to call multiple times)
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeTree,
    Qwen4SceneProps,
)


def register():
    """Register tree classes and scene property (idempotent)."""
    for cls in CLASSES:
        safe_register_class(cls)
    safe_set_scene_property("qwen4_props", bpy.props.PointerProperty(type=Qwen4SceneProps))


def unregister():
    """Unregister tree classes and scene property (idempotent)."""
    safe_del_scene_property("qwen4_props")
    for cls in reversed(CLASSES):
        safe_unregister_class(cls)