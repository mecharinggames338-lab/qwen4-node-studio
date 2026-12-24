# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — AI / input nodes.

Nodes:
  Qwen4NodePrompt        — multi-line prompt text input
  Qwen4NodeSceneContext  — collects selected objects + scene metadata
  Qwen4NodeViewportVision— captures 3D viewport as Base64 PNG
  Qwen4NodeLLM           — sends prompt/context/image to local Basalt API
"""

import base64
import json
import os
import tempfile
import urllib.error

import bpy
import numpy as np
from mathutils import Vector

from .llm_client import (
    AsyncLLMTask,
    generate_code,
    resolve_llm_endpoint,
    run_async_generator_sync,
    store_code_for_transfer,
)
from .node_base import Qwen4Node
from .node_status import capture_output, decode_image_to_icon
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


def _load_image_as_base64(filepath, max_dim=1024):
    """Read an image file, downscale it and return a Base64 PNG string.

    The image is resized so its longest side is at most *max_dim* pixels
    (via ``bpy.data.images.scale``) before being encoded. Returns an empty
    string on any error (missing file, unreadable image, etc.).
    """
    if not filepath:
        return ""
    abs_path = bpy.path.abspath(filepath)
    if not os.path.isfile(abs_path):
        print(f"[Qwen4] ReferenceImage: file not found: {abs_path}")
        return ""

    img = None
    temp_path = None
    try:
        img = bpy.data.images.load(abs_path, check_existing=False)
        width, height = img.size
        if max(width, height) > max_dim:
            try:
                scale = max_dim / max(width, height)
                new_w = max(1, round(width * scale))
                new_h = max(1, round(height * scale))
                img.scale(new_w, new_h)
            except Exception as e:  # noqa: BLE001
                print(f"[Qwen4] ReferenceImage: resize failed ({e}), "
                      f"using original size")

        temp_path = os.path.join(tempfile.gettempdir(), "qwen4_ref_image.png")
        img.filepath_raw = temp_path
        img.file_format = 'PNG'
        img.save()

        with open(temp_path, 'rb') as f:
            return base64.b64encode(f.read()).decode('ascii')
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] ReferenceImage error: {e}")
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


# Code-extraction and truncation-detection helpers live in llm_client.py.


# ---------------------------------------------------------------------------
# Prompt node
# ---------------------------------------------------------------------------

class Qwen4NodePrompt(Qwen4Node):
    """Multi-line prompt text input."""
    bl_idname = "Qwen4NodePrompt"
    bl_label = "Prompt"
    bl_width_default = 260
    bl_icon = 'TEXT'

    prompt_text: bpy.props.StringProperty(
        name="Prompt",
        description="Describe what to generate",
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

    def draw_node_body(self, context, layout):
        layout.prop(self, "prompt_text", text="")

    def execute(self):
        _set_output(self, "Prompt", self.prompt_text)


# ---------------------------------------------------------------------------
# Scene Context node
# ---------------------------------------------------------------------------

class Qwen4NodeSceneContext(Qwen4Node):
    """Collects selected objects and scene metadata into a JSON payload."""
    bl_idname = "Qwen4NodeSceneContext"
    bl_label = "Scene Context"
    bl_width_default = 260
    bl_icon = 'OUTLINER_OB_EMPTY'

    include_selected: bpy.props.BoolProperty(
        name="Selected Only",
        description="Collect only selected objects",
        default=True,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.outputs.new(SOCKET_TYPES["context"], "Context")

    def draw_node_body(self, context, layout):
        layout.prop(self, "include_selected", text="Selected Only")

    def execute(self):
        scene = bpy.context.scene
        data = {
            "scene_name": scene.name,
            "frame_current": scene.frame_current,
            "frame_start": scene.frame_start,
            "frame_end": scene.frame_end,
            "camera": None,
            "objects": [],
        }

        if scene.camera:
            cam = scene.camera
            data["camera"] = {
                "name": cam.name,
                "location": list(cam.location),
                "rotation_euler": list(cam.rotation_euler),
            }

        objects = bpy.context.selected_objects if self.include_selected else scene.objects
        for obj in objects:
            obj_info = {
                "name": obj.name,
                "type": obj.type,
                "location": list(obj.location),
                "rotation_euler": list(obj.rotation_euler),
                "scale": list(obj.scale),
            }
            if obj.type == 'MESH':
                obj_info["vertices"] = len(obj.data.vertices)
                obj_info["polygons"] = len(obj.data.polygons)
            data["objects"].append(obj_info)

        _set_output(self, "Context", json.dumps(data, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# Viewport Vision node
# ---------------------------------------------------------------------------

class Qwen4NodeViewportVision(Qwen4Node):
    """Captures the 3D viewport as a Base64-encoded PNG image."""
    bl_idname = "Qwen4NodeViewportVision"
    bl_label = "Viewport Vision"
    bl_width_default = 260
    bl_icon = 'VIEW3D'

    resolution_pct: bpy.props.IntProperty(
        name="Resolution %",
        description="Render resolution percentage",
        default=100,
        min=10,
        max=200,
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.outputs.new(SOCKET_TYPES["image"], "Image")

    def draw_node_body(self, context, layout):
        layout.prop(self, "resolution_pct", text="Res%")

    def execute(self):
        img_b64 = ""
        temp_path = None
        try:
            window = bpy.context.window_manager.windows[0] if bpy.context.window_manager.windows else None
            if window is None:
                _set_output(self, "Image", "")
                return

            area = None
            for a in window.screen.areas:
                if a.type == 'VIEW_3D':
                    area = a
                    break
            if area is None:
                _set_output(self, "Image", "")
                return

            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is None:
                _set_output(self, "Image", "")
                return

            scene = bpy.context.scene
            old_res_x = scene.render.resolution_x
            old_res_y = scene.render.resolution_y
            old_pct = scene.render.resolution_percentage

            scene.render.resolution_x = area.width
            scene.render.resolution_y = area.height
            scene.render.resolution_percentage = self.resolution_pct

            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.render.opengl(write_still=True, view_context=True)

            scene.render.resolution_x = old_res_x
            scene.render.resolution_y = old_res_y
            scene.render.resolution_percentage = old_pct

            render_result = bpy.data.images.get('Render Result')
            if render_result is None:
                _set_output(self, "Image", "")
                return

            temp_path = os.path.join(tempfile.gettempdir(), "qwen4_viewport.png")
            render_result.filepath_raw = temp_path
            render_result.file_format = 'PNG'
            render_result.save()

            with open(temp_path, 'rb') as f:
                img_b64 = base64.b64encode(f.read()).decode('ascii')

        except Exception as e:  # noqa: BLE001
            img_b64 = ""
            print(f"[Qwen4] ViewportVision error: {e}")
        finally:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

        _set_output(self, "Image", img_b64)


# ---------------------------------------------------------------------------
# Reference Image node
# ---------------------------------------------------------------------------

class Qwen4NodeReferenceImage(Qwen4Node):
    """Load a reference image from disk and emit it as a Base64 PNG.

    The image is downscaled to at most 1024 px on its longest side (via
    ``bpy.data.images``) so it can be fed to the LLM Generator or the
    Geometry Nodes Builder without exceeding request-size limits.
    """
    bl_idname = "Qwen4NodeReferenceImage"
    bl_label = "Reference Image"
    bl_width_default = 260
    bl_icon = 'FILE_IMAGE'

    image_path: bpy.props.StringProperty(
        name="Файл",
        description="Path to the reference image file",
        default="",
        subtype='FILE_PATH',
    )

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.outputs.new(SOCKET_TYPES["image"], "Image")

    def draw_node_body(self, context, layout):
        layout.prop(self, "image_path", text="")

    def execute(self):
        _set_output(self, "Image", _load_image_as_base64(self.image_path))


# ---------------------------------------------------------------------------
# Multi-View 4x Vision node
# ---------------------------------------------------------------------------

# Camera view directions for the 4 capture angles.
_MV_VIEWS = (
    (Vector((0, -1, 0.25)), "Front"),
    (Vector((0, 1, 0.25)), "Back"),
    (Vector((-1, 0, 0.25)), "Left"),
    (Vector((1, -1, 0.7)), "Iso"),
)


class Qwen4NodeMultiViewVision(Qwen4Node):
    """Capture the target object from 4 angles and stitch into a 2x2 grid.

    Creates a temporary camera, renders Front / Back / Left / Iso-3/4 views
    via OpenGL viewport render, stitches the 4 frames into a single 1024x1024
    grid (via numpy + ``bpy.data.images``) and emits it as a Base64 PNG. The
    temporary camera is removed afterwards.
    """
    bl_idname = "Qwen4NodeMultiViewVision"
    bl_label = "Multi-View 4x Vision"
    bl_width_default = 280
    bl_icon = 'VIEW3D'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 280
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["image"], "Image")

    def execute(self):
        target = _get_socket_value(self.inputs.get("Target"))
        if target is None:
            target = bpy.context.active_object
        if target is None:
            print("[Qwen4] MultiViewVision: no target object")
            _set_output(self, "Image", "")
            return
        _set_output(self, "Image", capture_multiview_grid(target))

def _mv_create_temp_camera():
    """Create a temporary camera object and return it."""
    cam_data = bpy.data.cameras.new(name="Qwen4_MV_TmpCam")
    cam_obj = bpy.data.objects.new(name="Qwen4_MV_TmpCam", object_data=cam_data)
    bpy.context.scene.collection.objects.link(cam_obj)
    return cam_obj


def _mv_grab_render_result():
    """Read 'Render Result' into a numpy float array (h, w, 4)."""
    render_result = bpy.data.images.get('Render Result')
    if render_result is None:
        return None
    w, h = render_result.size
    if w == 0 or h == 0:
        return None
    pixels = np.array(render_result.pixels[:], dtype=np.float32)
    return pixels.reshape((h, w, 4))


def _mv_render_view(scene, temp_cam):
    """Render one view via OpenGL viewport; return numpy array or None."""
    window = None
    if bpy.context.window_manager and bpy.context.window_manager.windows:
        window = bpy.context.window_manager.windows[0]

    area = None
    if window is not None:
        for a in window.screen.areas:
            if a.type == 'VIEW_3D':
                area = a
                break

    if area is not None:
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is not None:
            try:
                r3d = area.spaces.active.region_3d
                r3d.view_perspective = 'CAMERA'
            except Exception as e:  # noqa: BLE001
                print(f"[Qwen4] MultiViewVision: region_3d setup failed: {e}")

            try:
                with bpy.context.temp_override(
                    window=window, area=area, region=region,
                ):
                    bpy.ops.render.opengl(write_still=True, view_context=True)
                return _mv_grab_render_result()
            except Exception as e:  # noqa: BLE001
                print(f"[Qwen4] MultiViewVision: OpenGL render failed ({e}), "
                      f"falling back to render.render()")

    # Fallback: standard render through the scene camera
    try:
        with bpy.context.temp_override(scene=scene):
            bpy.ops.render.render(write_still=True)
        return _mv_grab_render_result()
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] MultiViewVision: render.render() failed: {e}")
        return None

def _mv_capture_4_views(target, temp_cam, cell_size=512):
    """Render 4 views and return a list of numpy arrays (cell_size^2 x 4)."""
    scene = bpy.context.scene

    # Bounding box → center + size
    bbox = [target.matrix_world @ Vector(c) for c in target.bound_box]
    center = sum(bbox, Vector()) / 8.0
    size = max((p - center).length for p in bbox) * 2.0
    if size < 0.01:
        size = 2.0

    old_camera = scene.camera
    old_res_x = scene.render.resolution_x
    old_res_y = scene.render.resolution_y
    old_pct = scene.render.resolution_percentage

    frames = []
    try:
        scene.render.resolution_x = cell_size
        scene.render.resolution_y = cell_size
        scene.render.resolution_percentage = 100

        for direction, label in _MV_VIEWS:
            cam_loc = center + direction.normalized() * size * 2.0
            temp_cam.location = cam_loc
            look_dir = center - cam_loc
            rot_quat = look_dir.to_track_quat('-Z', 'Y')
            temp_cam.rotation_euler = rot_quat.to_euler()

            scene.camera = temp_cam
            frame = _mv_render_view(scene, temp_cam)
            if frame is not None:
                frames.append(frame)
                print(f"[Qwen4] MultiViewVision: captured {label}")
            else:
                print(f"[Qwen4] MultiViewVision: {label} render failed")
    finally:
        scene.camera = old_camera
        scene.render.resolution_x = old_res_x
        scene.render.resolution_y = old_res_y
        scene.render.resolution_percentage = old_pct

    return frames


def _mv_stitch_grid(frames, cell_size=512):
    """Stitch 4 frames into a 2x2 grid and return Base64 PNG."""
    if len(frames) < 4:
        print(f"[Qwen4] MultiViewVision: only {len(frames)} frames, "
              f"need 4 — returning empty")
        return ""

    grid_size = cell_size * 2
    grid = np.zeros((grid_size, grid_size, 4), dtype=np.float32)
    # Layout:  Front | Back
    #          Left  | Iso
    grid[0:cell_size, 0:cell_size] = frames[0]                  # Front (top-left)
    grid[0:cell_size, cell_size:grid_size] = frames[1]          # Back  (top-right)
    grid[cell_size:grid_size, 0:cell_size] = frames[2]          # Left  (bottom-left)
    grid[cell_size:grid_size, cell_size:grid_size] = frames[3]  # Iso   (bottom-right)

    img = bpy.data.images.new(
        name="Qwen4_MultiView",
        width=grid_size,
        height=grid_size,
        alpha=True,
    )
    img.pixels = grid.flatten().tolist()

    temp_path = os.path.join(tempfile.gettempdir(), "qwen4_multiview.png")
    try:
        img.filepath_raw = temp_path
        img.file_format = 'PNG'
        img.save()
        with open(temp_path, 'rb') as f:
            return base64.b64encode(f.read()).decode('ascii')
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] MultiViewVision: save failed: {e}")
        return ""
    finally:
        try:
            bpy.data.images.remove(img)
        except Exception:  # noqa: BLE001, S110
            pass
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def capture_multiview_grid(target, cell_size=512):
    """Capture *target* from 4 angles and stitch into a 2x2 grid.

    Returns a Base64 PNG string ("" on failure). Creates and removes a
    temporary camera. Shared by :class:`Qwen4NodeMultiViewVision` and the
    Iterative Refiner node (in ``nodes_extended``).
    """
    temp_cam = None
    try:
        temp_cam = _mv_create_temp_camera()
        frames = _mv_capture_4_views(target, temp_cam, cell_size)
        if not frames:
            return ""
        return _mv_stitch_grid(frames, cell_size)
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] MultiViewVision error: {e}")
        return ""
    finally:
        if temp_cam is not None:
            try:
                bpy.data.objects.remove(temp_cam, do_unlink=True)
            except Exception:  # noqa: BLE001, S110
                pass


# ---------------------------------------------------------------------------
# LLM node
# ---------------------------------------------------------------------------

_MODE_ITEMS = [
    ("MESH", "Mesh", "Generate mesh creation code"),
    ("GEOMETRY_NODES", "Geometry Nodes", "Generate Geometry Nodes code"),
    ("SHADER_NODES", "Shader Nodes", "Generate Shader Nodes code"),
]

_TOP_LEVEL_RULE = (
    "CRITICAL: All bpy operations must run at the top level of the script — "
    "do NOT wrap the main logic in a function or an `if __name__ == '__main__':` guard. "
    "The script is exec'd directly and must create/modify the scene immediately."
)

_NO_VIEWPORT_RULE = (
    "Do NOT use viewport/UI operators (bpy.ops.view3d.*, bpy.ops.screen.*, "
    "bpy.ops.wm.read_homefile) — the script may run in background mode without a UI. "
    "Only use data-API operations (bpy.data.*, object methods, mesh.from_pydata)."
)

_NO_DESTRUCTIVE_RULE = (
    "Do NOT delete existing objects, meshes, or materials from the scene. "
    "Only create new ones. Never use bpy.data.objects.remove() or similar cleanup loops."
)

_SYSTEM_PROMPTS = {
    "MESH": (
        "You are a Blender 5.1 Python scripting expert. "
        "Generate a complete, working Python script using bpy that creates the requested mesh. "
        "Use ONLY Blender 5.1 API. Do NOT use mesh.use_auto_smooth or mesh.calc_normals_split(). "
        "Use ng.interface.new_socket() for Geometry Nodes, never ng.inputs.new(). "
        "Use bpy.context.temp_override() for context. "
        f"{_TOP_LEVEL_RULE} "
        f"{_NO_VIEWPORT_RULE} "
        f"{_NO_DESTRUCTIVE_RULE} "
        "Return ONLY the Python code, no explanations."
    ),
    "GEOMETRY_NODES": (
        "You are a Blender 5.1 Geometry Nodes expert. "
        "Generate a complete Python script that creates a Geometry Nodes modifier. "
        "CRITICAL: Use ONLY ng.interface.new_socket(name=..., in_out='INPUT'|'OUTPUT', socket_type=...). "
        "NEVER use ng.inputs.new() or ng.outputs.new(). "
        "Use bpy.context.temp_override() for context overrides. "
        f"{_TOP_LEVEL_RULE} "
        f"{_NO_VIEWPORT_RULE} "
        f"{_NO_DESTRUCTIVE_RULE} "
        "Return ONLY the Python code, no explanations."
    ),
    "SHADER_NODES": (
        "You are a Blender 5.1 Shader Nodes expert. "
        "Generate a complete Python script that creates a shader node tree. "
        "Use ng.interface.new_socket(name=..., in_out='INPUT'|'OUTPUT', socket_type=...). "
        "NEVER use ng.inputs.new() or ng.outputs.new(). "
        "Use bpy.context.temp_override() for context overrides. "
        f"{_TOP_LEVEL_RULE} "
        f"{_NO_VIEWPORT_RULE} "
        f"{_NO_DESTRUCTIVE_RULE} "
        "Return ONLY the Python code, no explanations."
    ),
}


class Qwen4NodeLLM(Qwen4Node):
    """Sends prompt + context + image to the local Basalt LLM and returns code."""
    bl_idname = "Qwen4NodeLLM"
    bl_label = "LLM Generator"
    bl_width_default = 300
    bl_icon = 'URL'

    mode: bpy.props.EnumProperty(
        name="Mode",
        description="Generation mode",
        items=_MODE_ITEMS,
        default='MESH',
    )
    temperature: bpy.props.FloatProperty(
        name="Temperature",
        default=0.0,
        min=0.0,
        max=2.0,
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
        self.inputs.new(SOCKET_TYPES["context"], "Context")
        self.inputs.new(SOCKET_TYPES["image"], "Image")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_node_body(self, context, layout):
        layout.prop(self, "mode", text="")
        layout.prop(self, "temperature", text="Temp")
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def async_run(self):
        """Generator: yields an ``AsyncLLMTask`` for the network call.

        All bpy work (reading sockets, storing the code) runs on the main
        thread; only the HTTP request is deferred to the background thread.
        Generation parameters are passed through unchanged.
        """
        self.last_error = ""

        prompt = _get_socket_value(self.inputs.get("Prompt"))
        context_data = _get_socket_value(self.inputs.get("Context"))
        image_b64 = _get_socket_value(self.inputs.get("Image"))

        print(f"[Qwen4 LLM] Input prompt: {prompt[:100] if prompt else 'None'}...")
        print(f"[Qwen4 LLM] Mode: {self.mode}, Temperature: {self.temperature}")
        # Resolve the endpoint on the main thread: a per-node override wins,
        # otherwise the scene qwen4_props settings, otherwise the single
        # global default (http://127.0.0.1:8080/v1/chat/completions).
        api_url, model_name = resolve_llm_endpoint(self)
        print(f"[Qwen4 LLM] API URL: {api_url}")
        print(f"[Qwen4 LLM] Model: {model_name}")

        system_prompt = _SYSTEM_PROMPTS.get(self.mode, _SYSTEM_PROMPTS["MESH"])

        user_content = []
        if prompt:
            user_content.append({"type": "text", "text": prompt})
        if context_data:
            user_content.append({"type": "text", "text": f"Scene Context:\n{context_data}"})
        if image_b64:
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{image_b64}"},
            })

        if not user_content:
            user_content.append({"type": "text", "text": "Generate a default mesh."})

        # Snapshot bpy-derived values into plain locals so the background
        # thread never touches bpy (the bpy API is not thread-safe).
        temperature = self.temperature

        task = AsyncLLMTask(
            lambda: generate_code(
                system_prompt, user_content, api_url, model_name, temperature,
            )
        )
        completed = yield task

        if completed.error is not None:
            err = completed.error
            if isinstance(err, urllib.error.URLError):
                self.last_error = f"Connection error: {err.reason}"
                code = f"# ERROR: Cannot connect to LLM at {api_url}\n# {err.reason}\n"
                print(f"[Qwen4 LLM] Connection error: {err.reason}")
            else:
                self.last_error = str(err)
                code = f"# ERROR: {err}\n"
                print(f"[Qwen4 LLM] Error: {err}")
        else:
            code = completed.code or ""
            if not code:
                self.last_error = "Empty response from LLM"
                code = "# ERROR: Empty response from LLM\n"

        _set_output(self, "Code", store_code_for_transfer(code))

    def execute(self):
        run_async_generator_sync(self.async_run())


# ---------------------------------------------------------------------------
# Image Preview node
# ---------------------------------------------------------------------------

class Qwen4NodeImagePreview(Qwen4Node):
    """Decodes an incoming Base64 PNG, shows it inline, and passes it through."""
    bl_idname = "Qwen4NodeImagePreview"
    bl_label = "Image Preview"
    bl_width_default = 260
    bl_icon = 'IMAGE'
    # This node renders its own inline image in ``draw_node_body``; suppress
    # the generic ``node_status`` thumbnail so the two do not stack.
    draws_own_image_preview = True

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 260
        self.use_custom_color = True
        self.color = (0.18, 0.28, 0.42)
        self.inputs.new(SOCKET_TYPES["image"], "Image")
        self.outputs.new(SOCKET_TYPES["image"], "Image")

    def _ensure_preview(self):
        """Decode the incoming Base64 PNG via :func:`node_status.decode_image_to_icon`.

        The helper builds a per-node ``Qwen4_Preview_<node>`` datablock, which
        avoids the sibling-clobber problem (a neighbour node reloading its own
        image invalidates this node's ``icon_id`` before the UI rasterises it).
        Returns the icon id to draw, or 0 if unavailable."""
        image_b64 = _get_socket_value(self.inputs.get("Image"))
        if not image_b64:
            return 0
        return decode_image_to_icon(image_b64, node_name=self.name)

    def draw_node_body(self, context, layout):
        icon_id = self._ensure_preview()
        if icon_id:
            layout.template_icon(icon_value=icon_id, scale=8.0)
        else:
            layout.label(text="No image", icon='IMAGE')

    def execute(self):
        # Pass-through: forward the incoming image to the output unchanged.
        image_b64 = _get_socket_value(self.inputs.get("Image"))
        _set_output(self, "Image", image_b64 or "")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodePrompt,
    Qwen4NodeSceneContext,
    Qwen4NodeViewportVision,
    Qwen4NodeReferenceImage,
    Qwen4NodeMultiViewVision,
    Qwen4NodeLLM,
    Qwen4NodeImagePreview,
)