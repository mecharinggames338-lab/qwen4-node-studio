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
  Qwen4NodeStudioLightCam  — AI studio lighting rig + target camera
  Qwen4NodePhysicsSim      — cloth / rigid-body / collision simulation
  Qwen4NodeRenderOutput    — Cycles render with glare/bloom post-FX
  Qwen4NodeVFXParticles    — particle / VFX emitter (sparks, steam, snow)
  Qwen4NodeSurfaceScatter  — Geometry Nodes surface scattering
  Qwen4NodeVideoRender     — animation MP4 render + frame preview
  Qwen4NodeBatchQueue     — batch prompt queue from a Text datablock (v5.0)
  Qwen4NodeAssetMarker   — mark object/materials as Blender assets (v5.0)
"""

import ast
import base64
import os
import tempfile
import traceback
import urllib.error

import bmesh
import bpy
from mathutils import Vector

from .llm_client import (
    AsyncLLMTask,
    extract_code_block,
    generate_code,
    last_error_line,
    request_llm,
    resolve_llm_endpoint,
    run_async_generator_sync,
    store_code_for_transfer,
    write_error_log,
)
from .node_base import Qwen4Node
from .node_status import capture_output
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
        from_socket = socket.links[0].from_socket
        # Virtual / data sockets lack default_value; guard against AttributeError.
        if hasattr(from_socket, "default_value"):
            return from_socket.default_value
        return None
    if hasattr(socket, "default_value"):
        return socket.default_value
    return None


def _set_output(node, name, value):
    """Write a value into an output socket."""
    sock = node.outputs.get(name)
    # Guard: virtual / data sockets lack default_value; never crash on them.
    if sock is not None and hasattr(sock, "default_value"):
        sock.default_value = value
    # Mirror the value into the per-node live preview (text / image thumbnail).
    capture_output(node, name, value)


def _encode_image_preview(filepath, max_dim=1024):
    """Downscale *filepath* to <=max_dim and return it as a Base64 PNG string.

    Shared by the render nodes (Cycles Render & Post-FX and Animation Video
    Render) so a rendered frame can feed an Image Preview node.
    """
    if not filepath or not os.path.isfile(filepath):
        return ""
    img = None
    temp_path = None
    try:
        img = bpy.data.images.load(filepath, check_existing=False)
        w, h = img.size
        if max(w, h) > max_dim:
            scale = max_dim / max(w, h)
            img.scale(max(1, round(w * scale)), max(1, round(h * scale)))
        temp_path = os.path.join(tempfile.gettempdir(),
                                 "qwen4_render_preview.png")
        img.filepath_raw = temp_path
        img.file_format = 'PNG'
        img.save()
        with open(temp_path, 'rb') as f:
            return base64.b64encode(f.read()).decode('ascii')
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] preview encode failed: {e}")
        return ""
    finally:
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception:  # noqa: BLE001, S110
                pass
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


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
    # never touches bpy (the bpy API is not thread-safe). The endpoint is
    # resolved on the main thread: node override -> scene qwen4_props ->
    # module default (single global 127.0.0.1:8080 address).
    api_url, model_name = resolve_llm_endpoint(node)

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

class Qwen4NodeSelectObject(Qwen4Node):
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

    def draw_node_body(self, context, layout):
        layout.prop(self, "target_object", text="")

    def execute(self):
        if self.target_object:
            _set_output(self, "Object", self.target_object)
        else:
            _set_output(self, "Object", None)


# ---------------------------------------------------------------------------
# Prompt Combiner node
# ---------------------------------------------------------------------------

# Built-in style rule presets. Selecting a preset in the node fills the
# ``style_text`` field with the matching rules; CUSTOM resets it to empty so
# the user can write their own rules from a blank slate.
_STYLE_PRESETS = {
    'GAMEDEV': (
        "AAA game-ready rules: clean quad topology (avoid N-gons and stray "
        "tris), proper edge flow for deformation, UV-unwrapped with minimal "
        "overlap and consistent texel density, real-world scale, pivot at the "
        "base/center, no floating geometry, polycount optimized for the "
        "target platform."
    ),
    'STYLIZED': (
        "Stylized / Pixar rules: exaggerated proportions and appealing "
        "silhouettes, smooth clean surfaces with soft forms, bold simplified "
        "shapes, gradient-friendly topology, clean edge loops for expressive "
        "deformation, avoid photorealistic micro-detail."
    ),
    'GEONODES': (
        "Procedural GeoNodes 5.1 rules: build with a reusable Geometry Nodes "
        "modifier, expose parameters via ng.interface.new_socket, use "
        "instancing on points for density, keep the group non-destructive and "
        "reusable, drive distribution with named attributes and random seeds, "
        "Blender 5.1 API only."
    ),
    'HARDSURFACE': (
        "Hard-surface / ArchViz rules: crisp bevels and clean boolean "
        "intersections, support loops to hold edges under bevel, consistent "
        "panel gaps and greeble density, real-world dimensions, modular "
        "kitbash-friendly parts, N-gon-free surfaces for baking, snap-to-grid "
        "assembly."
    ),
}


def _update_style_preset(self, context):
    """Fill ``style_text`` with the rules of the selected style preset.

    CUSTOM resets the field to empty (blank slate for custom rules); every
    other preset overwrites it with its rule set.
    """
    self.style_text = _STYLE_PRESETS.get(self.style_preset, "")


class Qwen4NodePromptCombiner(Qwen4Node):
    """Combine multiple prompts into one unified request."""
    bl_idname = "Qwen4NodePromptCombiner"
    bl_label = "Prompt Combiner"
    bl_width_default = 280
    bl_icon = 'ADD'

    style_preset: bpy.props.EnumProperty(
        name="Style Preset",
        description="Built-in style rules; selecting one fills the Rules field",
        items=[
            ('CUSTOM', "Custom", "Write your own style rules"),
            ('GAMEDEV', "AAA GameDev (Quads + UV)",
             "Game-ready topology, UVs and polycount rules"),
            ('STYLIZED', "Stylized / Pixar",
             "Appealing silhouettes and simplified stylized forms"),
            ('GEONODES', "Procedural GeoNodes 5.1",
             "Reusable non-destructive Geometry Nodes rules"),
            ('HARDSURFACE', "Hard-Surface & ArchViz",
             "Crisp bevels, booleans and real-world dimensions"),
        ],
        default='CUSTOM',
        update=_update_style_preset,
    )
    style_text: bpy.props.StringProperty(
        name="Style Rules",
        description="Style rules appended to the main prompt "
                    "(auto-filled by the preset above)",
        default="",
        subtype='NONE',
    )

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

    def draw_node_body(self, context, layout):
        layout.prop(self, "style_preset", text="Preset")
        layout.prop(self, "style_text", text="Rules")

    def execute(self):
        main_prompt = _get_socket_value(self.inputs.get("Main Prompt")) or ""
        style_rules = _get_socket_value(self.inputs.get("Style / Rules")) or ""
        # Fall back to the built-in style_text property (filled by the preset).
        if not style_rules:
            style_rules = self.style_text or ""
        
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

class Qwen4NodeGeoNodes(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

class Qwen4NodeShaderPBR(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

class Qwen4NodeAutoRig(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

class Qwen4NodeVisionCritic(Qwen4Node):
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

class Qwen4NodeMeshPolish(Qwen4Node):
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

    def draw_node_body(self, context, layout):
        layout.prop(self, "add_bevel", text="Bevel")
        layout.prop(self, "weighted_normals", text="Weighted Normals")
        layout.prop(self, "pivot_to_bottom", text="Pivot to Bottom")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object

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

class Qwen4NodeBatchExport(Qwen4Node):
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

    def draw_node_body(self, context, layout):
        layout.prop(self, "export_dir", text="")
        layout.prop(self, "export_format", text="")
        layout.prop(self, "reset_location", text="Reset Location")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object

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

class Qwen4NodeAutoLOD(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

class Qwen4NodeTextureBaker(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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
            obj.data.materials.append(mat)
        else:
            mat = obj.data.materials[0]

        # Blender 5.1: materials expose a node tree by default, so the
        # deprecated ``use_nodes`` toggle is no longer read or set.
        nt = mat.node_tree
        if nt is None:
            return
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


class Qwen4NodeVariantLoop(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

        api_url, model_name = resolve_llm_endpoint(self)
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


class Qwen4NodeAnimator(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

        api_url, model_name = resolve_llm_endpoint(self)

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


class Qwen4NodeIterativeRefiner(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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

    def _analyze(self, image_b64, prompt, target_name, api_url, model_name):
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
            api_url, model_name,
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
        # Resolve the endpoint on the main thread (bpy access is not safe
        # inside the background AsyncLLMTask callable).
        api_url, model_name = resolve_llm_endpoint(self)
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
                lambda img=image_b64, p=prompt, name=target_name,
                       url=api_url, mdl=model_name:
                    self._analyze(img, p, name, url, mdl)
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
# AI Studio Light & Cam node
# ---------------------------------------------------------------------------

_LIGHTCAM_SYSTEM_PROMPT = (
    "You are a Blender 5.1 lighting and cinematography expert. "
    "Generate a complete Python script that sets up studio lighting and a "
    "camera for the target object. The script must: "
    "(1) build a 3-point lighting rig with Area lights - a Key light, a Fill "
    "light and a Rim/back light - each with a sensible colour temperature "
    "(expressed as an RGB colour) and power in watts, positioned around the "
    "target; "
    "(2) configure the World background (a soft gradient or solid colour) so "
    "the subject reads well; "
    "(3) create a camera named 'Qwen4_Camera' aimed precisely at the centre "
    "of the target object, with a suitable focal length (50-85mm) and Depth "
    "of Field enabled (use_dof=True, focus on the target, a moderate f-stop). "
    "CRITICAL: reference the existing target via "
    "obj = bpy.data.objects['<TargetName>'] and compute its bounding-box "
    "centre for aiming. Do NOT delete existing objects. Use ONLY Blender 5.1 "
    "API: bpy.data.lights.new(), bpy.data.objects.new(), bpy.data.cameras."
    "new(), scene.world, camera.data.dof. All bpy operations must run at the "
    "top level of the script. Do NOT use viewport/UI operators. "
    "Return ONLY the Python code, no explanations."
)


class Qwen4NodeStudioLightCam(Qwen4Node):
    """Generate a 3-point lighting rig, World background and a target camera.

    Sends the prompt to the local LLM with a lighting/cinematography system
    prompt and emits the generated bpy script on the ``Code`` output (stored
    via the shared code-transfer datablock). Only the HTTP request runs off
    the main thread; all bpy work stays on the main thread.
    """
    bl_idname = "Qwen4NodeStudioLightCam"
    bl_label = "AI Studio Light & Cam"
    bl_width_default = 300
    bl_icon = 'OUTLINER_DATA_LIGHT'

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

    def draw_node_body(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an ``AsyncLLMTask`` for the lighting/camera code."""
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        target = _get_socket_value(self.inputs.get("Target"))
        yield from _llm_builder_async_run(
            self, _LIGHTCAM_SYSTEM_PROMPT, prompt, "", target)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Physics & Cloth Sim node
# ---------------------------------------------------------------------------

class Qwen4NodePhysicsSim(Qwen4Node):
    """Apply a cloth / rigid-body / collision modifier and bake the result.

    Adds the selected physics modifier to the target, scrubs the timeline to
    *target_frame* (for cloth and active rigid body) and, when *apply_to_mesh*
    is set, freezes the simulated deformation into the mesh data. This is a
    pure bpy operation, so it runs synchronously inside the GraphRunner tick.
    """
    bl_idname = "Qwen4NodePhysicsSim"
    bl_label = "Physics & Cloth Sim"
    bl_width_default = 300
    bl_icon = 'MOD_CLOTH'

    sim_type: bpy.props.EnumProperty(
        name="Simulation",
        description="Physics simulation to apply to the target",
        items=[
            ('CLOTH', "Cloth Drape", "Simulate cloth draping over the target"),
            ('RIGID_ACTIVE', "Rigid Body Active",
             "Simulate active rigid-body dynamics (falls / collides)"),
            ('COLLISION', "Collision Collider",
             "Add a passive collision collider to the target"),
        ],
        default='CLOTH',
    )
    target_frame: bpy.props.IntProperty(
        name="Target Frame",
        description="Frame to simulate up to",
        default=40,
        min=1,
        max=250,
    )
    apply_to_mesh: bpy.props.BoolProperty(
        name="Запечь в меш",
        description="Bake the simulated deformation into the mesh data",
        default=True,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "sim_type", text="")
        layout.prop(self, "target_frame", text="Frame")
        layout.prop(self, "apply_to_mesh", text="")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        try:
            self._apply_physics(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] PhysicsSim error: {e}")
        _set_output(self, "Target", target)

    def _apply_physics(self, obj):
        """Add the modifier, simulate up to the target frame and bake."""
        scene = bpy.context.scene

        # Remove a previous Qwen4 physics modifier to avoid duplicates.
        for mod in list(obj.modifiers):
            if mod.name.startswith("Qwen4_"):
                obj.modifiers.remove(mod)

        if self.sim_type == 'CLOTH':
            obj.modifiers.new(name="Qwen4_Cloth", type='CLOTH')
            scene.frame_set(self.target_frame)
            if self.apply_to_mesh:
                self._bake_cloth(obj)
        elif self.sim_type == 'RIGID_ACTIVE':
            rb = obj.modifiers.new(name="Qwen4_RigidBody", type='RIGIDBODY')
            rb.body_type = 'ACTIVE'
            scene.frame_set(self.target_frame)
            if self.apply_to_mesh:
                self._freeze_transform(obj)
        elif self.sim_type == 'COLLISION':
            rb = obj.modifiers.new(name="Qwen4_Collision", type='RIGIDBODY')
            rb.body_type = 'PASSIVE'

    def _bake_cloth(self, obj):
        """Freeze the cloth deformation into obj.data and drop the modifier."""
        depsgraph = bpy.context.evaluated_depsgraph_get()
        eval_obj = obj.evaluated_get(depsgraph)
        new_mesh = bpy.data.meshes.new_from_object(eval_obj)
        old_mesh = obj.data
        obj.data = new_mesh
        for mod in list(obj.modifiers):
            if mod.type == 'CLOTH':
                obj.modifiers.remove(mod)
        if old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)

    def _freeze_transform(self, obj):
        """Keep a rigid body at its simulated transform after removing it."""
        matrix = obj.matrix_world.copy()
        for mod in list(obj.modifiers):
            if mod.type == 'RIGIDBODY':
                obj.modifiers.remove(mod)
        obj.matrix_world = matrix


# ---------------------------------------------------------------------------
# Cycles Render & Post-FX node
# ---------------------------------------------------------------------------

def _enable_cycles_gpu(scene):
    """Try to enable a GPU compute device for Cycles; fall back to CPU.

    Mirrors the GPU setup used by the Texture Baker. Returns True when a GPU
    device was enabled, False when Cycles should stay on CPU.
    """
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
                print(f"[Qwen4] RenderOutput: using GPU ({device_type})")
                return True
        print("[Qwen4] RenderOutput: no GPU found, using CPU")
        return False
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] RenderOutput: GPU setup failed: {e}")
        return False


class Qwen4NodeRenderOutput(Qwen4Node):
    """Render the scene with Cycles (GPU + denoise) and emit a Base64 preview.

    Configures Cycles with *samples* samples and OpenImageDenoise, optionally
    inserts a FOG_GLOW Glare node for bloom, renders the current frame to a
    PNG under *output_dir* and forwards the image as Base64 so it can feed an
    Image Preview node. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeRenderOutput"
    bl_label = "Cycles Render & Post-FX"
    bl_width_default = 300
    bl_icon = 'CAMERA_DATA'

    output_dir: bpy.props.StringProperty(
        name="Output Directory",
        description="Directory for the rendered PNG",
        default="//renders",
        subtype='DIR_PATH',
    )
    samples: bpy.props.IntProperty(
        name="Samples",
        description="Cycles render samples",
        default=64,
        min=8,
        max=512,
    )
    add_bloom: bpy.props.BoolProperty(
        name="Glare / Bloom",
        description="Add a FOG_GLOW glare node for bloom",
        default=True,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["image"], "Image")

    def draw_node_body(self, context, layout):
        layout.prop(self, "output_dir", text="")
        layout.prop(self, "samples", text="Samples")
        layout.prop(self, "add_bloom", text="")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object
        scene = bpy.context.scene
        try:
            image_b64 = self._render(scene, target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] RenderOutput error: {e}")
            image_b64 = ""
        _set_output(self, "Image", image_b64)

    def _render(self, scene, target):
        """Configure Cycles, render the frame and return a Base64 preview."""
        cam = scene.camera
        if cam is None:
            cam = self._ensure_camera(scene, target)
        if cam is not None and target is not None:
            self._aim_camera(cam, target)

        old_engine = scene.render.engine
        old_samples = getattr(scene.cycles, 'samples', 128)
        old_device = getattr(scene.cycles, 'device', 'CPU')
        old_filepath = scene.render.filepath
        old_format = scene.render.image_settings.file_format

        try:
            scene.render.engine = 'CYCLES'
            scene.cycles.samples = self.samples
            scene.cycles.use_denoising = True
            try:
                scene.cycles.denoiser = 'OPENIMAGEDENOISE'
            except (TypeError, AttributeError):
                pass
            _enable_cycles_gpu(scene)

            scene.render.image_settings.file_format = 'PNG'
            out_dir = bpy.path.abspath(self.output_dir)
            os.makedirs(out_dir, exist_ok=True)
            out_path = os.path.join(out_dir, "qwen4_render.png")
            scene.render.filepath = out_path

            if self.add_bloom:
                self._setup_glare(scene)

            with bpy.context.temp_override(scene=scene):
                bpy.ops.render.render(write_still=True)

            return _encode_image_preview(out_path)
        finally:
            scene.render.engine = old_engine
            scene.cycles.samples = old_samples
            scene.cycles.device = old_device
            scene.render.filepath = old_filepath
            scene.render.image_settings.file_format = old_format

    def _ensure_camera(self, scene, target):
        """Create a render camera framing *target* (or the origin) if none."""
        cam_data = bpy.data.cameras.new(name="Qwen4_RenderCam")
        cam_obj = bpy.data.objects.new(name="Qwen4_RenderCam",
                                       object_data=cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj
        if target is not None:
            bbox = [target.matrix_world @ Vector(c) for c in target.bound_box]
            center = sum(bbox, Vector()) / 8.0
            size = max((p - center).length for p in bbox) * 2.0
            if size < 0.01:
                size = 2.0
            cam_obj.location = center + Vector((0, -size * 2.0, size * 1.2))
        else:
            cam_obj.location = (7.0, -7.0, 5.0)
        return cam_obj

    def _aim_camera(self, cam, target):
        """Point *cam* at the centre of *target*'s bounding box."""
        try:
            bbox = [target.matrix_world @ Vector(c) for c in target.bound_box]
            center = sum(bbox, Vector()) / 8.0
            direction = center - cam.location
            if direction.length > 1e-6:
                rot = direction.to_track_quat('-Z', 'Y')
                cam.rotation_euler = rot.to_euler()
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] RenderOutput: camera aim failed: {e}")

    def _setup_glare(self, scene):
        """Insert a Fog Glow Glare node into the scene compositor.

        Blender 5.1 moved compositing from the legacy ``Scene.node_tree`` to
        ``Scene.compositing_node_group`` (a ``CompositorNodeTree`` node group),
        replaced ``CompositorNodeComposite`` with ``NodeGroupOutput`` and
        turned the Glare node's mode/quality properties into menu sockets
        (``Type`` accepts display names such as ``'Fog Glow'``).  When the
        compositor cannot be prepared we skip the glare gracefully instead of
        raising, so the render still completes without bloom.
        """
        tree = getattr(scene, "compositing_node_group", None)
        if tree is None:
            tree = bpy.data.node_groups.new(
                name="Qwen4_Compositor", type='CompositorNodeTree')
            scene.compositing_node_group = tree
        nodes = tree.nodes
        links = tree.links

        rlayers = next((n for n in nodes if n.type == 'R_LAYERS'), None)
        if rlayers is None:
            rlayers = nodes.new('CompositorNodeRLayers')
            rlayers.location = (-400, 0)
        group_out = next((n for n in nodes if n.type == 'GROUP_OUTPUT'), None)
        if group_out is None:
            group_out = nodes.new('NodeGroupOutput')
            group_out.location = (400, 0)
        for n in list(nodes):
            if n.name.startswith("Qwen4_Glare"):
                nodes.remove(n)

        glare = nodes.new('CompositorNodeGlare')
        glare.name = "Qwen4_Glare"
        glare.location = (0, 0)
        # Blender 5.1: glare mode is a menu socket with display-name values.
        try:
            glare.inputs['Type'].default_value = 'Fog Glow'
        except (TypeError, AttributeError, KeyError) as e:
            print(f"[Qwen4] RenderOutput: glare Type socket set failed: {e}")
        try:
            links.new(rlayers.outputs['Image'], glare.inputs['Image'])
            out_sock = group_out.inputs[0] if len(group_out.inputs) else None
            if out_sock is not None:
                links.new(glare.outputs['Image'], out_sock)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] RenderOutput: glare link failed: {e}")


# ---------------------------------------------------------------------------
# Particle & VFX Emitter node
# ---------------------------------------------------------------------------

_VFX_PRESETS = {
    'SPARKS': {'normal_factor': 5.0, 'gravity': 1.0, 'lifetime': 30,
               'size': 0.02, 'size_random': 0.6},
    'STEAM': {'normal_factor': 0.8, 'gravity': -0.4, 'lifetime': 90,
              'size': 0.18, 'size_random': 0.7},
    'FALLING': {'normal_factor': 0.4, 'gravity': 1.0, 'lifetime': 120,
                'size': 0.05, 'size_random': 0.4},
}


class Qwen4NodeVFXParticles(Qwen4Node):
    """Emit a stylised particle effect (sparks, steam or falling drops).

    Adds a particle system to the target, creates a small smooth-shaded
    icosphere as the render instance and configures NEWTON physics with a
    per-preset spread speed, gravity (negative for steam) and lifetime.
    Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeVFXParticles"
    bl_label = "Particle & VFX Emitter"
    bl_width_default = 300
    bl_icon = 'PHYSICS'

    vfx_type: bpy.props.EnumProperty(
        name="Effect",
        description="Particle effect preset",
        items=[
            ('SPARKS', "Sparks / Splash",
             "Fast outward sparks with positive gravity"),
            ('STEAM', "Cold Steam / Smoke",
             "Slow drifting steam with negative gravity"),
            ('FALLING', "Falling Drops / Snow",
             "Gentle falling drops or snow"),
        ],
        default='SPARKS',
    )
    particle_count: bpy.props.IntProperty(
        name="Count",
        description="Number of particles",
        default=200,
        min=10,
        max=5000,
    )
    frame_start: bpy.props.IntProperty(
        name="Frame Start",
        description="First emission frame",
        default=1,
    )
    frame_end: bpy.props.IntProperty(
        name="Frame End",
        description="Last emission frame",
        default=60,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "vfx_type", text="")
        layout.prop(self, "particle_count", text="Count")
        row = layout.row()
        row.prop(self, "frame_start", text="Start")
        row.prop(self, "frame_end", text="End")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        try:
            self._apply_vfx(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] VFXParticles error: {e}")
        _set_output(self, "Target", target)

    def _apply_vfx(self, obj):
        preset = _VFX_PRESETS.get(self.vfx_type, _VFX_PRESETS['SPARKS'])

        # Remove a previous Qwen4 particle system to avoid duplicates.
        for mod in list(obj.modifiers):
            if mod.name.startswith("Qwen4_VFX"):
                obj.modifiers.remove(mod)

        inst = self._ensure_instance()

        mod = obj.modifiers.new(name="Qwen4_VFX", type='PARTICLE_SYSTEM')
        settings = mod.particle_system.settings
        settings.name = "Qwen4_VFX_Settings"
        settings.count = self.particle_count
        settings.frame_start = self.frame_start
        settings.frame_end = self.frame_end
        settings.lifetime = preset['lifetime']
        settings.lifetime_random = 0.2
        settings.emit_from = 'FACE'
        settings.physics_type = 'NEWTON'
        settings.normal_factor = preset['normal_factor']
        settings.effector_weights.gravity = preset['gravity']
        settings.render_type = 'OBJECT'
        settings.instance_object = inst
        settings.particle_size = preset['size']
        settings.size_random = preset['size_random']
        settings.use_rotations = True
        settings.rotation_factor_random = 0.5
        if self.vfx_type == 'STEAM':
            settings.brownian_factor = 0.3

    def _ensure_instance(self):
        """Create (or reuse) the hidden smooth icosphere used as instance."""
        name = "Qwen4_VFX_Instance"
        inst = bpy.data.objects.get(name)
        if inst is None:
            mesh = bpy.data.meshes.new(name)
            bm = bmesh.new()
            bmesh.ops.create_icosphere(bm, subdivisions=2, radius=1.0)
            bm.to_mesh(mesh)
            bm.free()
            if hasattr(mesh, "shade_smooth"):
                mesh.shade_smooth()
            inst = bpy.data.objects.new(name, mesh)
            bpy.context.scene.collection.objects.link(inst)
        inst.scale = (1.0, 1.0, 1.0)
        inst.hide_render = True
        inst.hide_viewport = True
        return inst


# ---------------------------------------------------------------------------
# Surface Scatter (GN) node
# ---------------------------------------------------------------------------

class Qwen4NodeSurfaceScatter(Qwen4Node):
    """Scatter instances of one object over another object's surface.

    Builds a Geometry Nodes modifier (Blender 5.1 ``interface.new_socket``
    API) that distributes Poisson-disk points on the surface, instances the
    object given on the ``Instance`` input with a random scale / Z-rotation
    and joins the result back with the original surface. Pure bpy work.
    """
    bl_idname = "Qwen4NodeSurfaceScatter"
    bl_label = "Surface Scatter (GN)"
    bl_width_default = 300
    bl_icon = 'GROUP'

    density: bpy.props.FloatProperty(
        name="Density",
        description="Point density on the surface",
        default=15.0,
        min=0.1,
        max=500.0,
    )
    min_scale: bpy.props.FloatProperty(
        name="Min Scale",
        description="Minimum instance scale",
        default=0.7,
        min=0.05,
        max=5.0,
    )
    max_scale: bpy.props.FloatProperty(
        name="Max Scale",
        description="Maximum instance scale",
        default=1.3,
        min=0.05,
        max=5.0,
    )
    seed: bpy.props.IntProperty(
        name="Seed",
        description="Random seed",
        default=42,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Surface")
        self.inputs.new(SOCKET_TYPES["object"], "Instance")
        self.outputs.new(SOCKET_TYPES["object"], "Surface")

    def draw_node_body(self, context, layout):
        layout.prop(self, "density", text="Density")
        row = layout.row()
        row.prop(self, "min_scale", text="Min")
        row.prop(self, "max_scale", text="Max")
        layout.prop(self, "seed", text="Seed")

    def execute(self):
        surface = _get_socket_value(self.inputs.get("Surface"))
        if surface is None:
            surface = bpy.context.active_object
        inst_obj = _get_socket_value(self.inputs.get("Instance"))
        if inst_obj is None:
            inst_obj = self._ensure_default_instance()
        if surface is None or surface.type != 'MESH':
            _set_output(self, "Surface", None)
            return
        try:
            self._build_scatter(surface, inst_obj)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] SurfaceScatter error: {e}")
        _set_output(self, "Surface", surface)

    def _ensure_default_instance(self):
        """Fallback instance (a small cube) when no Instance is linked."""
        name = "Qwen4_Scatter_Instance"
        inst = bpy.data.objects.get(name)
        if inst is None:
            mesh = bpy.data.meshes.new(name)
            bm = bmesh.new()
            bmesh.ops.create_cube(bm, size=0.2)
            bm.to_mesh(mesh)
            bm.free()
            inst = bpy.data.objects.new(name, mesh)
            bpy.context.scene.collection.objects.link(inst)
        inst.hide_render = True
        inst.hide_viewport = True
        return inst

    def _build_scatter(self, surface, inst_obj):
        # Remove a previous Qwen4 scatter modifier / node group.
        for mod in list(surface.modifiers):
            if mod.name.startswith("Qwen4_Scatter"):
                surface.modifiers.remove(mod)
        for ng in list(bpy.data.node_groups):
            if ng.name.startswith("Qwen4_SurfaceScatter"):
                bpy.data.node_groups.remove(ng)

        ng = bpy.data.node_groups.new(
            name="Qwen4_SurfaceScatter", type='GeometryNodeTree')
        ng.interface.new_socket(name="Geometry", in_out='INPUT',
                                socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name="Geometry", in_out='OUTPUT',
                                socket_type='NodeSocketGeometry')

        nodes = ng.nodes
        links = ng.links

        group_in = nodes.new('NodeGroupInput')
        group_in.location = (-700, 0)
        group_out = nodes.new('NodeGroupOutput')
        group_out.location = (600, 0)

        dist = nodes.new('GeometryNodeDistributePointsOnFaces')
        dist.location = (-450, 0)
        dist.distribute_method = 'POISSON'
        dist.inputs['Distance Min'].default_value = 0.1
        dist.inputs['Density Max'].default_value = self.density
        dist.inputs['Seed'].default_value = self.seed

        obj_info = nodes.new('GeometryNodeObjectInfo')
        obj_info.location = (-450, -250)
        obj_info.inputs['Object'].default_value = inst_obj

        inst_pts = nodes.new('GeometryNodeInstanceOnPoints')
        inst_pts.location = (-100, 0)

        # Random uniform scale -> Combine XYZ -> Scale.
        rand_scale = nodes.new('FunctionNodeRandomValue')
        rand_scale.location = (-450, -450)
        rand_scale.data_type = 'FLOAT'
        rand_scale.inputs['Min'].default_value = self.min_scale
        rand_scale.inputs['Max'].default_value = self.max_scale
        rand_scale.inputs['Seed'].default_value = self.seed
        scale_xyz = nodes.new('ShaderNodeCombineXYZ')
        scale_xyz.location = (-250, -450)
        links.new(rand_scale.outputs['Value'], scale_xyz.inputs['X'])
        links.new(rand_scale.outputs['Value'], scale_xyz.inputs['Y'])
        links.new(rand_scale.outputs['Value'], scale_xyz.inputs['Z'])

        # Random Z rotation -> Combine XYZ -> Rotation.
        rand_rot = nodes.new('FunctionNodeRandomValue')
        rand_rot.location = (-450, -650)
        rand_rot.data_type = 'FLOAT'
        rand_rot.inputs['Min'].default_value = 0.0
        rand_rot.inputs['Max'].default_value = 6.28318
        rand_rot.inputs['Seed'].default_value = self.seed + 1
        rot_xyz = nodes.new('ShaderNodeCombineXYZ')
        rot_xyz.location = (-250, -650)
        links.new(rand_rot.outputs['Value'], rot_xyz.inputs['Z'])

        join = nodes.new('GeometryNodeJoinGeometry')
        join.location = (300, 0)

        links.new(group_in.outputs['Geometry'], dist.inputs['Mesh'])
        links.new(dist.outputs['Points'], inst_pts.inputs['Points'])
        links.new(obj_info.outputs['Geometry'], inst_pts.inputs['Instance'])
        links.new(scale_xyz.outputs['Vector'], inst_pts.inputs['Scale'])
        links.new(rot_xyz.outputs['Vector'], inst_pts.inputs['Rotation'])

        # Keep the original surface and add the instances on top. Join
        # Geometry has a single (multi-data) input in Blender 5.1, so the
        # two geometries are linked sequentially into that one socket.
        links.new(group_in.outputs['Geometry'], join.inputs['Geometry'])
        links.new(inst_pts.outputs['Instances'], join.inputs['Geometry'])
        links.new(join.outputs['Geometry'], group_out.inputs['Geometry'])

        mod = surface.modifiers.new(name="Qwen4_Scatter", type='NODES')
        mod.node_group = ng


# ---------------------------------------------------------------------------
# Animation Video Render node
# ---------------------------------------------------------------------------

class Qwen4NodeVideoRender(Qwen4Node):
    """Render the animation to an MP4 and emit a Base64 frame preview.

    Configures FFMPEG (MPEG4 / H264) output, renders the animation into
    *output_dir*, renames the result to ``qwen4_anim.mp4`` and renders the
    current frame as a PNG whose Base64 payload feeds an Image Preview node.
    Render settings are restored in a ``finally`` block.
    """
    bl_idname = "Qwen4NodeVideoRender"
    bl_label = "Animation Video Render"
    bl_width_default = 300
    bl_icon = 'RENDER_ANIMATION'

    output_dir: bpy.props.StringProperty(
        name="Output Directory",
        description="Directory for the rendered video",
        default="//renders",
        subtype='DIR_PATH',
    )
    engine: bpy.props.EnumProperty(
        name="Engine",
        description="Render engine",
        items=[
            ('BLENDER_EEVEE', "EEVEE (Быстро)",
             "Fast real-time EEVEE render"),
            ('CYCLES', "Cycles GPU",
             "Path-traced Cycles render on the GPU"),
        ],
        default='BLENDER_EEVEE',
    )
    samples: bpy.props.IntProperty(
        name="Samples",
        description="Cycles render samples",
        default=32,
        min=8,
        max=256,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["image"], "PreviewImage")

    def draw_node_body(self, context, layout):
        layout.prop(self, "output_dir", text="")
        layout.prop(self, "engine", text="")
        layout.prop(self, "samples", text="Samples")

    def execute(self):
        scene = bpy.context.scene
        try:
            preview_b64 = self._render_animation(scene)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] VideoRender error: {e}")
            preview_b64 = ""
        _set_output(self, "PreviewImage", preview_b64)

    def _apply_engine(self, scene):
        """Set the render engine, tolerating EEVEE identifier changes."""
        try:
            scene.render.engine = self.engine
            return
        except TypeError:
            pass
        if self.engine == 'BLENDER_EEVEE':
            try:
                scene.render.engine = 'BLENDER_EEVEE_NEXT'
                print("[Qwen4] VideoRender: using BLENDER_EEVEE_NEXT")
                return
            except TypeError:
                pass
        print(f"[Qwen4] VideoRender: engine '{self.engine}' unavailable")

    def _render_animation(self, scene):
        old_engine = scene.render.engine
        old_filepath = scene.render.filepath
        old_media_type = scene.render.image_settings.media_type
        old_format = scene.render.image_settings.file_format
        old_ff_format = scene.render.ffmpeg.format
        old_ff_codec = scene.render.ffmpeg.codec
        old_samples = getattr(scene.cycles, 'samples', 32)
        old_device = getattr(scene.cycles, 'device', 'CPU')

        try:
            self._apply_engine(scene)
            if scene.render.engine == 'CYCLES':
                scene.cycles.samples = self.samples
                scene.cycles.use_denoising = True
                try:
                    scene.cycles.denoiser = 'OPENIMAGEDENOISE'
                except (TypeError, AttributeError):
                    pass
                _enable_cycles_gpu(scene)

            out_dir = bpy.path.abspath(self.output_dir)
            os.makedirs(out_dir, exist_ok=True)

            # Blender 5.1 gates the FFMPEG container behind media_type.
            scene.render.image_settings.media_type = 'VIDEO'
            scene.render.image_settings.file_format = 'FFMPEG'
            scene.render.ffmpeg.format = 'MPEG4'
            scene.render.ffmpeg.codec = 'H264'
            scene.render.filepath = os.path.join(out_dir, "qwen4_anim")

            with bpy.context.temp_override(scene=scene):
                bpy.ops.render.render(animation=True)

            self._normalize_mp4_name(out_dir)

            # Render the current frame as a PNG preview.
            scene.render.image_settings.media_type = 'IMAGE'
            scene.render.image_settings.file_format = 'PNG'
            preview_path = os.path.join(out_dir, "qwen4_anim_preview.png")
            scene.render.filepath = preview_path
            with bpy.context.temp_override(scene=scene):
                bpy.ops.render.render(write_still=True)
            return _encode_image_preview(preview_path)
        finally:
            scene.render.engine = old_engine
            scene.render.filepath = old_filepath
            scene.render.image_settings.media_type = old_media_type
            scene.render.image_settings.file_format = old_format
            scene.render.ffmpeg.format = old_ff_format
            scene.render.ffmpeg.codec = old_ff_codec
            scene.cycles.samples = old_samples
            scene.cycles.device = old_device

    def _normalize_mp4_name(self, out_dir):
        """Rename Blender's frame-ranged mp4 to qwen4_anim.mp4."""
        final_path = os.path.join(out_dir, "qwen4_anim.mp4")
        try:
            for fname in os.listdir(out_dir):
                if fname.startswith("qwen4_anim") and fname.endswith(".mp4"):
                    src = os.path.join(out_dir, fname)
                    if os.path.abspath(src) != os.path.abspath(final_path):
                        os.replace(src, final_path)
                    break
        except OSError as e:
            print(f"[Qwen4] VideoRender: mp4 rename failed: {e}")


# ---------------------------------------------------------------------------
# Batch Prompt Queue node (v5.0 Asset & Safety Suite)
# ---------------------------------------------------------------------------

_BATCH_QUEUE_SYSTEM_PROMPT = (
    "You are a Blender 5.1 Python scripting expert. "
    "Generate a complete Python script that creates a new mesh object "
    "matching the given task description. "
    "The script must use bpy.data.meshes.new(), bpy.data.objects.new(), "
    "and link the object to the scene collection. "
    "Use bpy.context.temp_override() for context overrides. "
    "All bpy operations must run at the top level of the script. "
    "Do NOT use viewport/UI operators. Only use data-API operations. "
    "Do NOT delete existing objects. "
    "Return ONLY the Python code, no explanations."
)


class Qwen4NodeBatchQueue(Qwen4Node):
    """Process a queue of generation tasks from a Text datablock.

    Non-blocking: for every non-empty line of the selected Text block the
    node requests an object generation from the LLM (offset along X by
    ``index * spacing_x``, named ``Batch_01``, ``Batch_02``, ...), executes
    the returned code and tracks the last created object. Outputs the last
    processed task text and the last created object.
    """
    bl_idname = "Qwen4NodeBatchQueue"
    bl_label = "Batch Prompt Queue"
    bl_width_default = 320
    bl_icon = 'OUTLINER_OB_FONT'

    text_block: bpy.props.PointerProperty(
        name="Task List",
        description="Text datablock with one task per line",
        type=bpy.types.Text,
    )
    spacing_x: bpy.props.FloatProperty(
        name="Spacing X",
        description="X-axis offset between generated objects",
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
        self.width = 320
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.outputs.new(SOCKET_TYPES["string"], "Prompt")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "text_block", text="")
        layout.prop(self, "spacing_x", text="Spacing X")
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an AsyncLLMTask for each queued task line."""
        self.last_error = ""
        last_prompt = ""
        last_obj = None

        if self.text_block is None:
            self.last_error = "No Text datablock selected"
            return
        lines = [
            ln.strip()
            for ln in self.text_block.as_string().splitlines()
            if ln.strip()
        ]
        if not lines:
            self.last_error = "Text block is empty"
            return

        api_url, model_name = resolve_llm_endpoint(self)
        total = len(lines)

        for index, line in enumerate(lines):
            obj_name = f"Batch_{index + 1:02d}"
            offset_x = index * self.spacing_x
            user_content = (
                f"{line}\n\n"
                f"IMPORTANT: Name the new object '{obj_name}' and offset it "
                f"along the X axis by {offset_x:.2f} units "
                f"(set obj.location.x = {offset_x:.2f}). "
                f"This is task {index + 1} of {total}."
            )
            print(f"[Qwen4 BatchQueue] Task {index + 1}/{total}: {line[:60]}")

            task = AsyncLLMTask(
                lambda _uc=user_content: generate_code(
                    _BATCH_QUEUE_SYSTEM_PROMPT, _uc, api_url, model_name,
                )
            )
            completed = yield task
            last_prompt = line

            if completed.error is not None:
                err = completed.error
                if isinstance(err, urllib.error.URLError):
                    self.last_error = f"Connection error: {err.reason}"
                    print(f"[Qwen4 BatchQueue] Connection error: {err.reason}")
                else:
                    self.last_error = str(err)
                    print(f"[Qwen4 BatchQueue] Error: {err}")
                continue

            code = completed.code or ""
            if not code:
                self.last_error = f"Empty response for task {index + 1}"
                continue

            # Execute the generated code immediately
            try:
                exec(code, {"bpy": bpy})  # noqa: S102
                new_obj = bpy.data.objects.get(obj_name)
                if new_obj is None:
                    # Fallback: find the most recently added object
                    new_obj = bpy.context.view_layer.objects.active
                if new_obj is not None:
                    last_obj = new_obj
                    print(f"[Qwen4 BatchQueue] Created: {new_obj.name}")
                else:
                    print(f"[Qwen4 BatchQueue] Task {index + 1}: no object found")
            except Exception as e:  # noqa: BLE001
                self.last_error = f"Exec error (task {index + 1}): {e}"
                print(f"[Qwen4 BatchQueue] Exec error: {e}")

        _set_output(self, "Prompt", last_prompt)
        _set_output(self, "Target", last_obj)

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Asset Marker node (v5.0 Asset & Safety Suite)
# ---------------------------------------------------------------------------

class Qwen4NodeAssetMarker(Qwen4Node):
    """Mark the target object (and its materials) as a Blender asset.

    Calls ``asset_mark()`` + ``asset_generate_preview()`` and adds the
    configured tags, so the object immediately appears in the Blender
    Asset Browser. Target comes from the input socket or, when empty,
    from the active scene object.
    """
    bl_idname = "Qwen4NodeAssetMarker"
    bl_label = "Mark as Blender Asset"
    bl_width_default = 280
    bl_icon = 'ASSET_MANAGER'

    mark_object: bpy.props.BoolProperty(
        name="Пометить объект",
        description="Mark the object itself as an asset",
        default=True,
    )
    mark_materials: bpy.props.BoolProperty(
        name="Пометить материалы",
        description="Mark all object materials as assets",
        default=True,
    )
    asset_tags: bpy.props.StringProperty(
        name="Теги (через запятую)",
        description="Comma-separated tags added to the asset data",
        default="Qwen4, AI_Generated",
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
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "mark_object")
        layout.prop(self, "mark_materials")
        layout.prop(self, "asset_tags", text="Теги")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    @staticmethod
    def _add_tags(id_block, tags):
        """Add missing tags to an asset's tag list."""
        existing = {t.name for t in id_block.asset_data.tags}
        for tag in tags:
            if tag not in existing:
                id_block.asset_data.tags.new(tag)

    def execute(self):
        self.last_error = ""
        obj = _get_socket_value(self.inputs.get("Target"))
        if obj is None:
            obj = bpy.context.view_layer.objects.active
        if obj is None:
            self.last_error = "No target object (socket or active)"
            _set_output(self, "Target", None)
            return

        tags = [t.strip() for t in self.asset_tags.split(",") if t.strip()]
        try:
            if self.mark_object:
                if obj.asset_data is None:
                    obj.asset_mark()
                self._add_tags(obj, tags)
                try:
                    obj.asset_generate_preview()
                except Exception as exc:  # noqa: BLE001
                    # Preview needs a UI context; marking still succeeded.
                    print(f"[Qwen4 AssetMarker] preview failed: {exc}")
            if self.mark_materials:
                for slot in obj.material_slots:
                    mat = slot.material
                    if mat is None:
                        continue
                    if mat.asset_data is None:
                        mat.asset_mark()
                    self._add_tags(mat, tags)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"Asset mark failed: {exc}"
            print(f"[Qwen4 AssetMarker] {exc}")

        _set_output(self, "Target", obj)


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
    Qwen4NodeStudioLightCam,
    Qwen4NodePhysicsSim,
    Qwen4NodeRenderOutput,
    Qwen4NodeVFXParticles,
    Qwen4NodeSurfaceScatter,
    Qwen4NodeVideoRender,
    Qwen4NodeBatchQueue,
    Qwen4NodeAssetMarker,
)
