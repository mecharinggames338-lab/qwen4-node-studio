# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Extended nodes.

Nodes:
  Qwen4NodeSelectObject    — pick any scene object via eyedropper
  Qwen4NodePromptCombiner  — combine multiple prompts into one
  Qwen4NodeGeoNodes        — Geometry Nodes builder with specialized prompt
  Qwen4NodeShaderPBR       — PBR shader generator
  Qwen4NodeAutoRig         — automatic rigging and skinning
  Qwen4NodeVisionCritic    — visual feedback loop with vision model
  Qwen4NodeMeshPolish      — mesh cleanup and pivot adjustment
  Qwen4NodeBatchExport     — batch export to FBX/GLB
  Qwen4NodeIterativeRefiner— iterative 360° vision-guided refinement
"""

import ast
import os
import traceback
import urllib.error

import bmesh
import bpy

from .llm_client import (
    AsyncLLMTask,
    extract_code_block,
    generate_code,
    last_error_line,
    request_llm,
    run_async_generator_sync,
    store_code_for_transfer,
    write_error_log,
)
from .nodes_ai import capture_multiview_grid
from .sockets import SOCKET_TYPES

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_socket_value(socket):
    """Read effective value: linked output first, else own default."""
    if socket is None:
        return None
    if socket.links:
        return socket.links[0].from_socket.default_value
    return socket.default_value


def _set_output(node, name, value):
    """Write a value into an output socket."""
    sock = node.outputs.get(name)
    if sock is not None:
        sock.default_value = value


# ---------------------------------------------------------------------------
# Specialized LLM builder nodes (GeoNodes / Shader PBR / Auto-Rig)
# ---------------------------------------------------------------------------

_GEONODES_SYSTEM_PROMPT = (
    "You are a Blender 5.1 Geometry Nodes expert. "
    "Generate a complete Python script that creates a Geometry Nodes modifier "
    "and applies it to the target object. "
    "CRITICAL: Use ONLY ng.interface.new_socket(name=..., in_out='INPUT'|'OUTPUT', "
    "socket_type=...). NEVER use ng.inputs.new() or ng.outputs.new(). "
    "Use bpy.context.temp_override() for context overrides. "
    "All bpy operations must run at the top level of the script - do NOT wrap "
    "the main logic in a function or an `if __name__ == '__main__':` guard. "
    "Do NOT use viewport/UI operators. Only use data-API operations. "
    "Do NOT delete existing objects. "
    "Return ONLY the Python code, no explanations."
)

_SHADER_PBR_SYSTEM_PROMPT = (
    "You are a Blender 5.1 Shader Nodes expert. "
    "Generate a complete Python script that creates a procedural PBR shader "
    "(a node tree with a Principled BSDF and any needed texture nodes) and "
    "assigns it as a new material to the target object. "
    "Use ng.interface.new_socket() for the shader node tree, never ng.inputs.new(). "
    "Use bpy.context.temp_override() for context overrides. "
    "All bpy operations must run at the top level of the script. "
    "Do NOT use viewport/UI operators. Only use data-API operations. "
    "Do NOT delete existing materials. "
    "Return ONLY the Python code, no explanations."
)

_AUTORIG_SYSTEM_PROMPT = (
    "You are a Blender 5.1 rigging expert. "
    "Generate a complete Python script that creates an armature with bones and "
    "skins the target mesh object to it (vertex groups + an Armature modifier). "
    "Use the data-API: bpy.data.armatures.new(), edit_bones.new(), "
    "obj.vertex_groups.new(), and an ARMATURE modifier. "
    "Use bpy.context.temp_override() for context overrides. "
    "All bpy operations must run at the top level of the script. "
    "Do NOT use viewport/UI operators. Only use data-API operations. "
    "Do NOT delete existing objects. "
    "Return ONLY the Python code, no explanations."
)


def _llm_builder_async_run(node, system_prompt, prompt, context_data, target):
    """Generator: yields an ``AsyncLLMTask`` for a specialized builder node.

    Stores the generated code in the shared ``Qwen4 LLM Code Transfer``
    datablock (via ``store_code_for_transfer``) so downstream nodes receive
    it without the 1023-char socket truncation. All bpy work runs on the
    main thread; only the HTTP request is deferred to the background thread.
    """
    node.last_error = ""
    user_content = f"Create: {prompt}" if prompt else "Create a default result."
    if context_data:
        user_content += f"\n\nScene Context:\n{context_data}"
    if target is not None:
        user_content += f"\n\nTarget Object: {target.name}"

    # Snapshot bpy-derived values into plain locals so the background thread
    # never touches bpy (the bpy API is not thread-safe).
    api_url = node.api_url
    model_name = node.model_name

    task = AsyncLLMTask(
        lambda: generate_code(system_prompt, user_content, api_url, model_name)
    )
    completed = yield task

    if completed.error is not None:
        err = completed.error
        if isinstance(err, urllib.error.URLError):
            node.last_error = f"Connection error: {err.reason}"
            code = f"# ERROR: Cannot connect to LLM: {err.reason}\n"
        else:
            node.last_error = str(err)
            code = f"# ERROR: {err}\n"
    else:
        code = completed.code or ""

    _set_output(node, "Code", store_code_for_transfer(code))


# ---------------------------------------------------------------------------
# Select Object node
# ---------------------------------------------------------------------------

class Qwen4NodeSelectObject(bpy.types.Node):
    """Pick any scene object via eyedropper."""
    bl_idname = "Qwen4NodeSelectObject"
    bl_label = "Select Object"
    bl_width_default = 260
    bl_icon = 'OBJECT_DATA'

    target_object: bpy.props.PointerProperty(
        name="Target",
        description="Select object from scene",
        type=bpy.types.Object,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.outputs.new(SOCKET_TYPES["object"], "Object")

    def draw_buttons(self, context, layout):
        layout.prop(self, "target_object", text="")

    def execute(self):
        if self.target_object:
            _set_output(self, "Object", self.target_object)
        else:
            _set_output(self, "Object", None)


# ---------------------------------------------------------------------------
# Prompt Combiner node
# ---------------------------------------------------------------------------

class Qwen4NodePromptCombiner(bpy.types.Node):
    """Combine multiple prompts into one unified request."""
    bl_idname = "Qwen4NodePromptCombiner"
    bl_label = "Prompt Combiner"
    bl_width_default = 280
    bl_icon = 'ADD'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Main Prompt")
        self.inputs.new(SOCKET_TYPES["string"], "Style / Rules")
        self.outputs.new(SOCKET_TYPES["string"], "Combined")

    def execute(self):
        main_prompt = _get_socket_value(self.inputs.get("Main Prompt")) or ""
        style_rules = _get_socket_value(self.inputs.get("Style / Rules")) or ""
        
        if main_prompt and style_rules:
            combined = f"{main_prompt}\n\nStyle & Rules:\n{style_rules}"
        elif main_prompt:
            combined = main_prompt
        elif style_rules:
            combined = style_rules
        else:
            combined = ""
        
        _set_output(self, "Combined", combined)


# ---------------------------------------------------------------------------
# Geometry Nodes Builder node
# ---------------------------------------------------------------------------

class Qwen4NodeGeoNodes(bpy.types.Node):
    """Generate Geometry Nodes modifier with specialized prompt."""
    bl_idname = "Qwen4NodeGeoNodes"
    bl_label = "Geometry Nodes Builder"
    bl_width_default = 300
    bl_icon = 'GEOMETRY_NODES'

    api_url: bpy.props.StringProperty(
        name="API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    model_name: bpy.props.StringProperty(
        name="Model",
        default="qwen4",
        subtype='NONE',
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.32, 0.2, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["string"], "Context")
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_buttons(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        context_data = _get_socket_value(self.inputs.get("Context")) or ""
        target = _get_socket_value(self.inputs.get("Target"))
        yield from _llm_builder_async_run(
            self, _GEONODES_SYSTEM_PROMPT, prompt, context_data, target)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Shader PBR Builder node
# ---------------------------------------------------------------------------

class Qwen4NodeShaderPBR(bpy.types.Node):
    """Generate procedural PBR shader."""
    bl_idname = "Qwen4NodeShaderPBR"
    bl_label = "Shader PBR Builder"
    bl_width_default = 300
    bl_icon = 'NODE_MATERIAL'

    api_url: bpy.props.StringProperty(
        name="API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    model_name: bpy.props.StringProperty(
        name="Model",
        default="qwen4",
        subtype='NONE',
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.32, 0.2, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_buttons(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        target = _get_socket_value(self.inputs.get("Target"))
        yield from _llm_builder_async_run(
            self, _SHADER_PBR_SYSTEM_PROMPT, prompt, "", target)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Auto-Rig & Skin node
# ---------------------------------------------------------------------------

class Qwen4NodeAutoRig(bpy.types.Node):
    """Automatic rigging and skinning."""
    bl_idname = "Qwen4NodeAutoRig"
    bl_label = "Auto-Rig & Skin"
    bl_width_default = 300
    bl_icon = 'ARMATURE_DATA'

    api_url: bpy.props.StringProperty(
        name="API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    model_name: bpy.props.StringProperty(
        name="Model",
        default="qwen4",
        subtype='NONE',
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.32, 0.2, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_buttons(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        target = _get_socket_value(self.inputs.get("Target"))
        yield from _llm_builder_async_run(
            self, _AUTORIG_SYSTEM_PROMPT, prompt, "", target)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Visual Critic node
# ---------------------------------------------------------------------------

class Qwen4NodeVisionCritic(bpy.types.Node):
    """Visual feedback loop with vision model."""
    bl_idname = "Qwen4NodeVisionCritic"
    bl_label = "Visual Critic (Vision)"
    bl_width_default = 300
    bl_icon = 'HIDE_OFF'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.32, 0.2, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["code"], "Code")
        self.inputs.new(SOCKET_TYPES["image"], "Image")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def execute(self):
        code = _get_socket_value(self.inputs.get("Code")) or ""

        # Prompt and Image inputs are reserved for the vision-model API call
        # (wired in a future revision); for now pass the Code input through.
        _set_output(self, "Code", code)


# ---------------------------------------------------------------------------
# Mesh Polish & Pivot node
# ---------------------------------------------------------------------------

class Qwen4NodeMeshPolish(bpy.types.Node):
    """Mesh cleanup and pivot adjustment."""
    bl_idname = "Qwen4NodeMeshPolish"
    bl_label = "Mesh Polish & Pivot"
    bl_width_default = 300
    bl_icon = 'MOD_BEVEL'

    add_bevel: bpy.props.BoolProperty(
        name="Add Bevel",
        description="Add bevel modifier",
        default=True,
    )
    weighted_normals: bpy.props.BoolProperty(
        name="Weighted Normals",
        description="Add weighted normal modifier",
        default=True,
    )
    pivot_to_bottom: bpy.props.BoolProperty(
        name="Pivot to Bottom",
        description="Move origin to center of min Z",
        default=False,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_buttons(self, context, layout):
        layout.prop(self, "add_bevel", text="Bevel")
        layout.prop(self, "weighted_normals", text="Weighted Normals")
        layout.prop(self, "pivot_to_bottom", text="Pivot to Bottom")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        
        try:
            # Add bevel modifier
            if self.add_bevel and "Bevel" not in target.modifiers:
                mod = target.modifiers.new(name="Bevel", type='BEVEL')
                mod.width = 0.02
                mod.segments = 2

            # Add weighted normal modifier
            if self.weighted_normals and "WeightedNormal" not in target.modifiers:
                mod = target.modifiers.new(name="WeightedNormal", type='WEIGHTED_NORMAL')
                mod.keep_sharp = True

            # Move pivot to bottom
            if self.pivot_to_bottom:
                # Calculate min Z
                min_z = min(v.co.z for v in target.data.vertices)
                # Move origin to center of min Z
                target.location.z += min_z
                # Reset mesh data
                for v in target.data.vertices:
                    v.co.z -= min_z

            _set_output(self, "Target", target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] MeshPolish error: {e}")
            _set_output(self, "Target", target)


# ---------------------------------------------------------------------------
# Batch Export node
# ---------------------------------------------------------------------------

class Qwen4NodeBatchExport(bpy.types.Node):
    """Batch export to FBX/GLB."""
    bl_idname = "Qwen4NodeBatchExport"
    bl_label = "Batch Export (FBX/GLB)"
    bl_width_default = 300
    bl_icon = 'EXPORT'

    export_dir: bpy.props.StringProperty(
        name="Export Directory",
        description="Directory to export files",
        default="//exports",
        subtype='DIR_PATH',
    )
    export_format: bpy.props.EnumProperty(
        name="Format",
        description="Export format",
        items=[
            ('FBX', "FBX", "Export as FBX"),
            ('GLB', "GLB", "Export as GLB"),
        ],
        default='FBX',
    )
    reset_location: bpy.props.BoolProperty(
        name="Reset Location",
        description="Reset object location before export",
        default=False,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")

    def draw_buttons(self, context, layout):
        layout.prop(self, "export_dir", text="")
        layout.prop(self, "export_format", text="")
        layout.prop(self, "reset_location", text="Reset Location")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        
        if target is None:
            return
        
        try:
            # Resolve export directory
            export_path = bpy.path.abspath(self.export_dir)
            os.makedirs(export_path, exist_ok=True)
            
            # Reset location if needed
            if self.reset_location:
                target.location = (0, 0, 0)
            
            # Export object
            if self.export_format == 'FBX':
                filepath = os.path.join(export_path, f"{target.name}.fbx")
                bpy.ops.export_scene.fbx(filepath=filepath, use_selection=True)
            else:  # GLB
                filepath = os.path.join(export_path, f"{target.name}.glb")
                bpy.ops.export_scene.gltf(filepath=filepath, use_selection=True)
            
            print(f"[Qwen4] Exported {target.name} to {filepath}")
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] BatchExport error: {e}")


# ---------------------------------------------------------------------------
# Auto-LOD & Retopo node
# ---------------------------------------------------------------------------

class Qwen4NodeAutoLOD(bpy.types.Node):
    """Retopo (tris → quads) and automatic LOD generation.

    Optionally merges triangles into quads on the target mesh, then creates
    lightweight ``<Name>_LOD1`` / ``<Name>_LOD2`` copies carrying a Decimate
    modifier (UVs preserved through the duplicated mesh data) in the same
    collection as the target.
    """
    bl_idname = "Qwen4NodeAutoLOD"
    bl_label = "Auto-LOD & Retopo"
    bl_width_default = 300
    bl_icon = 'MOD_DECIM'

    quadrangulate: bpy.props.BoolProperty(
        name="Tris to Quads",
        description="Merge triangles into quads (retopo cleanup)",
        default=True,
    )
    generate_lods: bpy.props.BoolProperty(
        name="Создать LOD1 / LOD2",
        description="Create decimated LOD copies",
        default=False,
    )
    lod1_ratio: bpy.props.FloatProperty(
        name="LOD1 Ratio",
        description="Decimate ratio for LOD1",
        default=0.5,
        min=0.0,
        max=1.0,
    )
    lod2_ratio: bpy.props.FloatProperty(
        name="LOD2 Ratio",
        description="Decimate ratio for LOD2",
        default=0.25,
        min=0.0,
        max=1.0,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_buttons(self, context, layout):
        layout.prop(self, "quadrangulate", text="Tris to Quads")
        layout.prop(self, "generate_lods", text="Создать LOD1 / LOD2")
        if self.generate_lods:
            layout.prop(self, "lod1_ratio", text="LOD1")
            layout.prop(self, "lod2_ratio", text="LOD2")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return

        try:
            if self.quadrangulate:
                self._quadrangulate(target)
            if self.generate_lods:
                self._create_lods(target)
            _set_output(self, "Target", target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] AutoLOD error: {e}")
            _set_output(self, "Target", target)

    def _quadrangulate(self, obj):
        """Merge triangles into quads on *obj* using bmesh (data-API)."""
        mesh = obj.data
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            tri_faces = [f for f in bm.faces if len(f.verts) == 3]
            if tri_faces:
                bmesh.ops.join_triangles(
                    bm,
                    faces=tri_faces,
                    angle_face_threshold=0.523599,
                    angle_shape_threshold=0.523599,
                )
            bm.to_mesh(mesh)
            mesh.update()
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] AutoLOD: quadrangulate failed: {e}")
        finally:
            bm.free()

    def _create_lods(self, target):
        """Create ``<Name>_LOD1`` / ``<Name>_LOD2`` decimated copies."""
        for suffix, ratio in (("_LOD1", self.lod1_ratio),
                              ("_LOD2", self.lod2_ratio)):
            lod_name = f"{target.name}{suffix}"
            existing = bpy.data.objects.get(lod_name)
            if existing is not None:
                bpy.data.objects.remove(existing, do_unlink=True)

            lod_obj = target.copy()
            lod_obj.data = target.data.copy()
            lod_obj.name = lod_name
            lod_obj.data.name = lod_name

            mod = lod_obj.modifiers.new(name="Decimate", type='DECIMATE')
            mod.decimate_type = 'COLLAPSE'
            mod.ratio = ratio

            if target.users_collection:
                target.users_collection[0].objects.link(lod_obj)
            else:
                bpy.context.scene.collection.objects.link(lod_obj)
            print(f"[Qwen4] AutoLOD: created {lod_name} (ratio={ratio})")


# ---------------------------------------------------------------------------
# Cycles Texture Baker node
# ---------------------------------------------------------------------------

class Qwen4NodeTextureBaker(bpy.types.Node):
    """Bake Normal / AO maps for the target object with Cycles.

    Temporarily switches the render engine to Cycles (GPU, 32 samples),
    bakes the enabled maps into PNG files under *bake_dir*, then restores
    the original render settings. Baking is a main-thread bpy operation, so
    it runs synchronously inside the GraphRunner timer tick.
    """
    bl_idname = "Qwen4NodeTextureBaker"
    bl_label = "Cycles Texture Baker"
    bl_width_default = 300
    bl_icon = 'IMAGE'

    bake_dir: bpy.props.StringProperty(
        name="Bake Directory",
        description="Directory for the baked PNG files",
        default="//textures",
        subtype='DIR_PATH',
    )
    resolution: bpy.props.EnumProperty(
        name="Resolution",
        description="Bake texture resolution",
        items=[
            ('1024', "1024", "1024 x 1024"),
            ('2048', "2048", "2048 x 2048"),
            ('4096', "4096", "4096 x 4096"),
        ],
        default='2048',
    )
    bake_normal: bpy.props.BoolProperty(
        name="Bake Normal",
        description="Bake a normal map",
        default=True,
    )
    bake_ao: bpy.props.BoolProperty(
        name="Bake AO",
        description="Bake an ambient occlusion map",
        default=True,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_buttons(self, context, layout):
        layout.prop(self, "bake_dir", text="")
        layout.prop(self, "resolution", text="")
        layout.prop(self, "bake_normal", text="Normal")
        layout.prop(self, "bake_ao", text="AO")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return

        if not self.bake_normal and not self.bake_ao:
            print("[Qwen4] TextureBaker: no maps selected, skipping")
            _set_output(self, "Target", target)
            return

        try:
            self._bake_maps(target)
            _set_output(self, "Target", target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] TextureBaker error: {e}")
            _set_output(self, "Target", target)

    # -- baking helpers -----------------------------------------------------

    def _bake_maps(self, obj):
        """Switch to Cycles GPU, bake the enabled maps, restore settings."""
        scene = bpy.context.scene
        res = int(self.resolution)

        old_engine = scene.render.engine
        old_device = getattr(scene.cycles, 'device', 'CPU')
        old_samples = getattr(scene.cycles, 'samples', 128)

        try:
            scene.render.engine = 'CYCLES'
            scene.cycles.samples = 32
            self._enable_gpu(scene)

            bake_path = bpy.path.abspath(self.bake_dir)
            os.makedirs(bake_path, exist_ok=True)

            maps = []
            if self.bake_normal:
                maps.append(('NORMAL', 'normal'))
            if self.bake_ao:
                maps.append(('AO', 'ao'))

            for bake_type, map_name in maps:
                self._bake_single_map(obj, bake_type, map_name, res, bake_path)
        finally:
            scene.render.engine = old_engine
            scene.cycles.device = old_device
            scene.cycles.samples = old_samples

    def _enable_gpu(self, scene):
        """Try to enable a GPU compute device for Cycles; fall back to CPU."""
        try:
            prefs = bpy.context.preferences.addons.get('cycles')
            if prefs is None:
                return False
            cprefs = prefs.preferences
            for device_type in ('OPTIX', 'CUDA', 'HIP', 'METAL', 'ONEAPI'):
                try:
                    cprefs.compute_device_type = device_type
                except TypeError:
                    continue
                cprefs.get_devices()
                if any(d.type != 'CPU' for d in cprefs.devices):
                    for dev in cprefs.devices:
                        dev.use = True
                    scene.cycles.device = 'GPU'
                    print(f"[Qwen4] TextureBaker: using GPU ({device_type})")
                    return True
            print("[Qwen4] TextureBaker: no GPU found, using CPU")
            return False
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] TextureBaker: GPU setup failed: {e}")
            return False

    def _bake_single_map(self, obj, bake_type, map_name, res, bake_path):
        """Bake one map into a PNG file."""
        image = bpy.data.images.new(
            name=f"{obj.name}_{map_name}",
            width=res,
            height=res,
            alpha=False,
        )
        self._setup_bake_target(obj, image)

        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

        with bpy.context.temp_override(
            object=obj, active_object=obj,
            selected_objects=[obj], selected_editable_objects=[obj],
        ):
            bpy.ops.object.bake(type=bake_type)

        filepath = os.path.join(bake_path, f"{obj.name}_{map_name}.png")
        image.filepath_raw = filepath
        image.file_format = 'PNG'
        image.save()
        print(f"[Qwen4] TextureBaker: baked {map_name} -> {filepath}")

    def _setup_bake_target(self, obj, image):
        """Ensure *obj* has a material whose active image node is *image*."""
        if not obj.data.materials:
            mat = bpy.data.materials.new(name=f"{obj.name}_BakeMat")
            mat.use_nodes = True
            obj.data.materials.append(mat)
        else:
            mat = obj.data.materials[0]
            if not mat.use_nodes:
                mat.use_nodes = True

        nt = mat.node_tree
        img_node = None
        for node in nt.nodes:
            if node.type == 'TEX_IMAGE':
                img_node = node
                break
        if img_node is None:
            img_node = nt.nodes.new(type='ShaderNodeTexImage')
        img_node.image = image
        nt.nodes.active = img_node
        img_node.select = True


# ---------------------------------------------------------------------------
# Batch Variants (Loop) node
# ---------------------------------------------------------------------------

_VARIANT_SYSTEM_PROMPT = (
    "You are a Blender 5.1 Python scripting expert. "
    "Generate a complete Python script that creates a new mesh object. "
    "The script must use bpy.data.meshes.new(), bpy.data.objects.new(), "
    "and link the object to the scene collection. "
    "Use bpy.context.temp_override() for context overrides. "
    "All bpy operations must run at the top level of the script. "
    "Do NOT use viewport/UI operators. Only use data-API operations. "
    "Do NOT delete existing objects. "
    "Return ONLY the Python code, no explanations."
)


class Qwen4NodeVariantLoop(bpy.types.Node):
    """Generate multiple unique object variants in a loop.

    Iterates ``variant_count`` times, each time requesting a unique variation
    from the LLM (with an offset along X and a unique name suffix), executing
    the generated code immediately, and tracking the last created object.
    """
    bl_idname = "Qwen4NodeVariantLoop"
    bl_label = "Batch Variants (Loop)"
    bl_width_default = 300
    bl_icon = 'MOD_ARRAY'

    variant_count: bpy.props.IntProperty(
        name="Variants",
        description="Number of variants to generate",
        default=3,
        min=2,
        max=6,
    )
    spacing_x: bpy.props.FloatProperty(
        name="Spacing X",
        description="X-axis offset between variants",
        default=2.5,
    )
    api_url: bpy.props.StringProperty(
        name="API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    model_name: bpy.props.StringProperty(
        name="Model",
        default="qwen4",
        subtype='NONE',
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.32, 0.20, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["context"], "Context")
        self.outputs.new(SOCKET_TYPES["object"], "LastObject")

    def draw_buttons(self, context, layout):
        layout.prop(self, "variant_count", text="Variants")
        layout.prop(self, "spacing_x", text="Spacing X")
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields AsyncLLMTask for each variant in the loop."""
        self.last_error = ""
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        context_data = _get_socket_value(self.inputs.get("Context")) or ""

        api_url = self.api_url
        model_name = self.model_name
        last_obj = None

        for i in range(self.variant_count):
            var_name = f"_Var{i + 1:02d}"
            offset_x = i * self.spacing_x

            # Build per-variant prompt
            variant_prompt = (
                f"{prompt}\n\n"
                f"IMPORTANT: Name the new object '{var_name}' and offset it "
                f"along the X axis by {offset_x:.2f} units "
                f"(set obj.location.x = {offset_x:.2f}). "
                f"This is variant {i + 1} of {self.variant_count}."
            )
            user_content = variant_prompt
            if context_data:
                user_content += f"\n\nScene Context:\n{context_data}"

            print(f"[Qwen4 VariantLoop] Generating variant {i + 1}/{self.variant_count}")

            task = AsyncLLMTask(
                lambda _uc=user_content: generate_code(
                    _VARIANT_SYSTEM_PROMPT, _uc, api_url, model_name,
                )
            )
            completed = yield task

            if completed.error is not None:
                err = completed.error
                if isinstance(err, urllib.error.URLError):
                    self.last_error = f"Connection error: {err.reason}"
                    print(f"[Qwen4 VariantLoop] Connection error: {err.reason}")
                else:
                    self.last_error = str(err)
                    print(f"[Qwen4 VariantLoop] Error: {err}")
                continue

            code = completed.code or ""
            if not code:
                self.last_error = "Empty response from LLM"
                continue

            # Execute the generated code immediately
            try:
                exec(code, {"bpy": bpy})  # noqa: S102
                # Find the newly created object
                new_obj = bpy.data.objects.get(var_name)
                if new_obj is None:
                    # Fallback: find the most recently added object
                    new_obj = bpy.context.view_layer.objects.active
                if new_obj is not None:
                    last_obj = new_obj
                    print(f"[Qwen4 VariantLoop] Created: {new_obj.name}")
                else:
                    print(f"[Qwen4 VariantLoop] Variant {i + 1}: no object found")
            except Exception as e:  # noqa: BLE001
                self.last_error = f"Exec error (variant {i + 1}): {e}"
                print(f"[Qwen4 VariantLoop] Exec error: {e}")

        _set_output(self, "LastObject", last_obj)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# AI Animation & Keyframes node
# ---------------------------------------------------------------------------

_ANIMATION_SYSTEM_PROMPT = (
    "You are a Blender 5.1 animation expert. "
    "Generate a complete Python script that creates keyframe animations. "
    "For armatures: use pose.bones['BoneName'].keyframe_insert(data_path='rotation_euler', frame=N) "
    "or data_path='location'. "
    "For mesh/empty objects: use obj.keyframe_insert(data_path='location', frame=N) or "
    "data_path='rotation_euler'. "
    "To loop an animation, after inserting keyframes add a CYCLES F-Curve modifier: "
    "for fc in obj.animation_data.action.fcurves: fc.modifiers.new(type='CYCLES'). "
    "Use bpy.context.temp_override() for context overrides. "
    "All bpy operations must run at the top level of the script. "
    "Do NOT use viewport/UI operators. Only use data-API operations. "
    "Do NOT delete existing objects. "
    "Return ONLY the Python code, no explanations."
)


class Qwen4NodeAnimator(bpy.types.Node):
    """Generate animation keyframes via LLM.

    Sends a specialized animation prompt to the LLM, receives a Python script
    that inserts keyframes (``keyframe_insert``) on the target object or its
    armature bones, and optionally adds a ``CYCLES`` F-Curve modifier for
    looping.
    """
    bl_idname = "Qwen4NodeAnimator"
    bl_label = "AI Animation & Keyframes"
    bl_width_default = 300
    bl_icon = 'ANIM'

    frame_start: bpy.props.IntProperty(
        name="Frame Start",
        description="Start frame for the animation",
        default=1,
    )
    frame_end: bpy.props.IntProperty(
        name="Frame End",
        description="End frame for the animation",
        default=120,
    )
    loop_anim: bpy.props.BoolProperty(
        name="Зациклить (Cycles)",
        description="Add CYCLES F-Curve modifier for looping",
        default=True,
    )
    api_url: bpy.props.StringProperty(
        name="API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    model_name: bpy.props.StringProperty(
        name="Model",
        default="qwen4",
        subtype='NONE',
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.32, 0.20, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_buttons(self, context, layout):
        layout.prop(self, "frame_start", text="Start")
        layout.prop(self, "frame_end", text="End")
        layout.prop(self, "loop_anim", text="Loop (Cycles)")
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an AsyncLLMTask for the animation code."""
        self.last_error = ""
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        target = _get_socket_value(self.inputs.get("Target"))

        api_url = self.api_url
        model_name = self.model_name

        # Build animation-specific user content
        user_content = f"Create animation: {prompt}" if prompt else "Create a default animation."
        user_content += (
            f"\n\nAnimation range: frames {self.frame_start} to {self.frame_end}."
        )
        if target is not None:
            user_content += f"\nTarget Object: {target.name} (type: {target.type})"
            if target.type == 'ARMATURE':
                user_content += (
                    "\nThis is an ARMATURE. Use pose.bones for keyframing. "
                    "Example: pose.bones['BoneName'].keyframe_insert("
                    "data_path='rotation_euler', frame=N)"
                )
        if self.loop_anim:
            user_content += (
                "\nIMPORTANT: After inserting all keyframes, add a CYCLES "
                "F-Curve modifier to every fcurve for looping: "
                "for fc in obj.animation_data.action.fcurves: "
                "fc.modifiers.new(type='CYCLES')"
            )

        print(f"[Qwen4 Animator] Prompt: {prompt[:80] if prompt else 'None'}...")
        print(f"[Qwen4 Animator] Frames: {self.frame_start}-{self.frame_end}, "
              f"Loop: {self.loop_anim}")

        task = AsyncLLMTask(
            lambda: generate_code(
                _ANIMATION_SYSTEM_PROMPT, user_content, api_url, model_name,
            )
        )
        completed = yield task

        if completed.error is not None:
            err = completed.error
            if isinstance(err, urllib.error.URLError):
                self.last_error = f"Connection error: {err.reason}"
                code = f"# ERROR: Cannot connect to LLM: {err.reason}\n"
            else:
                self.last_error = str(err)
                code = f"# ERROR: {err}\n"
        else:
            code = completed.code or ""

        _set_output(self, "Code", store_code_for_transfer(code))

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Iterative 360° Refiner node
# ---------------------------------------------------------------------------

_REFINER_SYSTEM_PROMPT = (
    "You are a Blender 5.1 geometry QA expert. You are shown a 2x2 collage of "
    "the SAME object rendered from four angles: top-left = Front, top-right = "
    "Back, bottom-left = Left, bottom-right = Iso 3/4. "
    "Compare the object against the user's original prompt and look for "
    "geometry or proportion defects: broken topology, non-manifold edges, "
    "inverted or flipped normals, asymmetric or wrong proportions, stray or "
    "intersecting geometry, missing faces, bad silhouette. "
    "If the object fully matches the prompt and has NO defects, reply with the "
    "single word PASS and nothing else. "
    "Otherwise reply with a short list of the concrete defects, then a fenced "
    "```python block containing a complete Blender 5.1 bpy script that fixes "
    "the Target object in place. "
    "CRITICAL: the script must reference the existing object via "
    "obj = bpy.data.objects['<TargetName>'] and MODIFY it (edit its mesh, "
    "modifiers, or transforms). Do NOT create a new object and do NOT delete "
    "the target. Use ONLY Blender 5.1 API: never mesh.use_auto_smooth or "
    "mesh.calc_normals_split(); use ng.interface.new_socket() for Geometry "
    "Nodes. All bpy operations must run at the top level of the script. "
    "Return ONLY the PASS word or the defects list plus the code block."
)


class Qwen4NodeIterativeRefiner(bpy.types.Node):
    """Iterative 360° refinement: capture 4 views, ask Vision to find defects,
    and apply generated fix code until the model reports PASS (or max iters)."""
    bl_idname = "Qwen4NodeIterativeRefiner"
    bl_label = "Iterative 360° Refiner"
    bl_width_default = 320
    bl_icon = 'MOD_SCREW'

    iterations: bpy.props.IntProperty(
        name="Iterations",
        description="Maximum refinement passes (stops early on PASS)",
        default=2,
        min=1,
        max=4,
    )
    api_url: bpy.props.StringProperty(
        name="API URL",
        description="OpenAI-compatible chat completions endpoint",
        default="http://127.0.0.1:8080/v1/chat/completions",
        subtype='NONE',
    )
    model_name: bpy.props.StringProperty(
        name="Model",
        default="qwen4",
        subtype='NONE',
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 320
        self.use_custom_color = True
        self.color = (0.32, 0.20, 0.42)
        self.inputs.new(SOCKET_TYPES["string"], "Prompt")
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_buttons(self, context, layout):
        layout.prop(self, "iterations", text="Iterations")
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def _resolve_target(self):
        """Target object from the socket, falling back to the active object."""
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object
        return target

    def _analyze(self, image_b64, prompt, target_name):
        """Ask Vision to inspect the collage. Returns (passed, code, raw)."""
        user_content = [
            {"type": "text", "text": (
                f"Original prompt: {prompt or '(none)'}\n"
                f"Target object name: {target_name}\n"
                "Inspect the 4-view collage for geometry/proportion defects."
            )},
            {"type": "image_url",
             "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
        ]
        raw, _finish = request_llm(
            [{"role": "system", "content": _REFINER_SYSTEM_PROMPT},
             {"role": "user", "content": user_content}],
            self.api_url, self.model_name,
        )
        if raw.strip().upper().startswith("PASS"):
            return True, "", raw
        return False, extract_code_block(raw), raw

    def _apply_fix(self, code, target_name):
        """Exec the fix code on the main thread. Returns (ok, error_msg)."""
        cleaned = extract_code_block(code)
        if not cleaned:
            return False, "Empty fix code after cleaning"
        try:
            ast.parse(cleaned)
        except SyntaxError as exc:
            return False, f"Syntax error in fix code: {exc}"

        namespace = {"bpy": bpy, "bmesh": bmesh, "__name__": "__main__"}
        try:
            exec(cleaned, namespace)  # noqa: S102
        except Exception:  # noqa: BLE001
            return False, traceback.format_exc()

        if target_name not in bpy.data.objects:
            return False, f"Target '{target_name}' missing after fix"
        return True, ""

    def async_run(self):
        """Generator: capture → analyze → fix, repeating until PASS or max."""
        self.last_error = ""
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        target = self._resolve_target()

        if target is None:
            self.last_error = "No target object"
            print("[Qwen4 Refiner] No target object")
            _set_output(self, "Target", None)
            return

        target_name = target.name
        max_iters = self.iterations

        print(f"[Qwen4 Refiner] Target: {target_name}, "
              f"Prompt: {prompt[:80] if prompt else 'None'}..., "
              f"Max iterations: {max_iters}")

        for it in range(1, max_iters + 1):
            print(f"[Qwen4 Refiner] Iteration {it}/{max_iters}: capturing...")
            image_b64 = capture_multiview_grid(target)
            if not image_b64:
                self.last_error = "Multi-view capture failed"
                print("[Qwen4 Refiner] Capture failed — stopping")
                break

            # Network call runs off the main thread; bpy work stays on main.
            task = AsyncLLMTask(
                lambda img=image_b64, p=prompt, name=target_name:
                    self._analyze(img, p, name)
            )
            completed = yield task

            if completed.error is not None:
                err = completed.error
                if isinstance(err, urllib.error.URLError):
                    self.last_error = f"Connection error: {err.reason}"
                else:
                    self.last_error = str(err)
                print(f"[Qwen4 Refiner] Vision error: {self.last_error}")
                break

            passed, fix_code, _raw = completed.code
            if passed:
                print(f"[Qwen4 Refiner] PASS at iteration {it} — done")
                break

            print(f"[Qwen4 Refiner] Iteration {it}: defects found, applying fix...")
            ok, err_msg = self._apply_fix(fix_code, target_name)
            if not ok:
                write_error_log(err_msg)
                self.last_error = last_error_line(err_msg)
                print(f"[Qwen4 Refiner] Fix failed: {self.last_error}")
                break

            # Re-read the (possibly modified) target for the next capture.
            target = bpy.data.objects.get(target_name)
            if target is None:
                self.last_error = f"Target '{target_name}' lost after fix"
                break

        _set_output(self, "Target", target)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeSelectObject,
    Qwen4NodePromptCombiner,
    Qwen4NodeGeoNodes,
    Qwen4NodeShaderPBR,
    Qwen4NodeAutoRig,
    Qwen4NodeVisionCritic,
    Qwen4NodeMeshPolish,
    Qwen4NodeBatchExport,
    Qwen4NodeAutoLOD,
    Qwen4NodeTextureBaker,
    Qwen4NodeVariantLoop,
    Qwen4NodeAnimator,
    Qwen4NodeIterativeRefiner,
)
