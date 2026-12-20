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
"""

import os
import urllib.error

import bpy

from .llm_client import (
    AsyncLLMTask,
    generate_code,
    run_async_generator_sync,
    store_code_for_transfer,
)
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
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        code = _get_socket_value(self.inputs.get("Code")) or ""
        image = _get_socket_value(self.inputs.get("Image")) or ""
        
        # For now, return the input code unchanged
        # In real implementation, this would call the vision model API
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
            if self.add_bevel:
                if "Bevel" not in target.modifiers:
                    mod = target.modifiers.new(name="Bevel", type='BEVEL')
                    mod.width = 0.02
                    mod.segments = 2
            
            # Add weighted normal modifier
            if self.weighted_normals:
                if "WeightedNormal" not in target.modifiers:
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
        except Exception as e:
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
        except Exception as e:
            print(f"[Qwen4] BatchExport error: {e}")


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
)
