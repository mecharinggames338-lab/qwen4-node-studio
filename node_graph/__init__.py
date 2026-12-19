# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — node_graph package.

Aggregates all node-graph submodules and exposes register/unregister.
Registration order: sockets → tree → nodes → executor.

All registration is idempotent — safe to call multiple times.
"""

import bpy

from ..utils import safe_register_class, safe_unregister_class, safe_set_scene_property, safe_del_scene_property

from . import sockets
from . import tree
from . import nodes_ai
from . import nodes_builders
from . import executor


# ---------------------------------------------------------------------------
# Node categories for Shift+A menu (Blender 5.1 compatible)
# ---------------------------------------------------------------------------

def _add_qwen4_nodes_to_menu(self, context):
    """Add Qwen4 nodes to the NODE_MT_add menu."""
    # Check if we're in a Qwen4NodeTree
    if not hasattr(context, 'space_data'):
        return
    if not hasattr(context.space_data, 'tree_type'):
        return
    if context.space_data.tree_type != 'Qwen4NodeTree':
        return
    
    layout = self.layout
    layout.separator()
    layout.label(text="Qwen4 Nodes", icon='NODETREE')
    
    # AI nodes
    op = layout.operator("node.add_node", text="Prompt", icon='TEXT')
    op.type = "Qwen4NodePrompt"
    
    op = layout.operator("node.add_node", text="Scene Context", icon='OUTLINER_OB_EMPTY')
    op.type = "Qwen4NodeSceneContext"
    
    op = layout.operator("node.add_node", text="Viewport Vision", icon='VIEW3D')
    op.type = "Qwen4NodeViewportVision"
    
    op = layout.operator("node.add_node", text="LLM Generator", icon='URL')
    op.type = "Qwen4NodeLLM"
    
    # Builder nodes
    op = layout.operator("node.add_node", text="Execute Code", icon='PLAY')
    op.type = "Qwen4NodeExecCode"
    
    op = layout.operator("node.add_node", text="GameDev Prep", icon='MOD_ARRAY')
    op.type = "Qwen4NodeGameDevPrep"


def register():
    """Register all node-graph classes in dependency order (idempotent)."""
    # 1. Sockets (base types)
    for cls in sockets.CLASSES:
        safe_register_class(cls)

    # 2. Tree type + scene props
    for cls in tree.CLASSES:
        safe_register_class(cls)
    safe_set_scene_property("qwen4_props", bpy.props.PointerProperty(type=tree.Qwen4SceneProps))

    # 3. AI nodes
    for cls in nodes_ai.CLASSES:
        safe_register_class(cls)

    # 4. Builder nodes
    for cls in nodes_builders.CLASSES:
        safe_register_class(cls)

    # 5. Executor
    for cls in executor.CLASSES:
        safe_register_class(cls)
    
    # 6. Add nodes to NODE_MT_add menu
    bpy.types.NODE_MT_add.append(_add_qwen4_nodes_to_menu)


def unregister():
    """Unregister all node-graph classes in reverse order (idempotent)."""
    # 0. Remove from NODE_MT_add menu
    bpy.types.NODE_MT_add.remove(_add_qwen4_nodes_to_menu)

    # 1. Executor
    for cls in reversed(executor.CLASSES):
        safe_unregister_class(cls)

    # 2. Builder nodes
    for cls in reversed(nodes_builders.CLASSES):
        safe_unregister_class(cls)

    # 3. AI nodes
    for cls in reversed(nodes_ai.CLASSES):
        safe_unregister_class(cls)

    # 4. Tree type + scene props
    safe_del_scene_property("qwen4_props")
    for cls in reversed(tree.CLASSES):
        safe_unregister_class(cls)

    # 5. Sockets
    for cls in reversed(sockets.CLASSES):
        safe_unregister_class(cls)