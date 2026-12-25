# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — node_graph package.

Aggregates all node-graph submodules and exposes register/unregister.
Registration order: sockets → tree → nodes → executor.

All registration is idempotent — safe to call multiple times.
"""

import bpy

from ..utils import (
    safe_del_scene_property,
    safe_register_class,
    safe_set_scene_property,
    safe_unregister_class,
)
from . import (
    executor,
    history,
    node_architect,
    node_debugger,
    node_status,
    nodes_ai,
    nodes_builders,
    nodes_extended,
    nodes_v3,
    nodes_v4,
    nodes_v6,
    nodes_v8,
    sockets,
    tree,
)
from . import graph_cache as graph_cache

# ---------------------------------------------------------------------------
# Node categories for Shift+A menu (Blender 5.1 compatible)
# ---------------------------------------------------------------------------

def _add_qwen4_nodes_to_menu(self, context):
    """Add Qwen4 nodes to the NODE_MT_add menu with submenus."""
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
    
    # Submenu 1: Input & Context
    box = layout.box()
    box.label(text="Input & Context", icon='EVENT_RETURN')
    row = box.row()
    row.operator("node.add_node", text="Prompt", icon='TEXT').type = "Qwen4NodePrompt"
    row.operator("node.add_node", text="Prompt Combiner", icon='ADD').type = "Qwen4NodePromptCombiner"
    row = box.row()
    row.operator("node.add_node", text="Select Object", icon='OBJECT_DATA').type = "Qwen4NodeSelectObject"
    row.operator("node.add_node", text="Scene Context", icon='OUTLINER_OB_EMPTY').type = "Qwen4NodeSceneContext"
    row.operator("node.add_node", text="Viewport Vision", icon='VIEW3D').type = "Qwen4NodeViewportVision"
    row = box.row()
    row.operator("node.add_node", text="Reference Image", icon='FILE_IMAGE').type = "Qwen4NodeReferenceImage"
    row.operator("node.add_node", text="Multi-View 4x Vision", icon='VIEW3D').type = "Qwen4NodeMultiViewVision"
    row = box.row()
    row.operator("node.add_node", text="Image Preview", icon='IMAGE').type = "Qwen4NodeImagePreview"
    row = box.row()
    row.operator("node.add_node", text="PBR Texture Folder Loader", icon='IMAGE_DATA').type = "Qwen4NodePBRFolderLoader"
    row.operator("node.add_node", text="Chat Prompt Refiner", icon='CONSOLE').type = "Qwen4NodeChatRefiner"
    row = box.row()
    row.operator("node.add_node", text="Batch Prompt Queue", icon='OUTLINER_OB_FONT').type = "Qwen4NodeBatchQueue"
    row = box.row()
    row.operator("node.add_node", text="Global Parameter Hub", icon='SETTINGS').type = "Qwen4NodeGlobalHub"
    
    # Submenu 2: AI Generators
    box = layout.box()
    box.label(text="AI Generators", icon='URL')
    row = box.row()
    row.operator("node.add_node", text="LLM General", icon='URL').type = "Qwen4NodeLLM"
    row.operator("node.add_node", text="Geometry Nodes Builder", icon='GEOMETRY_NODES').type = "Qwen4NodeGeoNodes"
    row = box.row()
    row.operator("node.add_node", text="Shader PBR Builder", icon='NODE_MATERIAL').type = "Qwen4NodeShaderPBR"
    row.operator("node.add_node", text="Auto-Rig & Skin", icon='ARMATURE_DATA').type = "Qwen4NodeAutoRig"
    row = box.row()
    row.operator("node.add_node", text="AI Studio Light & Cam", icon='OUTLINER_DATA_LIGHT').type = "Qwen4NodeStudioLightCam"
    row = box.row()
    row.operator("node.add_node", text="Visual Critic", icon='HIDE_OFF').type = "Qwen4NodeVisionCritic"
    row.operator("node.add_node", text="Batch Variants (Loop)", icon='MOD_ARRAY').type = "Qwen4NodeVariantLoop"
    row = box.row()
    row.operator("node.add_node", text="AI Animation & Keyframes", icon='ANIM').type = "Qwen4NodeAnimator"
    row.operator("node.add_node", text="Graph Generator (AI)", icon='NODETREE').type = "Qwen4NodeGraphGenerator"
    row = box.row()
    row.operator("node.add_node", text="Graph Test & Auto-Fix", icon='FILE_REFRESH').type = "Qwen4NodeGraphDebugger"
    row = box.row()
    row.operator("node.add_node", text="Curve & Pipe Architect", icon='CURVE_DATA').type = "Qwen4NodeCurveArchitect"
    row.operator("node.add_node", text="Sci-Fi Greeble & Panels", icon='MOD_EXPLODE').type = "Qwen4NodeGreebleDetailer"
    row.operator("node.add_node", text="Terrain & Biome Builder", icon='RNDCURVE').type = "Qwen4NodeTerrainBuilder"
    row = box.row()
    row.operator("node.add_node", text="Studio & Sky Environment", icon='WORLD').type = "Qwen4NodeWorldEnv"
    
    # Submenu 3: Mesh & Pipeline
    box = layout.box()
    box.label(text="Mesh & Pipeline", icon='MOD_ARRAY')
    row = box.row()
    row.operator("node.add_node", text="Execute Code", icon='PLAY').type = "Qwen4NodeExecCode"
    row.operator("node.add_node", text="Mesh Polish & Pivot", icon='MOD_BEVEL').type = "Qwen4NodeMeshPolish"
    row = box.row()
    row.operator("node.add_node", text="GameDev Prep", icon='MOD_ARRAY').type = "Qwen4NodeGameDevPrep"
    row.operator("node.add_node", text="Batch Export", icon='EXPORT').type = "Qwen4NodeBatchExport"
    row = box.row()
    row.operator("node.add_node", text="Auto-LOD & Retopo", icon='MOD_DECIM').type = "Qwen4NodeAutoLOD"
    row.operator("node.add_node", text="Cycles Texture Baker", icon='IMAGE').type = "Qwen4NodeTextureBaker"
    row = box.row()
    row.operator("node.add_node", text="Iterative Refiner", icon='MOD_SIMPLEDEFORM').type = "Qwen4NodeIterativeRefiner"
    row = box.row()
    row.operator("node.add_node", text="Physics & Cloth Sim", icon='MOD_CLOTH').type = "Qwen4NodePhysicsSim"
    row.operator("node.add_node", text="Cycles Render & Post-FX", icon='CAMERA_DATA').type = "Qwen4NodeRenderOutput"
    row = box.row()
    row.operator("node.add_node", text="Particle & VFX Emitter", icon='PHYSICS').type = "Qwen4NodeVFXParticles"
    row.operator("node.add_node", text="Mantaflow Fluid & Smoke", icon='MOD_FLUIDSIM').type = "Qwen4NodeMantaflowSim"
    row.operator("node.add_node", text="Surface Scatter (GN)", icon='GROUP').type = "Qwen4NodeSurfaceScatter"
    row.operator("node.add_node", text="MoGraph Field Effector", icon='MOD_ARRAY').type = "Qwen4NodeMoGraphEffector"
    row.operator("node.add_node", text="Animation Video Render", icon='RENDER_ANIMATION').type = "Qwen4NodeVideoRender"
    row = box.row()
    row.operator("node.add_node", text="Boolean & Kitbash", icon='MOD_BOOLEAN').type = "Qwen4NodeBooleanKitbash"
    row.operator("node.add_node", text="Array & Radial Cloner", icon='MOD_ARRAY').type = "Qwen4NodeClonerArray"
    row = box.row()
    row.operator("node.add_node", text="Symmetry & Mirror Weld", icon='MOD_MIRROR').type = "Qwen4NodeSymmetryMirror"
    row.operator("node.add_node", text="Voxel Remesh & Smooth", icon='MOD_REMESH').type = "Qwen4NodeVoxelRemesh"
    row = box.row()
    row.operator("node.add_node", text="Multi-Mat to 1 Atlas Baker", icon='RENDER_RESULT').type = "Qwen4NodeMultiMatBaker"
    row.operator("node.add_node", text="Collection & Prefab Group", icon='OUTLINER_COLLECTION').type = "Qwen4NodeSceneOrganizer"
    row.operator("node.add_node", text="Multi-Cam Timeline Switcher", icon='CAMERA_DATA').type = "Qwen4NodeCameraSwitcher"
    row = box.row()
    row.operator("node.add_node", text="Mark as Blender Asset", icon='ASSET_MANAGER').type = "Qwen4NodeAssetMarker"
    row = box.row()
    row.operator("node.add_node", text="Audio-Reactive Animator", icon='SOUND').type = "Qwen4NodeAudioReactor"
    row.operator("node.add_node", text="Rig Pose & Mirror Tool", icon='POSE_HLT').type = "Qwen4NodePoseController"


def register():
    """Register all node-graph classes in dependency order (idempotent)."""
    # 1. Sockets (base types)
    for cls in sockets.CLASSES:
        safe_register_class(cls)

    # 2. Tree type + scene props
    for cls in tree.CLASSES:
        safe_register_class(cls)
    safe_set_scene_property("qwen4_props", bpy.props.PointerProperty(type=tree.Qwen4SceneProps))

    # 3. Node status / preview operators (drawn by Qwen4Node.draw_buttons)
    for cls in node_status.CLASSES:
        safe_register_class(cls)

    # 4. AI nodes
    for cls in nodes_ai.CLASSES:
        safe_register_class(cls)

    # 5. Builder nodes
    for cls in nodes_builders.CLASSES:
        safe_register_class(cls)

    # 6. Extended nodes
    for cls in nodes_extended.CLASSES:
        safe_register_class(cls)

    # 7. v3.0 Production & Kitbash Suite nodes
    for cls in nodes_v3.CLASSES:
        safe_register_class(cls)

    # 8. v4.0 Procedural & Sculpting Suite nodes
    for cls in nodes_v4.CLASSES:
        safe_register_class(cls)

    # 9. v6.0 Audio & Environment Suite nodes
    for cls in nodes_v6.CLASSES:
        safe_register_class(cls)

    # 10. v8.0 Motion & Mantaflow VFX Suite nodes
    for cls in nodes_v8.CLASSES:
        safe_register_class(cls)

    # 11. Node Architect (AI Graph Generator)
    for cls in node_architect.CLASSES:
        safe_register_class(cls)

    # 12. Graph Debugger (Test & Auto-Fix)
    for cls in node_debugger.CLASSES:
        safe_register_class(cls)

    # 13. Executor
    for cls in executor.CLASSES:
        safe_register_class(cls)

    # 14. Add nodes to NODE_MT_add menu
    bpy.types.NODE_MT_add.append(_add_qwen4_nodes_to_menu)

    # 15. Start history polling
    history.start_polling()


def unregister():
    """Unregister all node-graph classes in reverse order (idempotent)."""
    # Stop history polling + clear all histories
    history.stop_polling()
    history.clear_all_histories()

    # Clear the graph execution cache
    graph_cache.invalidate_all()

    # 0. Remove from NODE_MT_add menu
    bpy.types.NODE_MT_add.remove(_add_qwen4_nodes_to_menu)

    # 1. Executor
    for cls in reversed(executor.CLASSES):
        safe_unregister_class(cls)

    # 2. Graph Debugger (Test & Auto-Fix)
    for cls in reversed(node_debugger.CLASSES):
        safe_unregister_class(cls)

    # 3. Node Architect (AI Graph Generator)
    for cls in reversed(node_architect.CLASSES):
        safe_unregister_class(cls)

    # 4. v6.0 Audio & Environment Suite nodes
    for cls in reversed(nodes_v6.CLASSES):
        safe_unregister_class(cls)

    # 5. v8.0 Motion & Mantaflow VFX Suite nodes
    for cls in reversed(nodes_v8.CLASSES):
        safe_unregister_class(cls)

    # 6. v4.0 Procedural & Sculpting Suite nodes
    for cls in reversed(nodes_v4.CLASSES):
        safe_unregister_class(cls)

    # 7. v3.0 Production & Kitbash Suite nodes
    for cls in reversed(nodes_v3.CLASSES):
        safe_unregister_class(cls)

    # 8. Extended nodes
    for cls in reversed(nodes_extended.CLASSES):
        safe_unregister_class(cls)

    # 9. Builder nodes
    for cls in reversed(nodes_builders.CLASSES):
        safe_unregister_class(cls)

    # 10. AI nodes
    for cls in reversed(nodes_ai.CLASSES):
        safe_unregister_class(cls)

    # 11. Tree type + scene props
    safe_del_scene_property("qwen4_props")
    for cls in reversed(tree.CLASSES):
        safe_unregister_class(cls)

    # 12. Node status / preview operators
    for cls in reversed(node_status.CLASSES):
        safe_unregister_class(cls)

    # 13. Sockets
    for cls in reversed(sockets.CLASSES):
        safe_unregister_class(cls)
