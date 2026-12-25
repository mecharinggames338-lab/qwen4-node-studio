# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Workspace manager.

Creates a ComfyUI-style workspace:
  Left  — 3D Viewport in Material Preview shading
  Right — Node Editor set to Qwen4NodeTree
  Panel — Run Graph button in the 3D Viewport sidebar
"""

import json
import os

import bpy
import bpy.app.handlers

from ..bridge import basalt_server
from ..node_graph import history
from ..node_graph.executor import get_backup_path
from ..node_graph.llm_client import CODE_TEXT_DATABLOCK, ERROR_LOG_DATABLOCK
from ..node_graph.node_architect import auto_layout_graph
from ..node_graph.reroute import is_reroute, resolve_reroute_source
from ..node_graph.tree import get_or_create_tree

# ---------------------------------------------------------------------------
# Operator: Create Qwen4 Workspace
# ---------------------------------------------------------------------------

class Qwen4_OT_create_workspace(bpy.types.Operator):
    """Create the Qwen4 Comfy workspace layout."""
    bl_idname = "qwen4.create_workspace"
    bl_label = "Create Qwen4 Workspace"
    bl_options = {'REGISTER'}  # noqa: RUF012

    def execute(self, context):
        window = context.window
        if window is None:
            self.report({'ERROR'}, "No window available")
            return {'CANCELLED'}

        screen = window.screen

        # Ensure we have at least 2 areas
        if len(screen.areas) < 2:
            # Split the largest area
            largest = max(screen.areas, key=lambda a: a.width * a.height)
            rect = largest.rect.copy()
            # Split vertically (left/right)
            split_x = rect.x + rect.width * 0.5
            new_rect = bpy.types.UVRect(
                x=split_x, y=rect.y,
                width=rect.width * 0.5, height=rect.height,
            )
            area_split = screen.areas.split(type='VERTICAL')
            if area_split:
                area_split.rect = new_rect

        # Configure areas
        areas = screen.areas
        viewport_area = None
        node_area = None

        for area in areas:
            if area.type == 'VIEW_3D':
                if viewport_area is None:
                    viewport_area = area
                else:
                    node_area = area
            elif area.type == 'NODE_EDITOR' and node_area is None:
                node_area = area

        # If we don't have a node editor, convert one
        if node_area is None and len(areas) >= 2:
            # Use the second area
            node_area = areas[1]
            node_area.type = 'NODE_EDITOR'

        if node_area is None:
            self.report({'WARNING'}, "Could not set up Node Editor area")
            return {'FINISHED'}

        # Set up 3D Viewport
        if viewport_area:
            viewport_area.type = 'VIEW_3D'
            for space in viewport_area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.type = 'MATERIAL'
                    space.overlay.show_overlays = True

        # Set up Node Editor
        node_area.type = 'NODE_EDITOR'
        for space in node_area.spaces:
            if space.type == 'NODE_EDITOR':
                # Create or get the Qwen4 tree
                tree = get_or_create_tree("Qwen4Tree")
                history.snapshot_tree(tree)
                space.tree_type = 'Qwen4NodeTree'
                space.node_tree = tree
                space.node_tree.use_fake_user = True

        # Update scene property
        if hasattr(context.scene, 'qwen4_props'):
            context.scene.qwen4_props.tree_name = "Qwen4Tree"

        self.report({'INFO'}, "Qwen4 workspace created")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Operator: Create Template Graph
# ---------------------------------------------------------------------------

class Qwen4_OT_create_template_graph(bpy.types.Operator):
    """Create a basic template graph with Prompt, SceneContext, LLM, ExecCode nodes."""
    bl_idname = "qwen4.create_template_graph"
    bl_label = "Create Template Graph"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    def execute(self, context):
        # Get or create the tree
        tree = get_or_create_tree("Qwen4Tree")
        history.snapshot_tree(tree)
        
        # Clear existing nodes and links
        tree.nodes.clear()
        tree.links.clear()
        
        # Create nodes with positions
        prompt_node = tree.nodes.new(type='Qwen4NodePrompt')
        prompt_node.location = (-600, 0)
        prompt_node.prompt_text = "Create a simple cube mesh"
        
        context_node = tree.nodes.new(type='Qwen4NodeSceneContext')
        context_node.location = (-600, -200)
        
        llm_node = tree.nodes.new(type='Qwen4NodeLLM')
        llm_node.location = (-200, 0)
        
        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (200, 0)
        
        # Create links
        # Prompt -> LLM
        tree.links.new(prompt_node.outputs["Prompt"], llm_node.inputs["Prompt"])
        
        # SceneContext -> LLM
        tree.links.new(context_node.outputs["Context"], llm_node.inputs["Context"])
        
        # LLM -> ExecCode
        tree.links.new(llm_node.outputs["Code"], exec_node.inputs["Code"])
        
        self.report({'INFO'}, "Template graph created with 4 nodes")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Operator: Create Graph Preset
# ---------------------------------------------------------------------------


def _build_kitbash_pbr_preset(tree):
    """SelectObject(Base) + SelectObject(Cutter) -> Boolean -> PBRLoader -> GameDevPrep"""
    base = tree.nodes.new(type='Qwen4NodeSelectObject')
    base.location = (-800, 100)

    cutter = tree.nodes.new(type='Qwen4NodeSelectObject')
    cutter.location = (-800, -150)

    boolean = tree.nodes.new(type='Qwen4NodeBooleanKitbash')
    boolean.location = (-450, 0)

    pbr = tree.nodes.new(type='Qwen4NodePBRFolderLoader')
    pbr.location = (-100, 0)

    gamedev = tree.nodes.new(type='Qwen4NodeGameDevPrep')
    gamedev.location = (250, 0)

    tree.links.new(base.outputs["Object"], boolean.inputs["Base"])
    tree.links.new(cutter.outputs["Object"], boolean.inputs["Cutter"])
    tree.links.new(boolean.outputs["Base"], pbr.inputs["Target"])
    tree.links.new(pbr.outputs["Target"], gamedev.inputs["Object"])


def _build_terrain_cinema_preset(tree):
    """Prompt -> TerrainBuilder -> ExecCode -> CameraSwitcher -> VideoRender -> ImagePreview"""
    prompt = tree.nodes.new(type='Qwen4NodePrompt')
    prompt.location = (-1000, 0)
    prompt.prompt_text = "Create a procedural terrain with grass, rock and snow biomes"

    terrain = tree.nodes.new(type='Qwen4NodeTerrainBuilder')
    terrain.location = (-650, 0)

    exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
    exec_node.location = (-300, 0)

    cams = tree.nodes.new(type='Qwen4NodeCameraSwitcher')
    cams.location = (50, 0)

    video = tree.nodes.new(type='Qwen4NodeVideoRender')
    video.location = (400, 0)

    preview = tree.nodes.new(type='Qwen4NodeImagePreview')
    preview.location = (750, 0)

    tree.links.new(prompt.outputs["Prompt"], terrain.inputs["Prompt"])
    tree.links.new(terrain.outputs["Code"], exec_node.inputs["Code"])
    tree.links.new(exec_node.outputs["Result"], cams.inputs["Target"])
    tree.links.new(cams.outputs["Target"], video.inputs["Target"])
    tree.links.new(video.outputs["PreviewImage"], preview.inputs["Image"])


class Qwen4_OT_create_graph_preset(bpy.types.Operator):
    """Create a complex graph preset."""
    bl_idname = "qwen4.create_graph_preset"
    bl_label = "Create Graph Preset"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    preset_type: bpy.props.EnumProperty(
        name="Preset",
        description="Select graph preset",
        items=[
            ('MESH_GEN', "Генерация меша", "Generate mesh from prompt"),
            ('GEONODES', "Процедурный Geometry Nodes", "Procedural Geometry Nodes"),
            ('PBR_VISION', "PBR Материал + Визуальный контроль", "PBR material with visual feedback"),
            ('GAMEDEV', "Полный GameDev-конвейер", "Full GameDev pipeline (Mesh -> UV/UCX -> Export)"),
            ('RIGGING', "Аврриггинг скелета", "Auto-rigging with skeleton generation"),
            ('SHADER_ONLY', "Только шейдер", "Shader generation without vision feedback"),
            ('FULL_PIPELINE', "Полный конвейер с контролем", "Full pipeline with visual feedback loop"),
            ('QUICK_MESH', "Быстрый меш", "Quick mesh generation without context"),
            ('KITBASH_PBR', "Kitbash + PBR", "Boolean kitbash then auto PBR material from a texture folder"),
            ('TERRAIN_CINEMA', "Ландшафт + мульти-кам", "Procedural terrain, render animation and multi-camera cuts"),
            ('SCIFI_GREEBLE', "Sci-Fi Greeble-конвейер", "LLM mesh -> mirror weld -> sci-fi greeble panels -> GameDev prep"),
        ],
        default='MESH_GEN',
    )

    def execute(self, context):
        tree = get_or_create_tree("Qwen4Tree")
        history.snapshot_tree(tree)
        tree.nodes.clear()
        tree.links.clear()

        if self.preset_type == 'MESH_GEN':
            self._create_mesh_gen_preset(tree)
        elif self.preset_type == 'GEONODES':
            self._create_geonodes_preset(tree)
        elif self.preset_type == 'PBR_VISION':
            self._create_pbr_vision_preset(tree)
        elif self.preset_type == 'GAMEDEV':
            self._create_gamedev_preset(tree)
        elif self.preset_type == 'RIGGING':
            self._create_rigging_preset(tree)
        elif self.preset_type == 'SHADER_ONLY':
            self._create_shader_only_preset(tree)
        elif self.preset_type == 'FULL_PIPELINE':
            self._create_full_pipeline_preset(tree)
        elif self.preset_type == 'QUICK_MESH':
            self._create_quick_mesh_preset(tree)
        elif self.preset_type == 'KITBASH_PBR':
            self._create_kitbash_pbr_preset(tree)
        elif self.preset_type == 'TERRAIN_CINEMA':
            self._create_terrain_cinema_preset(tree)
        elif self.preset_type == 'SCIFI_GREEBLE':
            self._create_scifi_greeble_preset(tree)

        self.report({'INFO'}, f"Preset '{self.preset_type}' created")
        return {'FINISHED'}

    def _create_mesh_gen_preset(self, tree):
        """Prompt -> LLM -> ExecCode"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-600, 0)
        prompt.prompt_text = "Create a simple mesh"

        llm = tree.nodes.new(type='Qwen4NodeLLM')
        llm.location = (-200, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (200, 0)

        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        tree.links.new(llm.outputs["Code"], exec_node.inputs["Code"])

    def _create_geonodes_preset(self, tree):
        """Prompt + Context + Target -> GeoNodes -> ExecCode"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-800, 0)
        prompt.prompt_text = "Create procedural geometry"

        context = tree.nodes.new(type='Qwen4NodeSceneContext')
        context.location = (-800, -200)

        target = tree.nodes.new(type='Qwen4NodeSelectObject')
        target.location = (-800, -400)

        geonodes = tree.nodes.new(type='Qwen4NodeGeoNodes')
        geonodes.location = (-400, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (0, 0)

        tree.links.new(prompt.outputs["Prompt"], geonodes.inputs["Prompt"])
        tree.links.new(context.outputs["Context"], geonodes.inputs["Context"])
        tree.links.new(target.outputs["Object"], geonodes.inputs["Target"])
        tree.links.new(geonodes.outputs["Code"], exec_node.inputs["Code"])

    def _create_pbr_vision_preset(self, tree):
        """Prompt + Target -> ShaderPBR -> ExecCode -> VisionCritic"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-800, 0)
        prompt.prompt_text = "Create PBR material"

        target = tree.nodes.new(type='Qwen4NodeSelectObject')
        target.location = (-800, -200)

        shader = tree.nodes.new(type='Qwen4NodeShaderPBR')
        shader.location = (-400, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (0, 0)

        vision = tree.nodes.new(type='Qwen4NodeVisionCritic')
        vision.location = (400, 0)

        tree.links.new(prompt.outputs["Prompt"], shader.inputs["Prompt"])
        tree.links.new(target.outputs["Object"], shader.inputs["Target"])
        tree.links.new(shader.outputs["Code"], exec_node.inputs["Code"])
        tree.links.new(exec_node.outputs["Result"], vision.inputs["Code"])

    def _create_gamedev_preset(self, tree):
        """Prompt -> LLM -> ExecCode -> MeshPolish -> GameDevPrep -> BatchExport"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-1000, 0)
        prompt.prompt_text = "Create game-ready mesh"

        llm = tree.nodes.new(type='Qwen4NodeLLM')
        llm.location = (-600, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (-200, 0)

        polish = tree.nodes.new(type='Qwen4NodeMeshPolish')
        polish.location = (200, 0)

        gamedev = tree.nodes.new(type='Qwen4NodeGameDevPrep')
        gamedev.location = (600, 0)

        export = tree.nodes.new(type='Qwen4NodeBatchExport')
        export.location = (1000, 0)

        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        tree.links.new(llm.outputs["Code"], exec_node.inputs["Code"])
        tree.links.new(exec_node.outputs["Result"], polish.inputs["Target"])
        tree.links.new(polish.outputs["Target"], gamedev.inputs["Object"])
        tree.links.new(gamedev.outputs["Result"], export.inputs["Target"])

    def _create_rigging_preset(self, tree):
        """Prompt + Target -> AutoRig -> ExecCode"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-600, 0)
        prompt.prompt_text = "Create skeleton and bind mesh"

        target = tree.nodes.new(type='Qwen4NodeSelectObject')
        target.location = (-600, -200)

        autorig = tree.nodes.new(type='Qwen4NodeAutoRig')
        autorig.location = (-200, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (200, 0)

        tree.links.new(prompt.outputs["Prompt"], autorig.inputs["Prompt"])
        tree.links.new(target.outputs["Object"], autorig.inputs["Target"])
        tree.links.new(autorig.outputs["Code"], exec_node.inputs["Code"])

    def _create_shader_only_preset(self, tree):
        """Prompt + Target -> ShaderPBR -> ExecCode"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-600, 0)
        prompt.prompt_text = "Create PBR shader"

        target = tree.nodes.new(type='Qwen4NodeSelectObject')
        target.location = (-600, -200)

        shader = tree.nodes.new(type='Qwen4NodeShaderPBR')
        shader.location = (-200, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (200, 0)

        tree.links.new(prompt.outputs["Prompt"], shader.inputs["Prompt"])
        tree.links.new(target.outputs["Object"], shader.inputs["Target"])
        tree.links.new(shader.outputs["Code"], exec_node.inputs["Code"])

    def _create_full_pipeline_preset(self, tree):
        """Prompt + Context -> LLM -> ExecCode -> VisionCritic -> MeshPolish -> BatchExport"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-1000, 0)
        prompt.prompt_text = "Create and refine mesh"

        context = tree.nodes.new(type='Qwen4NodeSceneContext')
        context.location = (-1000, -200)

        llm = tree.nodes.new(type='Qwen4NodeLLM')
        llm.location = (-600, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (-200, 0)

        vision = tree.nodes.new(type='Qwen4NodeVisionCritic')
        vision.location = (200, 0)

        polish = tree.nodes.new(type='Qwen4NodeMeshPolish')
        polish.location = (600, 0)

        export = tree.nodes.new(type='Qwen4NodeBatchExport')
        export.location = (1000, 0)

        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        tree.links.new(context.outputs["Context"], llm.inputs["Context"])
        tree.links.new(llm.outputs["Code"], exec_node.inputs["Code"])
        tree.links.new(exec_node.outputs["Result"], vision.inputs["Code"])
        tree.links.new(vision.outputs["Code"], polish.inputs["Target"])
        tree.links.new(polish.outputs["Target"], export.inputs["Target"])

    def _create_quick_mesh_preset(self, tree):
        """Prompt -> LLM -> ExecCode (minimal)"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-400, 0)
        prompt.prompt_text = "Create a cube"

        llm = tree.nodes.new(type='Qwen4NodeLLM')
        llm.location = (0, 0)

        exec_node = tree.nodes.new(type='Qwen4NodeExecCode')
        exec_node.location = (400, 0)

        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        tree.links.new(llm.outputs["Code"], exec_node.inputs["Code"])

    def _create_kitbash_pbr_preset(self, tree):
        """SelectObject(Base) + SelectObject(Cutter) -> Boolean -> PBRLoader -> GameDevPrep"""
        _build_kitbash_pbr_preset(tree)

    def _create_terrain_cinema_preset(self, tree):
        """Prompt -> TerrainBuilder -> ExecCode -> CameraSwitcher -> VideoRender -> ImagePreview"""
        _build_terrain_cinema_preset(tree)

    def _create_scifi_greeble_preset(self, tree):
        """Prompt -> LLM -> SymmetryMirror -> GreebleDetailer -> GameDevPrep"""
        prompt = tree.nodes.new(type='Qwen4NodePrompt')
        prompt.location = (-1000, 0)
        prompt.prompt_text = "Create a sci-fi hard-surface panel mesh"

        llm = tree.nodes.new(type='Qwen4NodeLLM')
        llm.location = (-600, 0)

        mirror = tree.nodes.new(type='Qwen4NodeSymmetryMirror')
        mirror.location = (-200, 0)

        greeble = tree.nodes.new(type='Qwen4NodeGreebleDetailer')
        greeble.location = (200, 0)

        gamedev = tree.nodes.new(type='Qwen4NodeGameDevPrep')
        gamedev.location = (600, 0)

        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        tree.links.new(llm.outputs["Code"], mirror.inputs["Target"])
        tree.links.new(mirror.outputs["Target"], greeble.inputs["Target"])
        tree.links.new(greeble.outputs["Target"], gamedev.inputs["Object"])

# ---------------------------------------------------------------------------
# Workflow save / load helpers (JSON, ComfyUI-style)
# ---------------------------------------------------------------------------

# Built-in / runtime node properties that must NOT be serialised.
_SKIP_NODE_PROPS = {
    'name', 'label', 'location', 'location_absolute', 'width', 'height',
    'color', 'use_custom_color', 'dimensions', 'type', 'select', 'hide',
    'mute', 'lock', 'parent', 'warning_propagation', 'inputs',
    'outputs', 'internal_links', 'bl_idname', 'bl_label',
    'last_error', 'attempts_used',
    '_q4_time', '_q4_time_cached',
}


def _get_qwen4_tree(context):
    """Find the active Qwen4NodeTree from the scene, else any in bpy.data."""
    scene = context.scene
    if scene is not None and hasattr(scene, 'qwen4_props'):
        tree = bpy.data.node_groups.get(scene.qwen4_props.tree_name)
        if tree is not None and tree.bl_idname == "Qwen4NodeTree":
            return tree
    for tree in bpy.data.node_groups:
        if tree.bl_idname == "Qwen4NodeTree":
            return tree
    return None


def _serialize_node_props(node):
    """Collect settable scalar properties of *node* into a plain dict."""
    props = {}
    for prop in node.bl_rna.properties:
        name = prop.identifier
        if name in _SKIP_NODE_PROPS or prop.is_readonly:
            continue
        ptype = prop.type
        if ptype not in ('BOOLEAN', 'INT', 'FLOAT', 'STRING', 'ENUM'):
            continue
        try:
            value = getattr(node, name)
        except Exception:  # noqa: BLE001, S112
            continue
        try:
            if ptype == 'BOOLEAN':
                props[name] = bool(value)
            elif ptype == 'INT':
                props[name] = int(value)
            elif ptype == 'FLOAT':
                props[name] = float(value)
            else:  # STRING / ENUM
                props[name] = str(value)
        except (TypeError, ValueError):
            # Property reports a scalar RNA type but returns a non-scalar
            # value (e.g. a Vector) — skip it rather than crash.
            continue
    return props


def _serialize_tree(tree):
    """Serialize a node tree (nodes + locations + props + links) to a dict.

    NodeFrames are persisted too (with ``width``/``height``); parented nodes
    keep their frame-relative ``location`` plus a ``parent`` name reference so
    the stage grouping survives a save/load round-trip.
    """
    nodes = []
    for idx, node in enumerate(tree.nodes):
        loc = node.location
        entry = {
            "id": idx,
            "type": node.bl_idname,
            "name": node.name,
            "location": [round(float(loc[0]), 1), round(float(loc[1]), 1)],
            "props": _serialize_node_props(node),
        }
        if node.bl_idname == "NodeFrame":
            entry["width"] = round(float(node.width), 1)
            entry["height"] = round(float(node.height), 1)
            entry["label"] = node.label
        elif node.parent is not None:
            entry["parent"] = node.parent.name
        nodes.append(entry)
    links = []
    for link in tree.links:
        entry = {
            "from_node": link.from_node.name,
            "from_socket": link.from_socket.name,
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
        }
        # Reroute bend points are transparent: when a link originates from a
        # NodeReroute, also record the *effective* source (the real node
        # feeding the reroute chain). Deserialization uses it as a fallback
        # when the reroute node itself is missing from the file, so the data
        # flow survives even if the visual routing points are dropped.
        if is_reroute(link.from_node):
            src = resolve_reroute_source(link)
            if src is not None and src.node is not None:
                entry["eff_from_node"] = src.node.name
                entry["eff_from_socket"] = src.name
        links.append(entry)
    return {"tree_name": tree.name, "nodes": nodes, "links": links}


def _deserialize_node_props(node, props):
    """Apply saved properties to *node* (best-effort, like _build_graph)."""
    for name, value in props.items():
        if not hasattr(node, name):
            continue
        try:
            setattr(node, name, value)
        except (TypeError, ValueError, AttributeError):
            pass


def _deserialize_tree(tree, data):
    """Rebuild a node tree from serialized *data*. Returns (nodes, links)."""
    tree.links.clear()
    tree.nodes.clear()

    name_map = {}
    nc = 0
    frame_names = set()
    for nd in data.get("nodes", []):
        ntype = nd.get("type", "")
        if not ntype:
            continue
        try:
            node = tree.nodes.new(type=ntype)
        except TypeError:
            continue
        saved_name = nd.get("name")
        if saved_name:
            try:
                node.name = saved_name
            except (TypeError, ValueError):
                pass
        loc = nd.get("location")
        if loc and len(loc) >= 2:
            node.location = (loc[0], loc[1])
        if ntype == "NodeFrame":
            # Frames are created before their children are parented below.
            w = nd.get("width")
            h = nd.get("height")
            if w:
                node.width = float(w)
            if h:
                node.height = float(h)
            flabel = nd.get("label")
            if flabel:
                node.label = flabel
            frame_names.add(node.name)
        _deserialize_node_props(node, nd.get("props", {}))
        name_map[node.name] = node
        nc += 1

    # Re-attach parented nodes to their frames (after all frames exist).
    # ``parent=`` rebases ``location`` to frame-relative while preserving the
    # canvas position, so position each child at its absolute spot first.
    for nd in data.get("nodes", []):
        parent_name = nd.get("parent")
        if not parent_name or parent_name not in frame_names:
            continue
        node = name_map.get(nd.get("name"))
        frame = name_map.get(parent_name)
        if node is None or frame is None:
            continue
        loc = nd.get("location")
        if loc and len(loc) >= 2:
            node.location = (frame.location.x + loc[0],
                             frame.location.y + loc[1])
        node.parent = frame

    lc = 0
    for ld in data.get("links", []):
        from_node = name_map.get(ld.get("from_node"))
        from_socket_name = ld.get("from_socket", "")
        # Fallback: if the raw source node is missing (e.g. a reroute that was
        # dropped from the file), use the recorded effective source instead so
        # the data flow is preserved.
        if from_node is None and ld.get("eff_from_node"):
            from_node = name_map.get(ld["eff_from_node"])
            from_socket_name = ld.get("eff_from_socket", from_socket_name)
        to_node = name_map.get(ld.get("to_node"))
        if from_node is None or to_node is None:
            continue
        out_sock = from_node.outputs.get(from_socket_name)
        in_sock = to_node.inputs.get(ld.get("to_socket", ""))
        if out_sock is None or in_sock is None:
            continue
        try:
            tree.links.new(out_sock, in_sock)
            lc += 1
        except Exception:  # noqa: BLE001, S110
            pass

    return nc, lc


# ---------------------------------------------------------------------------
# Workflow Library (bundled templates + user saves, v7.0)
# ---------------------------------------------------------------------------


def _library_dir():
    """Absolute path of the add-on's ``workflows/`` library directory."""
    addon_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(addon_root, "workflows")


def _library_names():
    """Sorted workflow names (file stems) currently stored in the library."""
    try:
        return sorted(
            os.path.splitext(f)[0]
            for f in os.listdir(_library_dir())
            if f.lower().endswith(".json")
        )
    except OSError:
        return []


def _sanitize_workflow_name(name):
    """Strip a user-typed workflow name down to a safe file stem."""
    cleaned = "".join(
        ch for ch in (name or "").strip()
        if ch.isalnum() or ch in "-_."
    )
    return cleaned.strip(". ")


def _library_enum_items(self, context):
    """Dynamic dropdown items for the workflow library panel."""
    names = _library_names()
    if not names:
        return (("NONE", "— библиотека пуста —", "No saved graphs yet"),)
    return tuple((n, n, f"Workflow Library: {n}") for n in names)


class Qwen4_OT_save_library_workflow(bpy.types.Operator):
    """Save the current graph into the add-on's Workflow Library."""

    bl_idname = "qwen4.save_library_workflow"
    bl_label = "Сохранить в библиотеку"
    bl_options = {'REGISTER'}  # noqa: RUF012

    name: bpy.props.StringProperty(
        name="Имя",
        description="Workflow library file name (workflows/<name>.json)",
        default="graph",
    )

    def execute(self, context):
        tree = _get_qwen4_tree(context)
        if tree is None:
            self.report({'ERROR'}, "Нет графа Qwen4 в сцене")
            return {'CANCELLED'}
        stem = _sanitize_workflow_name(self.name)
        if not stem:
            self.report({'ERROR'}, "Укажите имя графа")
            return {'CANCELLED'}
        try:
            lib_dir = _library_dir()
            os.makedirs(lib_dir, exist_ok=True)
            data = _serialize_tree(tree)
            path = os.path.join(lib_dir, stem + ".json")
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            self.report({'ERROR'}, f"Не удалось сохранить граф: {e}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Библиотека: сохранено «{stem}»")
        return {'FINISHED'}


class Qwen4_OT_load_library_workflow(bpy.types.Operator):
    """Load a graph from the add-on's Workflow Library."""

    bl_idname = "qwen4.load_library_workflow"
    bl_label = "Загрузить из библиотеки"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    name: bpy.props.EnumProperty(
        name="Граф",
        description="Workflow library entry",
        items=_library_enum_items,
    )

    def execute(self, context):
        if not self.name or self.name == "NONE":
            self.report({'ERROR'}, "Библиотека пуста")
            return {'CANCELLED'}
        path = os.path.join(_library_dir(), self.name + ".json")
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            self.report({'ERROR'}, f"Не удалось загрузить граф: {e}")
            return {'CANCELLED'}

        tree = _get_qwen4_tree(context)
        if tree is None:
            tree = get_or_create_tree()
        if tree is None:
            self.report({'ERROR'}, "Не удалось создать граф Qwen4")
            return {'CANCELLED'}

        nc, lc = _deserialize_tree(tree, data)
        history.snapshot_tree(tree)

        from ..node_graph import graph_cache
        graph_cache.invalidate(tree)

        self.report({'INFO'}, f"Библиотека: «{self.name}» — {nc} нод, {lc} связей")
        return {'FINISHED'}


class Qwen4_PT_run_graph(bpy.types.Panel):
    """Panel in the 3D Viewport sidebar for running the node graph."""
    bl_label = "Qwen4 Node Studio"
    bl_idname = "QWEN4_PT_run_graph"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Qwen4"

    @classmethod
    def poll(cls, context):
        """Only show panel when scene has qwen4_props."""
        return hasattr(context.scene, 'qwen4_props')

    def draw(self, context):
        layout = self.layout
        props = getattr(context.scene, 'qwen4_props', None)
        is_running = bool(props.is_running) if props is not None else False

        # Force checkbox (bypass cache)
        row = layout.row()
        row.enabled = not is_running
        row.prop(props, "qwen4_force_run", text="Force (bypass cache)")

        # Run button (disabled while a graph is executing)
        row = layout.row()
        row.scale_y = 1.5
        row.enabled = not is_running
        op = row.operator("qwen4.run_graph", icon='PLAY', text="Run Graph")
        op.force = props.qwen4_force_run if props is not None else False

        # Run-to-selected button (only the active node + its ancestors)
        row = layout.row()
        row.enabled = not is_running
        op = row.operator(
            "qwen4.run_selected", icon='RESTRICT_SELECT_OFF',
            text="Run Selected Node")
        op.force = props.qwen4_force_run if props is not None else False

        # Graph Test & Auto-Fix (static audit + LLM JSON patch)
        row = layout.row()
        row.enabled = not is_running
        row.operator(
            "qwen4.test_and_fix_graph", icon='FILE_REFRESH',
            text="Тест и авто-фикс графа")

        # Running indicator
        if is_running:
            row = layout.row(align=True)
            row.label(text="Выполняется...", icon='TIME')

        # Template button
        row = layout.row()
        row.operator("qwen4.create_template_graph", icon='FILE_TEXT', text="Создать базовый граф (Шаблон)")

        # Preset dropdown
        row = layout.row()
        op = row.operator("qwen4.create_graph_preset", icon='FILEBROWSER', text="Пресеты графов")
        op.preset_type = 'MESH_GEN'
        
        # AI Graph Generator button
        row = layout.row()
        row.operator("qwen4.build_ai_graph", icon='NODETREE', text="Собрать граф (AI)")

        # Clipboard quick-build button (v5.0)
        row = layout.row()
        row.operator("qwen4.paste_and_build_graph", icon='PASTEDOWN', text="Собрать граф из буфера")
        
        # Workspace button
        row = layout.row()
        row.operator("qwen4.create_workspace", icon='FORWARD', text="Setup Workspace")

        # Workflow save / load buttons
        row = layout.row(align=True)
        row.operator("qwen4.save_workflow", icon='FILE_TICK', text="Сохранить граф")
        row.operator("qwen4.load_workflow", icon='FILE_REFRESH', text="Загрузить граф")

        # Workflow Library (v7.0) — bundled templates + user saves
        box = layout.box()
        box.label(text="Библиотека графов", icon='GROUP')
        row = box.row(align=True)
        op = row.operator(
            "qwen4.save_library_workflow", icon='FILE_TICK', text="Сохранить")
        row.prop(op, "name", text="")
        row = box.row(align=True)
        op = row.operator(
            "qwen4.load_library_workflow", icon='IMPORT', text="Загрузить")
        row.prop(op, "name", text="")

        # Quick-access utilities (auto-layout, folders, error log)
        box = layout.box()
        box.label(text="Утилиты", icon='TOOL_SETTINGS')
        row = box.row()
        row.operator("qwen4.auto_layout_graph", icon='NODETREE', text="Выровнять граф")
        row = box.row(align=True)
        op = row.operator("qwen4.open_folder", icon='FILEBROWSER', text="Renders")
        op.folder_type = 'RENDERS'
        op = row.operator("qwen4.open_folder", icon='FILEBROWSER', text="Exports")
        op.folder_type = 'EXPORTS'
        row = box.row()
        row.operator("qwen4.show_last_error", icon='TEXT', text="Открыть лог / код")
        row = box.row()
        row.operator("qwen4.restore_backup", icon='LOOP_BACK', text="Откатить сцену (Backup)")
        if props is not None:
            box.prop(props, "auto_backup")

        # Tree info
        tree = None
        if props is not None:
            tree_name = props.tree_name
            tree = bpy.data.node_groups.get(tree_name)

        if tree:
            box = layout.box()
            box.label(text=f"Tree: {tree.name}", icon='NODETREE')
            box.label(text=f"Nodes: {len([n for n in tree.nodes if n.bl_idname != 'NodeFrame'])}")
            box.label(text=f"Links: {len(tree.links)}")
        else:
            layout.label(text="No Qwen4 tree found", icon='INFO')

        # Last execution status
        if props is not None:
            status = props.last_status
            if status:
                box = layout.box()
                box.label(text="Status:", icon='INFO')
                box.label(text=status[:80])

        # Bridge status
        from ..bridge import live_sync
        if live_sync._server is not None:
            layout.label(text="Bridge: Running", icon='URL')
        else:
            layout.label(text="Bridge: Stopped", icon='URL')

        # Basalt local server status + controls
        layout.separator()
        if basalt_server.is_online():
            layout.label(text="Server: Online (128K + Vision)", icon='CHECKMARK')
        else:
            layout.label(text="Server: Offline", icon='CANCEL')

        row = layout.row(align=True)
        row.operator("qwen4.start_basalt_server", icon='PLAY', text="Start")
        row.operator("qwen4.stop_basalt_server", icon='PAUSE', text="Stop")

        # Author credit
        layout.separator()
        layout.label(text="Author: mecharing", icon='USER')


# ---------------------------------------------------------------------------
# Status bar (window header) — shows the live graph / Qwen4 status
# ---------------------------------------------------------------------------

def _qwen4_statusbar_draw(self, context):
    """Draw the Qwen4 status into the 3D Viewport header (status bar).

    While a graph is executing this shows ``"Qwen4 думает... (X.Xс)"`` so the
    user can see progress even though the main thread stays responsive.
    """
    scene = getattr(context, "scene", None)
    props = getattr(scene, "qwen4_props", None) if scene is not None else None
    if props is None:
        return
    status = getattr(props, "last_status", "")
    if not status:
        return
    self.layout.label(text=status[:120], icon='URL')


_statusbar_handler = None


def register_statusbar():
    """Register the status-bar draw handler (idempotent)."""
    global _statusbar_handler
    if _statusbar_handler is not None:
        return
    try:
        _statusbar_handler = bpy.app.handlers.draw_handler_add(
            _qwen4_statusbar_draw, (None,), 'WINDOW', 'POST_PIXEL')
    except Exception:  # noqa: BLE001
        _statusbar_handler = None


def unregister_statusbar():
    """Remove the status-bar draw handler (idempotent)."""
    global _statusbar_handler
    if _statusbar_handler is None:
        return
    try:
        bpy.app.handlers.draw_handler_remove(_statusbar_handler, 'WINDOW')
    except Exception as exc:  # noqa: BLE001
        print(f"[Qwen4] Statusbar handler removal failed: {exc}")
    _statusbar_handler = None


class Qwen4_OT_save_workflow(bpy.types.Operator):
    """Save the current node graph to a JSON workflow file."""
    bl_idname = "qwen4.save_workflow"
    bl_label = "Сохранить граф"
    bl_options = {'REGISTER'}  # noqa: RUF012

    filepath: bpy.props.StringProperty(
        name="Файл",
        description="Workflow JSON file",
        default="",
        subtype='FILE_PATH',
    )
    filter_glob: bpy.props.StringProperty(
        default="*.json",
        options={'HIDDEN'},
    )

    def invoke(self, context, event):
        tree = _get_qwen4_tree(context)
        if tree is None:
            self.report({'ERROR'}, "Нет графа Qwen4 в сцене")
            return {'CANCELLED'}
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        tree = _get_qwen4_tree(context)
        if tree is None:
            self.report({'ERROR'}, "Нет графа Qwen4 в сцене")
            return {'CANCELLED'}
        try:
            data = _serialize_tree(tree)
            with open(self.filepath, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            self.report({'ERROR'}, f"Не удалось сохранить: {e}")
            return {'CANCELLED'}
        self.report(
            {'INFO'},
            f"Сохранено: {len(data['nodes'])} нод, {len(data['links'])} связей",
        )
        return {'FINISHED'}


class Qwen4_OT_load_workflow(bpy.types.Operator):
    """Load a node graph from a JSON workflow file."""
    bl_idname = "qwen4.load_workflow"
    bl_label = "Загрузить граф"
    bl_options = {'REGISTER'}  # noqa: RUF012

    filepath: bpy.props.StringProperty(
        name="Файл",
        description="Workflow JSON file",
        default="",
        subtype='FILE_PATH',
    )
    filter_glob: bpy.props.StringProperty(
        default="*.json",
        options={'HIDDEN'},
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        try:
            with open(self.filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            self.report({'ERROR'}, f"Не удалось загрузить: {e}")
            return {'CANCELLED'}

        tree = _get_qwen4_tree(context)
        if tree is None:
            tree = get_or_create_tree()
        if tree is None:
            self.report({'ERROR'}, "Не удалось создать граф Qwen4")
            return {'CANCELLED'}

        nc, lc = _deserialize_tree(tree, data)
        history.snapshot_tree(tree)
        
        # Invalidate cache after tree load
        from ..node_graph import graph_cache
        graph_cache.invalidate(tree)
        
        self.report({'INFO'}, f"Загружено: {nc} нод, {lc} связей")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Basalt local server operators
# ---------------------------------------------------------------------------

class Qwen4_OT_start_basalt_server(bpy.types.Operator):
    """Launch the local Basalt inference server in the background."""
    bl_idname = "qwen4.start_basalt_server"
    bl_label = "Start Basalt Server"
    bl_options = {'REGISTER'}  # noqa: RUF012

    def execute(self, context):
        ok, msg = basalt_server.start_server()
        if ok:
            self.report({'INFO'}, msg)
            return {'FINISHED'}
        self.report({'ERROR'}, msg)
        return {'CANCELLED'}


class Qwen4_OT_stop_basalt_server(bpy.types.Operator):
    """Stop the local Basalt server, releasing VRAM for downstream tools."""
    bl_idname = "qwen4.stop_basalt_server"
    bl_label = "Stop Basalt Server"
    bl_options = {'REGISTER'}  # noqa: RUF012

    def execute(self, context):
        ok, msg = basalt_server.stop_server()
        if ok:
            self.report({'INFO'}, msg)
            return {'FINISHED'}
        self.report({'WARNING'}, msg)
        return {'CANCELLED'}


class Qwen4_OT_auto_layout_graph(bpy.types.Operator):
    """Auto-arrange all nodes of the current tree (topological layout)."""
    bl_idname = "qwen4.auto_layout_graph"
    bl_label = "Выровнять граф"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    def execute(self, context):
        tree = _get_qwen4_tree(context)
        if tree is None or len(tree.nodes) == 0:
            self.report({'WARNING'}, "No nodes to arrange")
            return {'CANCELLED'}

        # Frames are visual grouping only: drop them (children become
        # unparented, keeping their canvas position) and arrange the rest.
        frames = [n for n in tree.nodes if n.bl_idname == "NodeFrame"]
        for f in frames:
            tree.nodes.remove(f)
        nodes = [n for n in tree.nodes if n.bl_idname != "NodeFrame"]
        auto_layout_graph(tree, nodes, 0, 250, 150)
        history.snapshot_tree(tree)
        self.report({'INFO'}, f"Auto-arranged {len(nodes)} node(s)")
        return {'FINISHED'}


class Qwen4_OT_open_folder(bpy.types.Operator):
    """Create (if needed) and open a project sub-folder in the OS file browser."""
    bl_idname = "qwen4.open_folder"
    bl_label = "Open Folder"
    bl_options = {'REGISTER'}  # noqa: RUF012

    folder_type: bpy.props.EnumProperty(
        name="Folder",
        items=[
            ('RENDERS', "Renders", "//renders"),
            ('EXPORTS', "Exports", "//exports"),
        ],
        default='RENDERS',
    )

    def execute(self, context):
        subfolder = "renders" if self.folder_type == 'RENDERS' else "exports"
        base_dir = bpy.path.abspath("//")
        folder = os.path.join(base_dir, subfolder)
        os.makedirs(folder, exist_ok=True)
        try:
            os.startfile(folder)  # Windows-only; guarded below
        except (AttributeError, OSError) as exc:
            self.report(
                {'WARNING'},
                f"Created '{folder}' but could not open it: {exc}")
            return {'FINISHED'}
        self.report({'INFO'}, f"Opened folder: {folder}")
        return {'FINISHED'}


class Qwen4_OT_show_last_error(bpy.types.Operator):
    """Show the last error log (or the LLM code transfer) in a Text Editor."""
    bl_idname = "qwen4.show_last_error"
    bl_label = "Открыть лог / код"
    bl_options = {'REGISTER'}  # noqa: RUF012

    def execute(self, context):
        # Prefer the error log; fall back to the LLM code transfer datablock.
        text = bpy.data.texts.get(ERROR_LOG_DATABLOCK)
        if text is None:
            text = bpy.data.texts.get(CODE_TEXT_DATABLOCK)
        if text is None:
            self.report({'WARNING'}, "No error log or code block found")
            return {'CANCELLED'}

        # Reuse an existing Text Editor area, otherwise switch one over.
        area = next(
            (a for a in context.window.screen.areas if a.type == 'TEXT_EDITOR'),
            None,
        )
        if area is None:
            area = context.window.screen.areas[0]
            area.type = 'TEXT_EDITOR'

        area.spaces.active.text = text
        area.tag_redraw()
        return {'FINISHED'}


class Qwen4_OT_restore_backup(bpy.types.Operator):
    """Reload the pre-run scene backup (qwen4_pre_run_backup.blend)."""
    bl_idname = "qwen4.restore_backup"
    bl_label = "Откатить сцену (Backup)"
    bl_options = {'REGISTER'}  # noqa: RUF012

    def execute(self, context):
        path = get_backup_path()
        if not os.path.isfile(path):
            self.report({'WARNING'}, f"Backup not found: {path}")
            return {'CANCELLED'}
        try:
            bpy.ops.wm.open_mainfile(filepath=path)
        except Exception as exc:  # noqa: BLE001
            self.report({'ERROR'}, f"Restore failed: {exc}")
            return {'CANCELLED'}
        history.clear_all_histories()
        self.report({'INFO'}, f"Scene restored from backup: {path}")
        return {'FINISHED'}


class Qwen4_OT_paste_and_build_graph(bpy.types.Operator):
    """Build a node graph from the clipboard text via the AI Architect."""
    bl_idname = "qwen4.paste_and_build_graph"
    bl_label = "Собрать граф из буфера"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    def execute(self, context):
        text = (context.window_manager.clipboard or "").strip()
        if not text:
            self.report({'WARNING'}, "Буфер обмена пуст")
            return {'CANCELLED'}

        tree = _get_qwen4_tree(context)
        if tree is None:
            tree = get_or_create_tree()

        gen = None
        for n in tree.nodes:
            if n.bl_idname == "Qwen4NodeGraphGenerator":
                gen = n
                break
        if gen is None:
            gen = tree.nodes.new(type="Qwen4NodeGraphGenerator")
            gen.location = (-1000, 0)

        gen.graph_prompt = text
        result = bpy.ops.qwen4.build_ai_graph()
        if 'CANCELLED' in result:
            return {'CANCELLED'}
        history.snapshot_tree(tree)
        self.report({'INFO'}, "AI Architect: сборка графа из буфера запущена")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Undo / Redo operators + Node Editor panel
# ---------------------------------------------------------------------------

class Qwen4_OT_undo(bpy.types.Operator):
    """Undo the last change in the Qwen4 node graph"""
    bl_idname = "qwen4.undo"
    bl_label = "Отменить"
    bl_options = {'REGISTER'}  # noqa: RUF012

    @classmethod
    def poll(cls, context):
        return _get_qwen4_tree(context) is not None

    def execute(self, context):
        tree = _get_qwen4_tree(context)
        if tree is None:
            self.report({'ERROR'}, "Граф не найден")
            return {'CANCELLED'}
        h = history.get_history(tree)
        if h is None or not h.can_undo():
            self.report({'INFO'}, "Нечего отменять")
            return {'CANCELLED'}
        h.undo(tree)
        return {'FINISHED'}


class Qwen4_OT_redo(bpy.types.Operator):
    """Redo the last undone change in the Qwen4 node graph"""
    bl_idname = "qwen4.redo"
    bl_label = "Повторить"
    bl_options = {'REGISTER'}  # noqa: RUF012

    @classmethod
    def poll(cls, context):
        return _get_qwen4_tree(context) is not None

    def execute(self, context):
        tree = _get_qwen4_tree(context)
        if tree is None:
            self.report({'ERROR'}, "Граф не найден")
            return {'CANCELLED'}
        h = history.get_history(tree)
        if h is None or not h.can_redo():
            self.report({'INFO'}, "Нечего повторять")
            return {'CANCELLED'}
        h.redo(tree)
        return {'FINISHED'}


class Qwen4_PT_node_editor_history(bpy.types.Panel):
    """Undo/Redo buttons in the Node Editor sidebar"""
    bl_label = "Qwen4: История"
    bl_idname = "QWEN4_PT_node_editor_history"
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "Qwen4"

    def draw(self, context):
        layout = self.layout
        tree = _get_qwen4_tree(context)
        if tree is None:
            layout.label(text="Граф не найден", icon='ERROR')
            return
        h = history.get_history(tree)
        row = layout.row()
        row.enabled = h is not None and h.can_undo()
        row.operator("qwen4.undo", icon='LOOP_BACK')
        row = layout.row()
        row.enabled = h is not None and h.can_redo()
        row.operator("qwen4.redo", icon='LOOP_FORWARDS')


# ---------------------------------------------------------------------------
# Keymap registration
# ---------------------------------------------------------------------------

def register_keymap():
    """Register Node Editor shortcuts for qwen4 (Ctrl+Enter, Ctrl+Z, Ctrl+Shift+Z, Ctrl+Y)."""
    km = bpy.app.driver_namespace.get("_qwen4_node_editor_keymap")
    if km is None:
        km = bpy.context.window_manager.keyconfigs.addon.keymaps.new(
            name='Node Editor', space_type='NODE_EDITOR', region_type='WINDOW')
        bpy.app.driver_namespace["_qwen4_node_editor_keymap"] = km
    else:
        # Idempotency: drop stale qwen4 items so repeated register() calls
        # never duplicate shortcuts.
        for stale in list(km.keymap_items):
            if stale.idname.startswith('qwen4.'):
                km.keymap_items.remove(stale)
    item = km.keymap_items.new(
        'qwen4.run_graph', type='RET', value='PRESS', ctrl=True)
    item.active = True
    item = km.keymap_items.new(
        'qwen4.undo', type='Z', value='PRESS', ctrl=True)
    item.active = True
    item = km.keymap_items.new(
        'qwen4.undo', type='Z', value='PRESS', ctrl=True, shift=True)
    item.active = True
    item = km.keymap_items.new(
        'qwen4.redo', type='Y', value='PRESS', ctrl=True)
    item.active = True
    return km


def unregister_keymap():
    """Remove all Qwen4 Node Editor shortcuts and the keymap itself."""
    km = bpy.app.driver_namespace.pop("_qwen4_node_editor_keymap", None)
    if km is None:
        return
    for item in list(km.keymap_items):
        if item.idname.startswith('qwen4.'):
            km.keymap_items.remove(item)
    # Remove the keymap object so re-enabling never leaves an orphan behind.
    try:
        bpy.context.window_manager.keyconfigs.addon.keymaps.remove(km)
    except Exception:  # noqa: BLE001, S110
        pass


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4_OT_create_workspace,
    Qwen4_OT_create_template_graph,
    Qwen4_OT_create_graph_preset,
    Qwen4_PT_run_graph,
    Qwen4_OT_save_workflow,
    Qwen4_OT_load_workflow,
    Qwen4_OT_save_library_workflow,
    Qwen4_OT_load_library_workflow,
    Qwen4_OT_start_basalt_server,
    Qwen4_OT_stop_basalt_server,
    Qwen4_OT_auto_layout_graph,
    Qwen4_OT_open_folder,
    Qwen4_OT_show_last_error,
    Qwen4_OT_restore_backup,
    Qwen4_OT_paste_and_build_graph,
    Qwen4_OT_undo,
    Qwen4_OT_redo,
    Qwen4_PT_node_editor_history,
)