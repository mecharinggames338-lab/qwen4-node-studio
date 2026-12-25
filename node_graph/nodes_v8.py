# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — v8.0 Motion & Mantaflow VFX Suite nodes.

Nodes:
  Qwen4NodeMoGraphEffector — Geometry Nodes motion-graphics rig: a grid of
                             instances scaled / offset in Z by distance to an
                             effector empty (waves, ripples, arrays).
  Qwen4NodeMantaflowSim    — Mantaflow fluid setup: dense smoke, fire &
                             explosion or liquid splash, with an auto-baked
                             domain and a volumetric material.

Blender 5.1 API notes (discovered by probing the live build):
  * Geometry Nodes sockets are created with ``ng.interface.new_socket``
    (``ng.inputs.new`` / ``ng.outputs.new`` are removed).
  * The ``FLUID`` modifier exposes ``flow_settings`` / ``domain_settings``
    sub-structs (there is no ``.flow`` / ``.domain`` attribute).
  * ``flow_settings.flow_type`` items are SMOKE / BOTH / FIRE / LIQUID and
    ``flow_behavior`` items are INFLOW / OUTFLOW / GEOMETRY.
  * ``domain_settings.domain_type`` is GAS / LIQUID; ``cache_data_format``
    is UNI / OPENVDB / RAW; ``cache_type`` is REPLAY / MODULAR / ALL.
  * ``ShaderNodeMapRange`` uses ``interpolation_type`` (LINEAR / STEPPED /
    SMOOTHSTEP / SMOOTHERSTEP), not ``interpolation``.
  * ``ShaderNodeVolumePrincipled`` inputs include Density (index 2) and
    Blackbody Intensity (index 8); its Volume output links to the material
    output's Volume input.
"""

import tempfile

import bpy

from .node_base import Qwen4Node
from .nodes_extended import _get_socket_value, _set_output
from .sockets import SOCKET_TYPES

# Green header colour shared by both v8 nodes (RGBA).
_V8_GREEN = (0.18, 0.36, 0.28)

MOGRAPH_EMPTY_NAME = "Qwen4_MoGraph_Effector"
MOGRAPH_INSTANCE_NAME = "Qwen4_MoGraph_Instance"
MANTA_DOMAIN_NAME = "Qwen4_Mantaflow_Domain"
MANTA_EMITTER_NAME = "Qwen4_Mantaflow_Emitter"
MANTA_DOMAIN_MAT = "Qwen4_Mantaflow_Volume"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _new_node(tree, node_type, location=(0, 0)):
    """Create a node in ``tree`` and place it at ``location``."""
    node = tree.nodes.new(node_type)
    node.location = location
    return node


def _find_or_create_empty(name, location=(0.0, 0.0, 0.0)):
    """Return the empty named ``name`` (creating it if missing)."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        obj = bpy.data.objects.new(name, None)
        obj.empty_display_type = 'SPHERE'
        obj.empty_display_size = 0.5
        bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    return obj


def _find_or_create_cube(name, size=1.0, location=(0.0, 0.0, 0.0)):
    """Return the cube object named ``name`` (creating it if missing)."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        bpy.ops.mesh.primitive_cube_add(size=size, location=location)
        obj = bpy.context.active_object
        obj.name = name
        obj.data.name = name
    return obj


def _bevel_object(obj, width=0.06, segments=2):
    """Add a small bevel modifier to ``obj`` (idempotent)."""
    if obj.type != 'MESH':
        return
    if any(m.type == 'BEVEL' for m in obj.modifiers):
        return
    mod = obj.modifiers.new(name="Bevel", type='BEVEL')
    mod.width = width
    mod.segments = segments
    mod.limit_method = 'ANGLE'


def _clear_object_modifiers(obj, mod_type):
    """Remove every modifier of ``mod_type`` from ``obj``."""
    for mod in list(obj.modifiers):
        if mod.type == mod_type:
            obj.modifiers.remove(mod)


def _get_or_create_node_group(name):
    """Return a GeometryNodeTree named ``name`` (reusing if present).

    Blender 5.1 API: sockets are declared with ``interface.new_socket``.
    """
    ng = bpy.data.node_groups.get(name)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    ng.interface.new_socket(name="Geometry", in_out='INPUT',
                            socket_type='NodeSocketGeometry')
    ng.interface.new_socket(name="Geometry", in_out='OUTPUT',
                            socket_type='NodeSocketGeometry')
    return ng


def _volume_material(fire=False):
    """Return a volumetric material with a Principled Volume shader.

    ``Density`` is set to 5.0; for fire the ``Blackbody Intensity`` is 1.0 so
    the volume emits light.  The material is reused across runs.
    """
    mat = bpy.data.materials.get(MANTA_DOMAIN_MAT)
    if mat is None:
        mat = bpy.data.materials.new(MANTA_DOMAIN_MAT)
    mat.use_nodes = True
    tree = mat.node_tree
    if tree is None:
        return mat
    tree.nodes.clear()
    out = _new_node(tree, 'ShaderNodeOutputMaterial', (300, 0))
    vol = _new_node(tree, 'ShaderNodeVolumePrincipled', (0, 0))
    # VolumePrincipled inputs: 2 = Density, 8 = Blackbody Intensity.
    vol.inputs['Density'].default_value = 5.0
    if fire:
        vol.inputs['Blackbody Intensity'].default_value = 1.0
    tree.links.new(vol.outputs['Volume'], out.inputs['Volume'])
    return mat


# ---------------------------------------------------------------------------
# Qwen4NodeMoGraphEffector
# ---------------------------------------------------------------------------


class Qwen4NodeMoGraphEffector(Qwen4Node):
    """Motion-graphics effector: grid of instances scaled and offset in Z by
    distance to an effector empty (waves / arrays)."""

    bl_idname = "Qwen4NodeMoGraphEffector"
    bl_label = "MoGraph Field Effector"
    bl_icon = 'MOD_ARRAY'
    bl_width_default = 300

    grid_x: bpy.props.IntProperty(
        name="Count X", min=2, max=40, default=10,
        description="Number of grid columns (instances along X).")
    grid_y: bpy.props.IntProperty(
        name="Count Y", min=2, max=40, default=10,
        description="Number of grid rows (instances along Y).")
    spacing: bpy.props.FloatProperty(
        name="Spacing", min=0.1, max=10.0, default=0.6,
        description="Distance between neighbouring instances.")
    falloff_radius: bpy.props.FloatProperty(
        name="Effector Radius", min=0.2, max=20.0, default=2.5,
        description="Radius of the effector falloff (smooth 1 -> 0).")
    push_z: bpy.props.FloatProperty(
        name="Push Z", min=-10.0, max=10.0, default=1.2,
        description="Maximum Z displacement at the effector centre.")

    def init(self, context):
        # Green header colour for the v8 Motion & Mantaflow suite.
        self.use_custom_color = True
        self.color = _V8_GREEN
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "grid_x")
        layout.prop(self, "grid_y")
        layout.prop(self, "spacing")
        layout.prop(self, "falloff_radius")
        layout.prop(self, "push_z")

    def _resolve_target(self):
        """Return the object whose instances are scattered on the grid."""
        value = _get_socket_value(self.inputs.get("Target"))
        if isinstance(value, bpy.types.Object):
            return value
        # No target connected -> create a neat bevelled cube as the instance.
        obj = _find_or_create_cube(MOGRAPH_INSTANCE_NAME, size=0.5)
        _bevel_object(obj, width=0.05, segments=2)
        return obj

    def _build_node_group(self, effector, instance_obj):
        """Build (or rebuild) the Geometry Nodes rig and return its node group."""
        ng = _get_or_create_node_group("Qwen4_MoGraph_Effector_Nodes")
        # Rebuild the node tree from scratch so property edits take effect.
        ng.nodes.clear()

        gx = max(2, int(self.grid_x))
        gy = max(2, int(self.grid_y))
        spacing = float(self.spacing)
        radius = max(0.2, float(self.falloff_radius))
        push_z = float(self.push_z)

        # Grid size spans the whole array.
        size_x = spacing * (gx - 1)
        size_y = spacing * (gy - 1)

        grid = _new_node(ng, 'GeometryNodeMeshGrid', (-900, 0))
        grid.inputs['Size X'].default_value = size_x
        grid.inputs['Size Y'].default_value = size_y
        grid.inputs['Vertices X'].default_value = gx
        grid.inputs['Vertices Y'].default_value = gy

        to_points = _new_node(ng, 'GeometryNodeMeshToPoints', (-680, 0))
        to_points.mode = 'VERTICES'
        ng.links.new(grid.outputs['Mesh'], to_points.inputs['Mesh'])

        obj_info = _new_node(ng, 'GeometryNodeObjectInfo', (-680, -260))
        obj_info.transform_space = 'RELATIVE'
        obj_info.inputs['Object'].default_value = effector
        obj_info.inputs['As Instance'].default_value = False

        position = _new_node(ng, 'GeometryNodeInputPosition', (-900, -420))

        distance = _new_node(ng, 'ShaderNodeVectorMath', (-460, -260))
        distance.operation = 'DISTANCE'
        ng.links.new(position.outputs['Position'], distance.inputs[0])
        ng.links.new(obj_info.outputs['Location'], distance.inputs[1])

        map_range = _new_node(ng, 'ShaderNodeMapRange', (-260, -260))
        map_range.data_type = 'FLOAT'
        map_range.interpolation_type = 'SMOOTHERSTEP'
        map_range.clamp = True
        map_range.inputs['From Min'].default_value = 0.0
        map_range.inputs['From Max'].default_value = radius
        map_range.inputs['To Min'].default_value = 1.0
        map_range.inputs['To Max'].default_value = 0.0
        ng.links.new(distance.outputs['Value'], map_range.inputs['Value'])

        # Instance the target object on the grid points.
        info_obj = _new_node(ng, 'GeometryNodeObjectInfo', (-460, 120))
        info_obj.transform_space = 'ORIGINAL'
        info_obj.inputs['Object'].default_value = instance_obj
        info_obj.inputs['As Instance'].default_value = True

        instance_on_points = _new_node(ng, 'GeometryNodeInstanceOnPoints', (-240, 0))
        ng.links.new(to_points.outputs['Points'], instance_on_points.inputs['Points'])
        ng.links.new(info_obj.outputs['Geometry'], instance_on_points.inputs['Instance'])

        # Scale = map_range (1 at centre -> 0 at radius edge).
        scale_vec = _new_node(ng, 'ShaderNodeCombineXYZ', (-40, -160))
        ng.links.new(map_range.outputs['Result'], scale_vec.inputs['X'])
        ng.links.new(map_range.outputs['Result'], scale_vec.inputs['Y'])
        scale_vec.inputs['Z'].default_value = 1.0
        ng.links.new(scale_vec.outputs['Vector'], instance_on_points.inputs['Scale'])

        # Translate instances in Z by push_z * map_range.
        push_math = _new_node(ng, 'ShaderNodeMath', (-40, -360))
        push_math.operation = 'MULTIPLY'
        push_math.inputs[1].default_value = push_z
        ng.links.new(map_range.outputs['Result'], push_math.inputs[0])

        push_vec = _new_node(ng, 'ShaderNodeCombineXYZ', (160, -360))
        push_vec.inputs['X'].default_value = 0.0
        push_vec.inputs['Y'].default_value = 0.0
        ng.links.new(push_math.outputs['Value'], push_vec.inputs['Z'])

        translate = _new_node(ng, 'GeometryNodeTranslateInstances', (200, 0))
        translate.inputs['Local Space'].default_value = False
        ng.links.new(instance_on_points.outputs['Instances'], translate.inputs['Instances'])
        ng.links.new(push_vec.outputs['Vector'], translate.inputs['Translation'])

        # Realise so the result is a normal mesh object.
        realize = _new_node(ng, 'GeometryNodeRealizeInstances', (440, 0))
        ng.links.new(translate.outputs['Instances'], realize.inputs['Geometry'])

        group_out = _new_node(ng, 'NodeGroupOutput', (660, 0))
        ng.links.new(realize.outputs['Geometry'], group_out.inputs['Geometry'])

        return ng

    def execute(self):
        instance_obj = self._resolve_target()

        effector = _find_or_create_empty(
            MOGRAPH_EMPTY_NAME,
            location=(instance_obj.location.x, instance_obj.location.y,
                      instance_obj.location.z + 0.5))

        ng = self._build_node_group(effector, instance_obj)

        # Attach the Geometry Nodes modifier to the matrix (target) object.
        value = _get_socket_value(self.inputs.get("Target"))
        matrix_obj = value if isinstance(value, bpy.types.Object) else instance_obj
        _clear_object_modifiers(matrix_obj, 'NODES')
        mod = matrix_obj.modifiers.new(name="MoGraph Effector", type='NODES')
        mod.node_group = ng

        _set_output(self, "Target", matrix_obj)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Qwen4NodeMantaflowSim
# ---------------------------------------------------------------------------


class Qwen4NodeMantaflowSim(Qwen4Node):
    """Mantaflow fluid simulation: dense smoke, fire & explosion or liquid
    splash, with an auto-baked domain and a volumetric material."""

    bl_idname = "Qwen4NodeMantaflowSim"
    bl_label = "Mantaflow Fluid & Smoke"
    bl_icon = 'MOD_FLUIDSIM'
    bl_width_default = 300

    sim_preset: bpy.props.EnumProperty(
        name="Preset",
        items=[
            ('SMOKE', "Dense Smoke", "Thick rising smoke (gas domain).", '', 0),
            ('FIRE', "Fire & Explosion", "Emissive fire with blackbody glow.", '', 1),
            ('LIQUID', "Liquid Splash", "Water-like liquid with a mesh surface.", '', 2),
        ],
        default='SMOKE',
        description="What kind of fluid to simulate.",
    )
    resolution: bpy.props.IntProperty(
        name="Domain Res", min=24, max=192, default=48,
        description="Voxel resolution of the simulation domain.")
    target_frame: bpy.props.IntProperty(
        name="Simulate to Frame", min=5, max=250, default=25,
        description="Bake the timeline from frame 1 up to this frame.")

    def init(self, context):
        # Green header colour for the v8 Motion & Mantaflow suite.
        self.use_custom_color = True
        self.color = _V8_GREEN
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "sim_preset")
        layout.prop(self, "resolution")
        layout.prop(self, "target_frame")

    def _resolve_emitter(self):
        """Return the emitter object, creating a small cube if none given."""
        value = _get_socket_value(self.inputs.get("Target"))
        if isinstance(value, bpy.types.Object):
            return value
        return _find_or_create_cube(MANTA_EMITTER_NAME, size=0.6)

    def _setup_flow(self, emitter):
        """Configure ``emitter`` as a Mantaflow inflow source."""
        _clear_object_modifiers(emitter, 'FLUID')
        mod = emitter.modifiers.new(name="Mantaflow Flow", type='FLUID')
        mod.fluid_type = 'FLOW'
        flow = mod.flow_settings
        flow.flow_type = self.sim_preset
        # Liquids use a solid geometry source; gases use an inflow.
        flow.flow_behavior = 'GEOMETRY' if self.sim_preset == 'LIQUID' else 'INFLOW'
        if self.sim_preset == 'FIRE':
            flow.fuel_amount = 1.5
            flow.temperature = 2.0
        return mod

    def _build_domain(self, emitter):
        """Create / reuse the domain cube around ``emitter`` and configure it."""
        loc = emitter.location
        size = max(emitter.dimensions.x, emitter.dimensions.y,
                   emitter.dimensions.z, 0.5)
        domain_size = size * 3.0 + 1.0

        domain = bpy.data.objects.get(MANTA_DOMAIN_NAME)
        if domain is None:
            bpy.ops.mesh.primitive_cube_add(size=domain_size, location=loc)
            domain = bpy.context.active_object
            domain.name = MANTA_DOMAIN_NAME
            domain.data.name = MANTA_DOMAIN_NAME
        else:
            domain.location = loc
            domain.scale = (domain_size / max(size, 0.001),) * 3

        is_liquid = self.sim_preset == 'LIQUID'
        _clear_object_modifiers(domain, 'FLUID')
        mod = domain.modifiers.new(name="Mantaflow Domain", type='FLUID')
        mod.fluid_type = 'DOMAIN'
        dom = mod.domain_settings
        dom.domain_type = 'LIQUID' if is_liquid else 'GAS'
        dom.resolution_max = int(self.resolution)
        dom.cache_type = 'ALL'
        dom.cache_data_format = 'UNI'
        dom.cache_frame_start = 1
        dom.cache_frame_end = int(self.target_frame)
        dom.cache_directory = tempfile.gettempdir()
        if is_liquid:
            dom.use_mesh = True
        else:
            # Gas: assign a volumetric material so it is visible in the viewport.
            fire = self.sim_preset == 'FIRE'
            mat = _volume_material(fire=fire)
            domain.data.materials.clear()
            domain.data.materials.append(mat)
        return domain

    def _bake_timeline(self):
        """Step the scene frame-by-frame so Mantaflow bakes and shows up."""
        scene = bpy.context.scene
        end = int(self.target_frame)
        start = int(scene.frame_start)
        for frame in range(start, end + 1):
            scene.frame_set(frame)
        # Leave the playhead on the last baked frame for immediate feedback.
        scene.frame_set(end)

    def execute(self):
        emitter = self._resolve_emitter()
        self._setup_flow(emitter)
        domain = self._build_domain(emitter)
        self._bake_timeline()
        _set_output(self, "Target", domain)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeMoGraphEffector,
    Qwen4NodeMantaflowSim,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)