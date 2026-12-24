# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — v3.0 Production & Kitbash Suite nodes.

Nodes:
  Qwen4NodePBRFolderLoader  — auto-build a Principled BSDF from a PBR folder
  Qwen4NodeChatRefiner      — non-blocking LLM point-edit of existing code
  Qwen4NodeTerrainBuilder   — non-blocking LLM procedural terrain + biomes
  Qwen4NodeBooleanKitbash   — boolean modifier kitbash (diff/union/intersect)
  Qwen4NodeClonerArray      — linear / radial array of object copies
  Qwen4NodeCameraSwitcher   — multi-camera timeline-marker switcher
"""

import math
import os
import re
import urllib.error

import bpy
from mathutils import Vector

from .llm_client import (
    AsyncLLMTask,
    generate_code,
    resolve_code_reference,
    resolve_llm_endpoint,
    run_async_generator_sync,
    store_code_for_transfer,
)
from .node_base import Qwen4Node
from .nodes_extended import (
    _get_socket_value,
    _llm_builder_async_run,
    _set_output,
)
from .sockets import SOCKET_TYPES

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_object(node, name):
    """Read an object input socket, falling back to the active object.

    Blender allows a string socket to be linked into an object socket, so the
    incoming value is not guaranteed to be an :class:`bpy.types.Object`.
    Validate the type and fall back to ``bpy.context.active_object``.
    """
    value = _get_socket_value(node.inputs.get(name))
    if isinstance(value, bpy.types.Object):
        return value
    return bpy.context.active_object


def _mix_active_socket(sockets, name):
    """Return the enabled socket called *name*.

    ``ShaderNodeMix`` exposes one socket per data type (several sockets share
    the name ``A`` / ``B`` / ``Factor`` / ``Result``); only the ones matching
    the active ``data_type`` are enabled.
    """
    for sock in sockets:
        if sock.name == name and sock.enabled:
            return sock
    return None


# ---------------------------------------------------------------------------
# PBR Texture Folder Loader
# ---------------------------------------------------------------------------

_TEX_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.exr', '.tif', '.tiff')

# Ordered most-specific-first so e.g. "basecolor_normal" resolves to normal.
_MAP_PATTERNS = (
    ('normal', ('normal', 'nrm', 'nor')),
    ('rough', ('rough',)),
    ('metal', ('metal',)),
    ('disp', ('disp', 'height', 'displacement')),
    ('ao', ('ao', 'occlusion', 'ambient')),
    ('albedo', ('albedo', 'basecolor', 'base_color', 'diff', 'diffuse',
                'color', 'col')),
)


def _classify_texture(filename):
    """Map a texture filename to a PBR slot via word-start keywords."""
    stem = os.path.splitext(filename)[0].lower()
    tokens = re.split(r'[^a-z0-9]+', stem)
    for map_type, keywords in _MAP_PATTERNS:
        for token in tokens:
            if any(token.startswith(kw) for kw in keywords):
                return map_type
    return None


def _scan_texture_folder(tex_dir):
    """Return ``{map_type: filepath}`` for recognised images in *tex_dir*."""
    files = {}
    if not tex_dir or not os.path.isdir(tex_dir):
        return files
    for fname in sorted(os.listdir(tex_dir)):
        full = os.path.join(tex_dir, fname)
        if not os.path.isfile(full):
            continue
        if not fname.lower().endswith(_TEX_EXTENSIONS):
            continue
        map_type = _classify_texture(fname)
        if map_type and map_type not in files:
            files[map_type] = full
    return files

class Qwen4NodePBRFolderLoader(Qwen4Node):
    """Auto-build a Principled BSDF material from a folder of PBR textures.

    Scans *tex_dir* for image maps, classifies them by filename keywords
    (albedo / normal / roughness / metallic / AO / displacement), wires a
    full Texture Coordinate -> Mapping -> Image Texture -> Principled BSDF
    tree (``Non-Color`` colour space for every map except albedo) and assigns
    the material to the target. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodePBRFolderLoader"
    bl_label = "PBR Texture Folder Loader"
    bl_width_default = 300
    bl_icon = 'IMAGE_DATA'

    tex_dir: bpy.props.StringProperty(
        name="Texture Folder",
        description="Folder containing PBR texture maps",
        default="",
        subtype='DIR_PATH',
    )
    uv_scale: bpy.props.FloatProperty(
        name="UV Scale",
        description="Tiling scale applied to the UV coordinates",
        default=1.0,
        min=0.1,
        max=50.0,
    )
    use_displacement: bpy.props.BoolProperty(
        name="Displacement",
        description="Wire the height/displacement map into the material output",
        default=False,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "tex_dir", text="")
        layout.prop(self, "uv_scale", text="UV Scale")
        layout.prop(self, "use_displacement", text="")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        files = _scan_texture_folder(bpy.path.abspath(self.tex_dir))
        if not files:
            print(f"[Qwen4] PBRFolderLoader: no textures in '{self.tex_dir}'")
            _set_output(self, "Target", target)
            return
        try:
            self._build_material(target, files)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] PBRFolderLoader error: {e}")
        _set_output(self, "Target", target)

    def _build_material(self, target, files):
        """Create (or rebuild) the Qwen4 PBR material and assign it."""
        mat_name = f"Qwen4_PBR_{target.name}"
        mat = bpy.data.materials.get(mat_name)
        if mat is None:
            mat = bpy.data.materials.new(name=mat_name)
        # Blender 5.1: new materials expose a node tree by default.
        nt = mat.node_tree
        nt.nodes.clear()
        links = nt.links

        out = nt.nodes.new('ShaderNodeOutputMaterial')
        out.location = (700, 0)
        bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
        bsdf.location = (350, 0)
        texco = nt.nodes.new('ShaderNodeTexCoord')
        texco.location = (-800, 0)
        mapping = nt.nodes.new('ShaderNodeMapping')
        mapping.location = (-600, 0)
        mapping.inputs['Scale'].default_value = (self.uv_scale,) * 3

        has_uv = len(target.data.uv_layers) > 0
        links.new(texco.outputs['UV' if has_uv else 'Generated'],
                  mapping.inputs['Vector'])
        links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])

        tex_nodes = {}
        y = 200
        for map_type, filepath in files.items():
            img = bpy.data.images.load(filepath, check_existing=True)
            if map_type != 'albedo':
                try:
                    img.colorspace_settings.name = 'Non-Color'
                except (TypeError, AttributeError):
                    pass
            tex = nt.nodes.new('ShaderNodeTexImage')
            tex.location = (-350, y)
            tex.image = img
            links.new(mapping.outputs['Vector'], tex.inputs['Vector'])
            tex_nodes[map_type] = tex
            y -= 260

        self._wire_bsdf(mat, nt, bsdf, out, tex_nodes, links)

        if len(target.data.materials) == 0:
            target.data.materials.append(mat)
        else:
            target.data.materials[0] = mat

    def _wire_bsdf(self, mat, nt, bsdf, out, tex_nodes, links):
        """Connect the classified texture nodes to the Principled BSDF."""
        albedo = tex_nodes.get('albedo')
        ao = tex_nodes.get('ao')
        if albedo is not None:
            wired = False
            if ao is not None:
                try:
                    mix = nt.nodes.new('ShaderNodeMix')
                    mix.location = (60, -120)
                    mix.data_type = 'RGBA'
                    mix.blend_type = 'MULTIPLY'
                    _mix_active_socket(mix.inputs, 'Factor').default_value = 1.0
                    links.new(albedo.outputs['Color'],
                              _mix_active_socket(mix.inputs, 'A'))
                    links.new(ao.outputs['Color'],
                              _mix_active_socket(mix.inputs, 'B'))
                    links.new(_mix_active_socket(mix.outputs, 'Result'),
                              bsdf.inputs['Base Color'])
                    wired = True
                except (TypeError, AttributeError, KeyError):
                    wired = False
            if not wired:
                links.new(albedo.outputs['Color'], bsdf.inputs['Base Color'])

        rough = tex_nodes.get('rough')
        if rough is not None:
            links.new(rough.outputs['Color'], bsdf.inputs['Roughness'])
        metal = tex_nodes.get('metal')
        if metal is not None:
            links.new(metal.outputs['Color'], bsdf.inputs['Metallic'])
        normal = tex_nodes.get('normal')
        if normal is not None:
            nmap = nt.nodes.new('ShaderNodeNormalMap')
            nmap.location = (60, -420)
            links.new(normal.outputs['Color'], nmap.inputs['Color'])
            links.new(nmap.outputs['Normal'], bsdf.inputs['Normal'])

        disp = tex_nodes.get('disp')
        if disp is not None and self.use_displacement:
            try:
                mat.displacement_method = 'BOTH'
            except (TypeError, AttributeError):
                pass
            disp_node = nt.nodes.new('ShaderNodeDisplacement')
            disp_node.location = (350, -460)
            links.new(disp.outputs['Color'], disp_node.inputs['Height'])
            links.new(disp_node.outputs['Displacement'],
                      out.inputs['Displacement'])

# ---------------------------------------------------------------------------
# Chat Prompt Refiner (non-blocking)
# ---------------------------------------------------------------------------

_REFINER_SYSTEM_PROMPT = (
    "You are a Blender 5.1 Python scripting expert performing surgical edits. "
    "You receive an existing bpy script and an instruction describing a small "
    "change. Apply ONLY the requested change and keep every other part of the "
    "script (geometry, materials, transforms, logic) exactly as it is. "
    "CRITICAL: Use ONLY ng.interface.new_socket(...) for Geometry Nodes, never "
    "ng.inputs.new()/ng.outputs.new(). Use bpy.context.temp_override() for "
    "context. All bpy operations at the top level - no function wrapper, no "
    "__main__ guard. Do NOT use viewport/UI operators. Do NOT delete existing "
    "objects. Return ONLY the complete updated Python code, no explanations."
)


class Qwen4NodeChatRefiner(Qwen4Node):
    """Non-blocking point-edit of an existing generated script.

    Takes the code on the ``Code`` input (resolving ``QWEN4_TEXT:``
    references), sends it together with *followup_prompt* to Qwen4 for a
    surgical modification that preserves the already-created geometry, and
    stores the updated code via the shared transfer datablock. On any error
    the original code is passed through unchanged so no geometry is lost.
    """
    bl_idname = "Qwen4NodeChatRefiner"
    bl_label = "Chat Prompt Refiner"
    bl_width_default = 300
    bl_icon = 'CONSOLE'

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
    followup_prompt: bpy.props.StringProperty(
        name="Правка",
        description="What to change in the incoming script",
        default="",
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
        self.color = (0.18, 0.28, 0.42)
        self.inputs.new(SOCKET_TYPES["code"], "Code")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_node_body(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        layout.prop(self, "followup_prompt", text="")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an ``AsyncLLMTask`` for the refinement call."""
        self.last_error = ""
        code = resolve_code_reference(
            _get_socket_value(self.inputs.get("Code")))
        followup = self.followup_prompt.strip()

        # Nothing to refine -> pass the code through unchanged.
        if not code or not code.strip() or not followup:
            _set_output(self, "Code", store_code_for_transfer(code or ""))
            return

        user_content = (
            "Apply the following instruction to the Blender Python script "
            "below. Change ONLY what the instruction asks for and keep all "
            "existing geometry, materials and logic intact.\n\n"
            f"Instruction: {followup}\n\n"
            f"Current script:\n```python\n{code}\n```"
        )
        api_url, model_name = resolve_llm_endpoint(self)
        task = AsyncLLMTask(
            lambda: generate_code(
                _REFINER_SYSTEM_PROMPT, user_content, api_url, model_name)
        )
        completed = yield task

        if completed.error is not None:
            err = completed.error
            if isinstance(err, urllib.error.URLError):
                self.last_error = f"Connection error: {err.reason}"
            else:
                self.last_error = str(err)
            out_code = code  # preserve the original on failure
        else:
            out_code = completed.code or code
        _set_output(self, "Code", store_code_for_transfer(out_code))

    def execute(self):
        run_async_generator_sync(self.async_run())

# ---------------------------------------------------------------------------
# Terrain & Biome Builder (non-blocking)
# ---------------------------------------------------------------------------

_TERRAIN_SYSTEM_PROMPT = (
    "You are a Blender 5.1 procedural-terrain expert. "
    "Generate a complete Python script that builds a landscape: a dense grid "
    "mesh (or a Geometry Nodes setup) displaced by noise (a Displace modifier "
    "with a Noise/Clouds texture, or vertex displacement). "
    "Then create a shader that blends biome layers by height and surface "
    "slope: grass, dirt/soil, rock and snow. Use ShaderNodeNewGeometry to read "
    "the Normal Z (slope) and Position Z (height), and ShaderNodeMix / "
    "ShaderNodeMapRange to blend the layer colours and roughness. "
    "CRITICAL: Use ONLY ng.interface.new_socket(...) for Geometry Nodes, never "
    "ng.inputs.new()/ng.outputs.new(). Use bpy.context.temp_override() for "
    "context. All bpy operations at the top level - no function wrapper, no "
    "__main__ guard. Do NOT use viewport/UI operators. Only data-API. "
    "Do NOT delete existing objects. Return ONLY the Python code."
)


class Qwen4NodeTerrainBuilder(Qwen4Node):
    """Non-blocking LLM node generating a procedural terrain + biome shader.

    Sends the prompt to the local LLM with a terrain-specialised system prompt
    (dense grid / Geometry Nodes noise displacement plus a height- and
    slope-based biome shader) and emits the generated bpy script on the
    ``Code`` output via the shared code-transfer datablock.
    """
    bl_idname = "Qwen4NodeTerrainBuilder"
    bl_label = "Terrain & Biome Builder"
    bl_width_default = 320
    bl_icon = 'RNDCURVE'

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
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_node_body(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an ``AsyncLLMTask`` for the terrain code."""
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        yield from _llm_builder_async_run(
            self, _TERRAIN_SYSTEM_PROMPT, prompt, "", None)

    def execute(self):
        run_async_generator_sync(self.async_run())

# ---------------------------------------------------------------------------
# Boolean & Kitbash
# ---------------------------------------------------------------------------


class Qwen4NodeBooleanKitbash(Qwen4Node):
    """Apply a Boolean modifier to cut / union / intersect two objects.

    Adds a BOOLEAN modifier to *Base* using *Cutter* as the operand. When
    *apply_bool* is set the modifier is baked into the mesh and the cutter is
    hidden (``hide_viewport`` / ``hide_render``), which is the typical
    kitbash workflow. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeBooleanKitbash"
    bl_label = "Boolean & Kitbash"
    bl_width_default = 280
    bl_icon = 'MOD_BOOLEAN'

    operation: bpy.props.EnumProperty(
        name="Operation",
        description="Boolean operation",
        items=[
            ('DIFFERENCE', "Difference (Вырез)",
             "Subtract the cutter volume from the base"),
            ('UNION', "Union (Объединение)",
             "Merge base and cutter into a single mesh"),
            ('INTERSECT', "Intersect (Пересечение)",
             "Keep only the overlapping volume"),
        ],
        default='DIFFERENCE',
    )
    apply_bool: bpy.props.BoolProperty(
        name="Применить и скрыть резак",
        description="Apply the modifier and hide the cutter object",
        default=True,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Base")
        self.inputs.new(SOCKET_TYPES["object"], "Cutter")
        self.outputs.new(SOCKET_TYPES["object"], "Base")

    def draw_node_body(self, context, layout):
        layout.prop(self, "operation", text="")
        layout.prop(self, "apply_bool", text="")

    def execute(self):
        base = _resolve_object(self, "Base")
        cutter = _resolve_object(self, "Cutter")
        if base is None or base.type != 'MESH':
            _set_output(self, "Base", None)
            return
        if cutter is None or cutter.type != 'MESH' or cutter == base:
            print("[Qwen4] BooleanKitbash: no valid cutter, base passed through")
            _set_output(self, "Base", base)
            return
        try:
            self._apply_boolean(base, cutter)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] BooleanKitbash error: {e}")
        _set_output(self, "Base", base)

    def _apply_boolean(self, base, cutter):
        """Add the boolean modifier and optionally bake + hide the cutter."""
        for mod in list(base.modifiers):
            if mod.name.startswith("Qwen4_Boolean"):
                base.modifiers.remove(mod)
        mod = base.modifiers.new(name="Qwen4_Boolean", type='BOOLEAN')
        mod.operation = self.operation
        mod.object = cutter
        try:
            mod.solver = 'EXACT'
        except (TypeError, AttributeError):
            pass
        if self.apply_bool:
            self._apply_modifier(base, mod.name)
            cutter.hide_viewport = True
            cutter.hide_render = True

    def _apply_modifier(self, obj, mod_name):
        """Bake *mod_name* into *obj* using a context override."""
        view_layer = bpy.context.view_layer
        if view_layer.objects.get(obj.name) is None:
            try:
                bpy.context.scene.collection.objects.link(obj)
            except RuntimeError:
                pass
        with bpy.context.temp_override(object=obj, active_object=obj,
                                       selected_objects=[obj],
                                       selected_editable_objects=[obj]):
            bpy.ops.object.modifier_apply(modifier=mod_name)

# ---------------------------------------------------------------------------
# Array & Radial Cloner
# ---------------------------------------------------------------------------


class Qwen4NodeClonerArray(Qwen4Node):
    """Create a linear or radial array of copies of the target object.

    *LINEAR* duplicates the target along +X with a fixed offset; *RADIAL*
    distributes the copies on a circle of the given radius, rotating each copy
    to face outward. The original is kept and the copies are linked into the
    scene collection. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeClonerArray"
    bl_label = "Array & Radial Cloner"
    bl_width_default = 280
    bl_icon = 'MOD_ARRAY'

    clone_mode: bpy.props.EnumProperty(
        name="Mode",
        description="Array layout",
        items=[
            ('LINEAR', "Linear Array", "Copies in a straight row along +X"),
            ('RADIAL', "Radial Circle", "Copies distributed on a circle"),
        ],
        default='LINEAR',
    )
    count: bpy.props.IntProperty(
        name="Count",
        description="Number of copies to create",
        default=6,
        min=2,
        max=64,
    )
    offset_or_radius: bpy.props.FloatProperty(
        name="Offset / Radius",
        description="Spacing between copies (linear) or circle radius (radial)",
        default=2.0,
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
        layout.prop(self, "clone_mode", text="")
        layout.prop(self, "count", text="Count")
        layout.prop(self, "offset_or_radius", text="Offset/Radius")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None:
            _set_output(self, "Target", None)
            return
        try:
            self._clone(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] ClonerArray error: {e}")
        _set_output(self, "Target", target)

    def _clone(self, target):
        """Duplicate *target* according to the selected layout."""
        scene = bpy.context.scene
        collection = scene.collection
        if self.clone_mode == 'LINEAR':
            for i in range(1, self.count):
                self._make_copy(target, collection,
                                location=(self.offset_or_radius * i, 0, 0))
        else:
            radius = self.offset_or_radius
            step = 2.0 * math.pi / self.count
            for i in range(self.count):
                angle = step * i
                loc = (radius * math.cos(angle), radius * math.sin(angle), 0.0)
                self._make_copy(target, collection, location=loc,
                                rotation=(0.0, 0.0, angle))

    def _make_copy(self, target, collection, location, rotation=(0, 0, 0)):
        """Create one linked duplicate of *target* and link it to *collection*."""
        copy = target.copy()
        if target.data is not None:
            copy.data = target.data
        copy.location = location
        copy.rotation_euler = rotation
        collection.objects.link(copy)
        return copy

# ---------------------------------------------------------------------------
# Multi-Cam Timeline Switcher
# ---------------------------------------------------------------------------


class Qwen4NodeCameraSwitcher(Qwen4Node):
    """Create several cameras around the target and bind them to timeline markers.

    Builds *cam_count* cameras (wide, close-up, low dramatic, side) each with a
    TRACK_TO constraint aimed at the target, then adds a timeline marker every
    *switch_interval* frames so the cameras cut automatically during a render.
    Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeCameraSwitcher"
    bl_label = "Multi-Cam Timeline Switcher"
    bl_width_default = 280
    bl_icon = 'CAMERA_DATA'

    cam_count: bpy.props.IntProperty(
        name="Cameras",
        description="Number of cameras to create",
        default=3,
        min=2,
        max=4,
    )
    switch_interval: bpy.props.IntProperty(
        name="Interval (frames)",
        description="Frames between camera cuts",
        default=30,
        min=10,
        max=120,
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
        layout.prop(self, "cam_count", text="Cameras")
        layout.prop(self, "switch_interval", text="Interval")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None:
            _set_output(self, "Target", None)
            return
        try:
            self._build_cameras(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] CameraSwitcher error: {e}")
        _set_output(self, "Target", target)

    def _build_cameras(self, target):
        """Create the camera rig and bind each camera to a timeline marker."""
        scene = bpy.context.scene
        loc = target.location if target.location.length > 0 else Vector((0, 0, 0))
        # (name, offset, lens) — wide, close-up, low dramatic, side.
        presets = (
            ("Wide", Vector((0.0, -8.0, 4.0)), 35.0),
            ("Close", Vector((0.0, -3.0, 1.5)), 85.0),
            ("Low", Vector((4.0, -4.0, 0.6)), 50.0),
            ("Side", Vector((7.0, 0.0, 2.5)), 50.0),
        )
        cameras = []
        for i in range(self.cam_count):
            name, offset, lens = presets[i]
            cam = self._make_camera(name, loc + offset, lens)
            self._add_track_to(cam, target)
            cameras.append(cam)
        self._bind_markers(scene, cameras)

    def _make_camera(self, name, location, lens):
        """Create a camera datablock + object and link it to the scene."""
        cam_data = bpy.data.cameras.new(name=f"Qwen4Cam_{name}")
        cam_data.lens = lens
        cam = bpy.data.objects.new(f"Qwen4Cam_{name}", cam_data)
        bpy.context.scene.collection.objects.link(cam)
        cam.location = location
        return cam

    def _add_track_to(self, cam, target):
        """Aim *cam* at *target* with a TRACK_TO constraint."""
        con = cam.constraints.new(type='TRACK_TO')
        con.target = target
        con.track_axis = 'TRACK_NEGATIVE_Z'
        con.up_axis = 'UP_Y'

    def _bind_markers(self, scene, cameras):
        """Add one timeline marker per camera, spaced by switch_interval."""
        for i, cam in enumerate(cameras):
            frame = i * self.switch_interval
            marker = scene.timeline_markers.new(
                name=f"Qwen4_Cut_{i + 1}", frame=frame)
            marker.camera = cam

# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodePBRFolderLoader,
    Qwen4NodeChatRefiner,
    Qwen4NodeTerrainBuilder,
    Qwen4NodeBooleanKitbash,
    Qwen4NodeClonerArray,
    Qwen4NodeCameraSwitcher,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)