# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Builder / execution nodes.

Nodes:
  Qwen4NodeExecCode   — executes generated Python with auto-fix retry (×3)
  Qwen4NodeGameDevPrep— Smart UV, normals, Color ID, UCX_ collision
"""

import traceback

import bmesh
import bpy

from .sockets import SOCKET_TYPES

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_socket_value(socket):
    """Read effective value: linked output first, else own default."""
    if socket is None:
        return ""
    if socket.links:
        return socket.links[0].from_socket.default_value
    return socket.default_value


def _set_output(node, name, value):
    """Write a string value into an output socket."""
    sock = node.outputs.get(name)
    if sock is not None:
        sock.default_value = value


# ---------------------------------------------------------------------------
# ExecCode node
# ---------------------------------------------------------------------------

class Qwen4NodeExecCode(bpy.types.Node):
    """Executes received Python code with auto-fix retry loop (max 3 attempts)."""
    bl_idname = "Qwen4NodeExecCode"
    bl_label = "Execute Code"
    bl_width_default = 300
    bl_icon = 'PLAY'

    max_retries: bpy.props.IntProperty(
        name="Max Retries",
        default=3,
        min=1,
        max=10,
    )
    save_to_text: bpy.props.BoolProperty(
        name="Save to Text Editor",
        default=True,
    )
    last_error: bpy.props.StringProperty(
        name="Last Error",
        default="",
        subtype='NONE',
    )
    attempts_used: bpy.props.IntProperty(
        name="Attempts Used",
        default=0,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["code"], "Code")
        self.outputs.new(SOCKET_TYPES["string"], "Result")
        self.outputs.new(SOCKET_TYPES["string"], "Log")

    def draw_buttons(self, context, layout):
        layout.prop(self, "max_retries", text="Retries")
        layout.prop(self, "save_to_text", text="Save to Text")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:200])
        if self.attempts_used > 0:
            layout.label(text=f"Attempts: {self.attempts_used}/{self.max_retries}")

    def _try_execute(self, code: str):
        """Attempt to execute code. Returns (success, error_message)."""
        namespace = {
            "bpy": bpy,
            "bmesh": bmesh,
            "__name__": "__qwen4_exec__",
        }
        try:
            exec(code, namespace)
            return True, ""
        except Exception:
            tb = traceback.format_exc()
            return False, tb

    def execute(self):
        code = _get_socket_value(self.inputs.get("Code"))
        self.last_error = ""
        self.attempts_used = 0

        if not code or code.startswith("# ERROR"):
            _set_output(self, "Result", "")
            _set_output(self, "Log", "No valid code to execute.")
            return

        # Save to text editor
        if self.save_to_text:
            text_name = "Qwen4 Generated"
            text_block = bpy.data.texts.get(text_name)
            if text_block is None:
                text_block = bpy.data.texts.new(text_name)
            text_block.clear()
            text_block.write(code)

        # Execute with retry
        success = False
        error_msg = ""
        for attempt in range(1, self.max_retries + 1):
            self.attempts_used = attempt
            success, error_msg = self._try_execute(code)
            if success:
                break
            # On retry, we could modify the code (e.g., append error context)
            # For now, just retry the same code
            print(f"[Qwen4] ExecCode attempt {attempt}/{self.max_retries} failed: {error_msg[:200]}")

        if success:
            _set_output(self, "Result", "SUCCESS")
            _set_output(self, "Log", f"Code executed successfully in {self.attempts_used} attempt(s).")
        else:
            self.last_error = error_msg[:500]
            _set_output(self, "Result", "FAILED")
            _set_output(self, "Log", error_msg)


# ---------------------------------------------------------------------------
# GameDevPrep node
# ---------------------------------------------------------------------------

class Qwen4NodeGameDevPrep(bpy.types.Node):
    """Game-dev preparation: Smart UV, normals, Color ID, UCX_ collision."""
    bl_idname = "Qwen4NodeGameDevPrep"
    bl_label = "GameDev Prep"
    bl_width_default = 300
    bl_icon = 'MOD_ARRAY'

    do_smart_uv: bpy.props.BoolProperty(name="Smart UV", default=True)
    do_normals: bpy.props.BoolProperty(name="Recalc Normals", default=True)
    do_color_id: bpy.props.BoolProperty(name="Color ID", default=True)
    do_collision: bpy.props.BoolProperty(name="UCX_ Collision", default=True)
    uv_island_margin: bpy.props.FloatProperty(
        name="UV Margin", default=0.02, min=0.0, max=1.0,
    )
    last_error: bpy.props.StringProperty(
        name="Last Error", default="", subtype='NONE',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.36, 0.28)
        self.inputs.new(SOCKET_TYPES["object"], "Object")
        self.outputs.new(SOCKET_TYPES["string"], "Result")

    def draw_buttons(self, context, layout):
        col = layout.column(align=True)
        col.prop(self, "do_smart_uv", text="Smart UV")
        col.prop(self, "do_normals", text="Recalc Normals")
        col.prop(self, "do_color_id", text="Color ID")
        col.prop(self, "do_collision", text="UCX Collision")
        if self.do_smart_uv:
            layout.prop(self, "uv_island_margin", text="UV Margin")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:200])

    def _smart_uv(self, obj):
        """Apply Smart UV Project."""
        bpy.context.view_layer.objects.active = obj
        with bpy.context.temp_override(
            object=obj, active_object=obj,
            selected_objects=[obj], selected_editable_objects=[obj],
        ):
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.uv.smart_project(
                island_margin=self.uv_island_margin,
                angle_limit=1.15192,
            )
            bpy.ops.object.mode_set(mode='OBJECT')

    def _recalc_normals(self, obj):
        """Recalculate normals outside. Blender 5.1: no use_auto_smooth."""
        mesh = obj.data
        mesh.validate(verbose=False)
        with bpy.context.temp_override(
            object=obj, active_object=obj,
            selected_objects=[obj], selected_editable_objects=[obj],
        ):
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.normals_make_consistent(inside=False)
            bpy.ops.object.mode_set(mode='OBJECT')
    def _apply_color_id(self, obj):
        """Assign a random Color ID via vertex colors."""
        import random
        mesh = obj.data
        for attr in list(mesh.color_attributes):
            if attr.name == "ColorID":
                mesh.color_attributes.remove(attr)
        color_attr = mesh.color_attributes.new(
            name="ColorID", type='BYTE_COLOR', domain='CORNER'
        )
        for polygon in mesh.polygons:
            r, g, b = random.random(), random.random(), random.random()
            for loop_idx in polygon.loop_indices:
                color_attr.data[loop_idx].color = (r, g, b, 1.0)

    def _create_collision(self, obj):
        """Create UCX_ collision mesh (Unreal Engine convention)."""
        collision_name = f"UCX_{obj.name}_00"
        existing = bpy.data.objects.get(collision_name)
        if existing:
            bpy.data.objects.remove(existing, do_unlink=True)

        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

        with bpy.context.temp_override(
            object=obj, active_object=obj,
            selected_objects=[obj], selected_editable_objects=[obj],
        ):
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.convex_hull()
            bpy.ops.object.mode_set(mode='OBJECT')

        bpy.ops.object.duplicate(linked=False)
        collision_obj = bpy.context.active_object
        collision_obj.name = collision_name
        collision_obj.data.name = collision_name
        collision_obj.hide_render = True
        collision_obj.display_type = 'WIRE'
        collision_obj.parent = obj

    def execute(self):
        self.last_error = ""
        results = []

        obj_socket = self.inputs.get("Object")
        target_obj = None
        if obj_socket and obj_socket.links:
            target_obj = obj_socket.links[0].from_socket.default_value
        if target_obj is None:
            target_obj = bpy.context.active_object

        if target_obj is None or target_obj.type != 'MESH':
            _set_output(self, "Result", "ERROR: No mesh object selected")
            return

        try:
            if self.do_smart_uv:
                self._smart_uv(target_obj)
                results.append("Smart UV applied")
            if self.do_normals:
                self._recalc_normals(target_obj)
                results.append("Normals recalculated")
            if self.do_color_id:
                self._apply_color_id(target_obj)
                results.append("Color ID assigned")
            if self.do_collision:
                self._create_collision(target_obj)
                results.append("UCX_ collision created")
            _set_output(self, "Result", "; ".join(results))
        except Exception as e:
            self.last_error = traceback.format_exc()[:500]
            _set_output(self, "Result", f"ERROR: {e}")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeExecCode,
    Qwen4NodeGameDevPrep,
)