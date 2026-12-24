# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — v4.0 Procedural & Sculpting Suite nodes.

Nodes:
  Qwen4NodeCurveArchitect   — non-blocking LLM curve / pipe generator
  Qwen4NodeGreebleDetailer  — Geometry Nodes sci-fi greeble panel detailer
  Qwen4NodeSymmetryMirror   — mirror modifier with bisect cut + normal weld
  Qwen4NodeVoxelRemesh      — voxel remesh with optional smoothing pass
  Qwen4NodeMultiMatBaker    — bake many materials into one diffuse atlas
  Qwen4NodeSceneOrganizer   — collection / prefab grouping with parent Empty
"""

import os

import bpy
from mathutils import Vector

from .llm_client import run_async_generator_sync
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


def _enabled_socket(sockets, name):
    """Return the enabled socket called *name*.

    Geometry Nodes function nodes (e.g. ``FunctionNodeRandomValue``) expose
    one socket per data type; only the sockets matching the active
    ``data_type`` are enabled.
    """
    for sock in sockets:
        if sock.name == name and sock.enabled:
            return sock
    return None


def _make_active(obj):
    """Make *obj* the view-layer active object (needed for mode switches).

    In background mode ``view_layer.objects.active`` is None, and operators
    such as ``mode_set`` silently no-op without it.
    """
    bpy.context.view_layer.objects.active = obj


def _override_context(obj):
    """Return a temp_override context dict targeting *obj*."""
    return bpy.context.temp_override(
        object=obj, active_object=obj,
        selected_objects=[obj], selected_editable_objects=[obj],
    )


# ---------------------------------------------------------------------------
# Curve & Pipe Architect (non-blocking)
# ---------------------------------------------------------------------------

_CURVE_SYSTEM_PROMPT = (
    "You are a Blender 5.1 curve-modelling expert. "
    "Generate a complete Python script that builds curve splines and pipes "
    "with bpy.data.curves.new(name, type='CURVE'): set curve.dimensions='3D', "
    "add splines with curve.splines.new('BEZIER') (or 'POLY'/'NURBS'), place "
    "points via spline.bezier_points.add(n) and set each point's co, "
    "handle_left_type/handle_right_type='AUTO'. For pipes/tubes set "
    "curve.bevel_depth (radius) and curve.bevel_resolution, and "
    "curve.use_fill_caps=True for closed ends. When a Target object is given, "
    "trace the wires/pipes around or between the Target's points (use its "
    "bounding box or vertex positions as routing waypoints). Link every curve "
    "object with bpy.context.scene.collection.objects.link(obj). "
    "CRITICAL: Use ONLY ng.interface.new_socket(...) for Geometry Nodes, never "
    "ng.inputs.new()/ng.outputs.new(). Use bpy.context.temp_override() for "
    "context. All bpy operations at the top level - no function wrapper, no "
    "__main__ guard. Do NOT use viewport/UI operators. Only data-API. "
    "Do NOT delete existing objects. Return ONLY the Python code."
)


class Qwen4NodeCurveArchitect(Qwen4Node):
    """Non-blocking LLM node generating curve splines and pipes.

    Sends the prompt to the local LLM with a curve-specialised system prompt
    (``bpy.data.curves.new(type='CURVE')``, BEZIER splines, ``bevel_depth`` /
    ``bevel_resolution`` pipes routed around a Target object) and emits the
    generated bpy script on the ``Code`` output via the shared transfer
    datablock.
    """
    bl_idname = "Qwen4NodeCurveArchitect"
    bl_label = "Curve & Pipe Architect"
    bl_width_default = 320
    bl_icon = 'CURVE_DATA'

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
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_node_body(self, context, layout):
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an ``AsyncLLMTask`` for the curve code."""
        prompt = _get_socket_value(self.inputs.get("Prompt")) or ""
        target = _resolve_object(self, "Target")
        yield from _llm_builder_async_run(
            self, _CURVE_SYSTEM_PROMPT, prompt, "", target)

    def execute(self):
        run_async_generator_sync(self.async_run())

# ---------------------------------------------------------------------------
# Sci-Fi Greeble & Panels
# ---------------------------------------------------------------------------


class Qwen4NodeGreebleDetailer(Qwen4Node):
    """Add technical sci-fi panel greeble to a mesh via Geometry Nodes.

    Builds a Geometry Nodes modifier that subdivides the faces, selects random
    polygons with a Boolean ``Random Value`` node and extrudes them
    (``Extrude Mesh``, ``individual=True``) in two levels, producing layered
    panel/vent detail. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeGreebleDetailer"
    bl_label = "Sci-Fi Greeble & Panels"
    bl_width_default = 320
    bl_icon = 'MOD_EXPLODE'

    subdiv_level: bpy.props.IntProperty(
        name="Subdiv Level",
        description="Face subdivision level before extruding",
        default=2,
        min=1,
        max=3,
    )
    extrude_height: bpy.props.FloatProperty(
        name="Extrude Height",
        description="Extrusion depth of the greeble panels",
        default=0.03,
        min=0.005,
        max=0.5,
    )
    seed: bpy.props.IntProperty(
        name="Seed",
        description="Random seed for the panel selection",
        default=7,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 320
        self.use_custom_color = True
        self.color = (0.32, 0.20, 0.42)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "subdiv_level", text="Subdiv")
        layout.prop(self, "extrude_height", text="Extrude")
        layout.prop(self, "seed", text="Seed")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        try:
            self._apply_greeble(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] GreebleDetailer error: {e}")
        _set_output(self, "Target", target)

    def _apply_greeble(self, target):
        """Replace any previous greeble modifier with a fresh one."""
        for mod in list(target.modifiers):
            if mod.name.startswith("Qwen4_Greeble"):
                target.modifiers.remove(mod)
        ng = self._build_greeble_tree(target)
        mod = target.modifiers.new(name="Qwen4_Greeble", type='NODES')
        mod.node_group = ng

    def _build_greeble_tree(self, target):
        """Create the Geometry Nodes group: subdivide -> extrude x2 levels."""
        ng_name = f"Qwen4_Greeble_{target.name}"
        existing = bpy.data.node_groups.get(ng_name)
        if existing is not None:
            bpy.data.node_groups.remove(existing)
        ng = bpy.data.node_groups.new(name=ng_name, type='GeometryNodeTree')
        ng.interface.new_socket(name='Geometry', in_out='INPUT',
                                socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name='Geometry', in_out='OUTPUT',
                                socket_type='NodeSocketGeometry')

        gi = ng.nodes.new('NodeGroupInput')
        go = ng.nodes.new('NodeGroupOutput')
        sub = ng.nodes.new('GeometryNodeSubdivideMesh')
        sub.inputs['Level'].default_value = self.subdiv_level

        # Level 1: random panels extruded outward.
        rv1 = ng.nodes.new('FunctionNodeRandomValue')
        rv1.data_type = 'BOOLEAN'
        rv1.inputs['Seed'].default_value = self.seed
        rv1.inputs['Probability'].default_value = 0.5
        ex1 = self._make_extrude(ng)

        # Level 2: a second, sparser pass adds finer detail on top.
        rv2 = ng.nodes.new('FunctionNodeRandomValue')
        rv2.data_type = 'BOOLEAN'
        rv2.inputs['Seed'].default_value = self.seed + 1
        rv2.inputs['Probability'].default_value = 0.3
        ex2 = self._make_extrude(ng)

        links = ng.links
        links.new(gi.outputs['Geometry'], sub.inputs['Mesh'])
        links.new(sub.outputs['Mesh'], ex1.inputs['Mesh'])
        links.new(_enabled_socket(rv1.outputs, 'Value'),
                  ex1.inputs['Selection'])
        links.new(ex1.outputs['Mesh'], ex2.inputs['Mesh'])
        links.new(_enabled_socket(rv2.outputs, 'Value'),
                  ex2.inputs['Selection'])
        links.new(ex2.outputs['Mesh'], go.inputs['Geometry'])
        return ng

    def _make_extrude(self, ng):
        """Create one face-extrude node configured for individual panels."""
        ex = ng.nodes.new('GeometryNodeExtrudeMesh')
        ex.mode = 'FACES'
        ex.inputs['Individual'].default_value = True
        ex.inputs['Offset Scale'].default_value = self.extrude_height
        return ex
# ---------------------------------------------------------------------------
# Symmetry & Mirror Weld
# ---------------------------------------------------------------------------


class Qwen4NodeSymmetryMirror(Qwen4Node):
    """Mirror an object across an axis with optional bisect cut and weld.

    Adds a MIRROR modifier (``use_clip=True``); when *bisect_cut* is set the
    mirror bisects the geometry on the chosen axis so half-meshes join
    cleanly. When *apply_mod* is set the modifier is baked into the mesh and
    the normals are recalculated. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeSymmetryMirror"
    bl_label = "Symmetry & Mirror Weld"
    bl_width_default = 280
    bl_icon = 'MOD_MIRROR'

    axis: bpy.props.EnumProperty(
        name="Axis",
        description="Mirror axis",
        items=[
            ('X', "Axis X", "Mirror across the X axis"),
            ('Y', "Axis Y", "Mirror across the Y axis"),
            ('Z', "Axis Z", "Mirror across the Z axis"),
        ],
        default='X',
    )
    bisect_cut: bpy.props.BoolProperty(
        name="Обрезать половину (Bisect)",
        description="Bisect the geometry on the mirror axis",
        default=True,
    )
    apply_mod: bpy.props.BoolProperty(
        name="Применить модификатор",
        description="Apply the mirror modifier and recalculate normals",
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
        layout.prop(self, "axis", text="")
        layout.prop(self, "bisect_cut", text="")
        layout.prop(self, "apply_mod", text="")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        try:
            self._mirror(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] SymmetryMirror error: {e}")
        _set_output(self, "Target", target)

    def _mirror(self, target):
        """Add the mirror modifier and optionally apply + recalc normals."""
        for mod in list(target.modifiers):
            if mod.name.startswith("Qwen4_Mirror"):
                target.modifiers.remove(mod)
        mod = target.modifiers.new(name="Qwen4_Mirror", type='MIRROR')
        mod.use_clip = True
        if self.bisect_cut:
            axis_index = ('X', 'Y', 'Z').index(self.axis)
            mod.use_bisect_axis[axis_index] = True
        if self.apply_mod:
            self._apply_modifier(target, mod.name)
            self._recalc_normals(target)

    def _apply_modifier(self, obj, mod_name):
        """Bake *mod_name* into *obj* using a context override."""
        _make_active(obj)
        with _override_context(obj):
            bpy.ops.object.modifier_apply(modifier=mod_name)

    def _recalc_normals(self, obj):
        """Recalculate normals outside (Blender 5.1: no use_auto_smooth)."""
        obj.data.validate(verbose=False)
        _make_active(obj)
        with _override_context(obj):
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.normals_make_consistent(inside=False)
            bpy.ops.object.mode_set(mode='OBJECT')
# ---------------------------------------------------------------------------
# Voxel Remesh & Smooth
# ---------------------------------------------------------------------------


class Qwen4NodeVoxelRemesh(Qwen4Node):
    """Rebuild a mesh with an even voxel topology and optional smoothing.

    Sets ``remesh_voxel_size`` and runs the voxel remesh operator, then (when
    *smooth_iterations* > 0) applies a SMOOTH modifier and enables smooth
    shading. Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeVoxelRemesh"
    bl_label = "Voxel Remesh & Smooth"
    bl_width_default = 280
    bl_icon = 'MOD_REMESH'

    voxel_size: bpy.props.FloatProperty(
        name="Voxel Size",
        description="Voxel edge length for the remesh",
        default=0.02,
        min=0.005,
        max=0.5,
    )
    smooth_iterations: bpy.props.IntProperty(
        name="Smooth Iterations",
        description="Smooth modifier iterations (0 disables smoothing)",
        default=4,
        min=0,
        max=20,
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
        layout.prop(self, "voxel_size", text="Voxel")
        layout.prop(self, "smooth_iterations", text="Smooth")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        try:
            self._remesh(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] VoxelRemesh error: {e}")
        _set_output(self, "Target", target)

    def _remesh(self, target):
        """Run the voxel remesh, then optionally smooth + shade smooth."""
        target.data.remesh_voxel_size = self.voxel_size
        _make_active(target)
        with _override_context(target):
            bpy.ops.object.voxel_remesh()
        if self.smooth_iterations > 0:
            self._smooth(target)

    def _smooth(self, target):
        """Apply a SMOOTH modifier and enable smooth shading."""
        for mod in list(target.modifiers):
            if mod.name.startswith("Qwen4_Smooth"):
                target.modifiers.remove(mod)
        mod = target.modifiers.new(name="Qwen4_Smooth", type='SMOOTH')
        mod.iterations = self.smooth_iterations
        mod.factor = 1.0
        _make_active(target)
        with _override_context(target):
            bpy.ops.object.modifier_apply(modifier=mod.name)
            bpy.ops.object.shade_smooth()
# ---------------------------------------------------------------------------
# Multi-Mat to 1 Atlas Baker
# ---------------------------------------------------------------------------


class Qwen4NodeMultiMatBaker(Qwen4Node):
    """Bake all of an object's materials into a single diffuse atlas.

    Creates an ``AtlasUV`` layer (smart-projected + island-scaled), adds a
    temporary Image Texture node to every material, bakes the combined
    DIFFUSE colour map with Cycles (GPU) into a PNG under *bake_dir*, then
    restores the original render settings and removes the temporary nodes.
    Pure bpy work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeMultiMatBaker"
    bl_label = "Multi-Mat to 1 Atlas Baker"
    bl_width_default = 280
    bl_icon = 'RENDER_RESULT'

    bake_dir: bpy.props.StringProperty(
        name="Bake Directory",
        description="Directory for the baked atlas PNG",
        default="//baked_atlas",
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

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None or target.type != 'MESH':
            _set_output(self, "Target", None)
            return
        try:
            self._bake_atlas(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] MultiMatBaker error: {e}")
        _set_output(self, "Target", target)

    def _bake_atlas(self, target):
        """UV-unwrap, bake the diffuse atlas, restore render settings."""
        scene = bpy.context.scene
        res = int(self.resolution)
        old_engine = scene.render.engine
        old_device = getattr(scene.cycles, 'device', 'CPU')
        old_samples = getattr(scene.cycles, 'samples', 128)

        created = []
        try:
            self._prepare_uv(target)
            image = bpy.data.images.new(
                name=f"{target.name}_Atlas", width=res, height=res,
                alpha=False,
            )
            created = self._setup_bake_nodes(target, image)

            scene.render.engine = 'CYCLES'
            scene.cycles.samples = 32
            self._enable_gpu(scene)

            bake_path = bpy.path.abspath(self.bake_dir)
            os.makedirs(bake_path, exist_ok=True)
            _make_active(target)
            with _override_context(target):
                bpy.ops.object.bake(
                    type='DIFFUSE', pass_filter={'COLOR'},
                    use_selected_to_active=False, margin=4, use_clear=True,
                )
            filepath = os.path.join(bake_path, f"{target.name}_atlas.png")
            image.filepath_raw = filepath
            image.file_format = 'PNG'
            image.save()
            print(f"[Qwen4] MultiMatBaker: baked atlas -> {filepath}")
        finally:
            self._cleanup_bake_nodes(created)
            scene.render.engine = old_engine
            scene.cycles.device = old_device
            scene.cycles.samples = old_samples
    def _prepare_uv(self, target):
        """Create/activate AtlasUV and smart-project it with even islands."""
        mesh = target.data
        uv = mesh.uv_layers.get("AtlasUV")
        if uv is None:
            uv = mesh.uv_layers.new(name="AtlasUV")
        mesh.uv_layers.active = uv
        _make_active(target)
        with _override_context(target):
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.uv.smart_project(angle_limit=1.15192, island_margin=0.02)
            bpy.ops.uv.average_islands_scale()
            bpy.ops.object.mode_set(mode='OBJECT')

    def _setup_bake_nodes(self, target, image):
        """Add a temporary active Image Texture node to every material."""
        if not target.data.materials:
            mat = bpy.data.materials.new(name=f"{target.name}_BakeMat")
            target.data.materials.append(mat)
        created = []
        for mat in target.data.materials:
            if mat is None:
                continue
            # Blender 5.1: materials expose a node tree by default; the
            # deprecated ``use_nodes`` toggle is no longer read or set.
            nt = mat.node_tree
            if nt is None:
                continue
            img_node = nt.nodes.new(type='ShaderNodeTexImage')
            img_node.image = image
            img_node.location = (-600, -300)
            nt.nodes.active = img_node
            img_node.select = True
            created.append((nt, img_node))
        return created

    def _cleanup_bake_nodes(self, created):
        """Remove the temporary bake-target nodes created earlier."""
        for nt, img_node in created:
            try:
                nt.nodes.remove(img_node)
            except Exception:  # noqa: BLE001, S110
                pass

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
                    print(f"[Qwen4] MultiMatBaker: using GPU ({device_type})")
                    return True
            print("[Qwen4] MultiMatBaker: no GPU found, using CPU")
            return False
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] MultiMatBaker: GPU setup failed: {e}")
            return False
# ---------------------------------------------------------------------------
# Collection & Prefab Group
# ---------------------------------------------------------------------------


class Qwen4NodeSceneOrganizer(Qwen4Node):
    """Group an asset (and its UCX collision) into a dedicated collection.

    Moves the target and any ``UCX_<name>`` collision mesh into a new
    collection, and optionally parents them to an Empty placed at the base of
    the asset so the whole prefab can be transformed as one unit. Pure bpy
    work, so it runs synchronously.
    """
    bl_idname = "Qwen4NodeSceneOrganizer"
    bl_label = "Collection & Prefab Group"
    bl_width_default = 280
    bl_icon = 'OUTLINER_COLLECTION'

    collection_name: bpy.props.StringProperty(
        name="Коллекция",
        description="Name of the collection to group the asset into",
        default="Qwen4_Asset_Group",
        subtype='NONE',
    )
    create_parent_empty: bpy.props.BoolProperty(
        name="Создать Empty-родителя",
        description="Parent the asset to an Empty at its base",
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
        layout.prop(self, "collection_name", text="")
        layout.prop(self, "create_parent_empty", text="")

    def execute(self):
        target = _resolve_object(self, "Target")
        if target is None:
            _set_output(self, "Target", None)
            return
        try:
            self._organize(target)
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] SceneOrganizer error: {e}")
        _set_output(self, "Target", target)

    def _organize(self, target):
        """Move the asset into its collection and optionally parent it."""
        scene = bpy.context.scene
        col = bpy.data.collections.get(self.collection_name)
        if col is None:
            col = bpy.data.collections.new(name=self.collection_name)
            scene.collection.children.link(col)
        objects = self._collect_asset_objects(target)
        for ob in objects:
            self._move_to_collection(ob, col)
        if self.create_parent_empty:
            empty = self._create_base_empty(target)
            for ob in objects:
                ob.parent = empty
                ob.matrix_parent_inverse = empty.matrix_world.inverted()

    def _collect_asset_objects(self, target):
        """Return the target plus any UCX_<name> collision meshes."""
        objects = [target]
        prefix = f"UCX_{target.name}"
        for ob in bpy.data.objects:
            if ob.name.startswith(prefix) and ob != target:
                objects.append(ob)
        return objects

    def _move_to_collection(self, ob, col):
        """Link *ob* into *col* and unlink it from every other collection."""
        if col.objects.get(ob.name) is None:
            col.objects.link(ob)
        for other in list(ob.users_collection):
            if other != col:
                other.objects.unlink(ob)

    def _create_base_empty(self, target):
        """Create an Empty at the bottom-centre of the target's bounds."""
        bbox = [target.matrix_world @ Vector(c) for c in target.bound_box]
        min_z = min(v.z for v in bbox)
        cx = sum(v.x for v in bbox) / len(bbox)
        cy = sum(v.y for v in bbox) / len(bbox)
        empty = bpy.data.objects.new(f"Qwen4_Prefab_{target.name}", None)
        bpy.context.scene.collection.objects.link(empty)
        empty.location = (cx, cy, min_z)
        empty.empty_display_type = 'PLAIN_AXES'
        empty.empty_display_size = 0.5
        bpy.context.view_layer.update()
        return empty

# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeCurveArchitect,
    Qwen4NodeGreebleDetailer,
    Qwen4NodeSymmetryMirror,
    Qwen4NodeVoxelRemesh,
    Qwen4NodeMultiMatBaker,
    Qwen4NodeSceneOrganizer,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)