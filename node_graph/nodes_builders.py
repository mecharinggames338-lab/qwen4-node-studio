# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Builder / execution nodes.

Nodes:
  Qwen4NodeExecCode   — executes generated Python with auto-fix retry (×3)
  Qwen4NodeGameDevPrep— Smart UV, normals, Color ID, UCX_ collision
"""

import ast
import traceback

import bmesh
import bpy

from .llm_client import (
    AsyncLLMTask,
    generate_code,
    last_error_line,
    resolve_code_reference,
    resolve_llm_endpoint,
    run_async_generator_sync,
    store_code_for_transfer,
    write_error_log,
)
from .node_base import Qwen4Node
from .node_status import capture_output
from .sockets import SOCKET_TYPES

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_socket_value(socket):
    """Read effective value: linked output first, else own default."""
    if socket is None:
        return ""
    if socket.links:
        from_socket = socket.links[0].from_socket
        # Virtual / data sockets lack default_value; guard against AttributeError.
        if hasattr(from_socket, "default_value"):
            return from_socket.default_value
        return ""
    if hasattr(socket, "default_value"):
        return socket.default_value
    return ""


def _set_output(node, name, value):
    """Write a string value into an output socket."""
    sock = node.outputs.get(name)
    # Guard: virtual / data sockets lack default_value; never crash on them.
    if sock is not None and hasattr(sock, "default_value"):
        sock.default_value = value
    # Mirror the value into the per-node live preview (text / image thumbnail).
    capture_output(node, name, value)


def _clean_code(code: str) -> str:
    """Extract Python code from an LLM response.

    Handles markdown code fences (```python ... ```). If fences are present,
    only the lines inside them are kept (text before/after is dropped).
    If no fences are present, the original text is returned with stray
    fence markers removed.
    """
    lines = code.split('\n')
    block_lines = []
    in_block = False
    found_block = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith('```'):
            found_block = True
            in_block = not in_block
            continue
        if in_block:
            block_lines.append(line)

    if found_block and block_lines:
        return '\n'.join(block_lines).strip()

    # No code fences — use everything except stray fence markers
    return '\n'.join(
        line for line in lines if not line.strip().startswith('```')
    ).strip()


def _contains_call_outside_defs(stmt):
    """True if *stmt* contains a Call outside function/class/lambda bodies."""
    stack = [stmt]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _analyze_code(code: str):
    """Parse *code* with ast.

    Returns (function_names, has_top_level_call) where function_names are
    top-level function definitions and has_top_level_call indicates whether
    the code invokes anything at the top level (including inside
    ``if __name__ == '__main__':`` guards).
    """
    try:
        parsed = ast.parse(code)
    except SyntaxError:
        # Cannot analyse — assume the code calls something at top level
        return [], True

    func_names = []
    has_call = False
    for stmt in parsed.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_names.append(stmt.name)
            continue
        if isinstance(stmt, ast.ClassDef):
            continue
        if _contains_call_outside_defs(stmt):
            has_call = True
    return func_names, has_call


# ---------------------------------------------------------------------------
# ExecCode node
# ---------------------------------------------------------------------------

def _build_fix_content(code: str, error_msg: str) -> str:
    """Build the LLM user-content for a self-correction (fix) request.

    Returns a plain string so it can be safely captured by the background
    thread (no bpy objects involved).
    """
    return (
        "The following Python script failed to execute in Blender.\n\n"
        f"```python\n{code}\n```\n\n"
        f"It raised this error:\n{error_msg}\n\n"
        "Fix the script so it runs without errors. "
        "Return ONLY the corrected Python code."
    )


_FIX_SYSTEM_PROMPT = (
    "You are a Blender 5.1 Python scripting expert. "
    "A script you generated failed to execute. "
    "Fix the error and return the COMPLETE corrected script. "
    "Use ONLY Blender 5.1 API. Do NOT use mesh.use_auto_smooth or "
    "mesh.calc_normals_split(). Use ng.interface.new_socket() for "
    "Geometry Nodes, never ng.inputs.new(). "
    "Use bpy.context.temp_override() for context. "
    "All bpy operations must run at the top level of the script. "
    "Return ONLY the Python code, no explanations."
)


class Qwen4NodeExecCode(Qwen4Node):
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

    def draw_node_body(self, context, layout):
        layout.prop(self, "max_retries", text="Retries")
        layout.prop(self, "save_to_text", text="Save to Text")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:200])
            box.label(text="Full traceback: Qwen4_Last_Error.log", icon='INFO')
        if self.attempts_used > 0:
            layout.label(text=f"Attempts: {self.attempts_used}/{self.max_retries}")

    def _try_execute(self, code: str):
        """Attempt to execute code. Returns (success, error_message)."""
        cleaned = _clean_code(code)
        if not cleaned:
            return False, "Empty code after cleaning"

        func_names, has_top_level_call = _analyze_code(cleaned)
        print(f"[Qwen4 ExecCode] AST analysis: functions={func_names}, "
              f"top-level call={has_top_level_call}")

        # __name__ = "__main__" so that `if __name__ == "__main__":` guards fire
        namespace = {
            "bpy": bpy,
            "bmesh": bmesh,
            "__name__": "__main__",
        }
        objects_before = {obj.name for obj in bpy.data.objects}

        try:
            exec(cleaned, namespace)  # noqa: S102
        except Exception:  # noqa: BLE001
            return False, traceback.format_exc()

        new_objects = [obj.name for obj in bpy.data.objects
                       if obj.name not in objects_before]
        print(f"[Qwen4 ExecCode] Objects created by exec: {new_objects or 'none'}")

        # Safety net: the LLM sometimes defines a function but never calls it
        # (no top-level call and no __main__ guard). Auto-call it so the
        # scene actually gets modified.
        if not new_objects and func_names and not has_top_level_call:
            print(f"[Qwen4 ExecCode] No objects created and functions "
                  f"{func_names} never called — auto-calling...")
            for fname in func_names:
                func = namespace.get(fname)
                if not callable(func):
                    continue
                try:
                    func()
                    print(f"[Qwen4 ExecCode] ✓ Auto-called {fname}()")
                except Exception:  # noqa: BLE001
                    print(f"[Qwen4 ExecCode] ✗ Auto-call {fname}() failed:\n"
                          f"{traceback.format_exc()}")
            new_objects = [obj.name for obj in bpy.data.objects
                           if obj.name not in objects_before]
            print(f"[Qwen4 ExecCode] Objects after auto-call: "
                  f"{new_objects or 'none'}")

        return True, ""

    def async_run(self):
        """Generator: runs exec attempts on the main thread and yields an
        ``AsyncLLMTask`` for each LLM self-correction round (network only).

        The retry loop is expressed naturally: each failed attempt yields a
        fix-request task, and the corrected code is sent back on resume.
        """
        code = _get_socket_value(self.inputs.get("Code"))
        code = resolve_code_reference(code)
        self.last_error = ""
        self.attempts_used = 0
        # Resolve the endpoint on the main thread for LLM self-correction
        # (node override -> scene qwen4_props -> global default).
        api_url, model_name = resolve_llm_endpoint(self)

        print(f"[Qwen4 ExecCode] Received code: {len(code) if code else 0} characters")
        print(f"[Qwen4 ExecCode] Full code:\n{code}")
        print(f"[Qwen4 ExecCode] {'='*60}")

        if not code or code.startswith("# ERROR"):
            _set_output(self, "Result", "")
            _set_output(self, "Log", "No valid code to execute.")
            print("[Qwen4 ExecCode] No valid code to execute")
            return

        # Save to text editor
        if self.save_to_text:
            text_name = "Qwen4 Generated"
            text_block = bpy.data.texts.get(text_name)
            if text_block is None:
                text_block = bpy.data.texts.new(text_name)
            text_block.clear()
            text_block.write(code)
            print(f"[Qwen4 ExecCode] Saved code to text editor: {text_name}")

        # Execute with retry + LLM self-correction
        current_code = code
        success = False
        error_msg = ""
        for attempt in range(1, self.max_retries + 1):
            self.attempts_used = attempt
            print(f"[Qwen4 ExecCode] Attempt {attempt}/{self.max_retries}...")
            success, error_msg = self._try_execute(current_code)
            if success:
                print(f"[Qwen4 ExecCode] Execution successful on attempt {attempt}")
                break
            print(f"[Qwen4 ExecCode] Attempt {attempt}/{self.max_retries} failed: "
                  f"{last_error_line(error_msg)}")
            # Self-correction: send the Traceback back to the LLM for a fix
            if attempt < self.max_retries:
                # Snapshot values for the background thread (no bpy access).
                # Default-arg binding captures the current loop values safely.
                task = AsyncLLMTask(
                    lambda fix_content=_build_fix_content(  # noqa: B008
                        current_code, error_msg), url=api_url, mdl=model_name:
                        generate_code(_FIX_SYSTEM_PROMPT, fix_content,
                                      url, mdl)
                )
                completed = yield task
                if completed.error is not None:
                    print(f"[Qwen4 ExecCode] LLM fix request failed: {completed.error}")
                    break
                fixed = _clean_code(completed.code or "")
                print(f"[Qwen4 ExecCode] LLM returned fix: {len(fixed)} characters")
                if fixed:
                    # Overwrite the shared transfer datablock with the fix
                    store_code_for_transfer(fixed)
                    current_code = fixed
                else:
                    print("[Qwen4 ExecCode] LLM fix unavailable - stopping retries")
                    break

        if success:
            _set_output(self, "Result", "SUCCESS")
            _set_output(self, "Log", f"Code executed successfully in {self.attempts_used} attempt(s).")
        else:
            # Full traceback -> Qwen4_Last_Error.log; UI shows the last line
            write_error_log(error_msg)
            self.last_error = last_error_line(error_msg)
            _set_output(self, "Result", "FAILED")
            _set_output(self, "Log", error_msg)
            print("[Qwen4 ExecCode] All attempts failed")

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# GameDevPrep node
# ---------------------------------------------------------------------------

class Qwen4NodeGameDevPrep(Qwen4Node):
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

    def draw_node_body(self, context, layout):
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
            from_socket = obj_socket.links[0].from_socket
            # Guard: the linked output may be a virtual socket without default_value.
            if hasattr(from_socket, "default_value"):
                target_obj = from_socket.default_value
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
        except Exception as e:  # noqa: BLE001
            self.last_error = traceback.format_exc()[:500]
            _set_output(self, "Result", f"ERROR: {e}")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeExecCode,
    Qwen4NodeGameDevPrep,
)