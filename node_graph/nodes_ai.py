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
import urllib.request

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
# Prompt node
# ---------------------------------------------------------------------------

class Qwen4NodePrompt(bpy.types.Node):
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

    def draw_buttons(self, context, layout):
        layout.prop(self, "prompt_text", text="")

    def execute(self):
        _set_output(self, "Prompt", self.prompt_text)


# ---------------------------------------------------------------------------
# Scene Context node
# ---------------------------------------------------------------------------

class Qwen4NodeSceneContext(bpy.types.Node):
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

    def draw_buttons(self, context, layout):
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

class Qwen4NodeViewportVision(bpy.types.Node):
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

    def draw_buttons(self, context, layout):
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

        except Exception as e:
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
# LLM node
# ---------------------------------------------------------------------------

_MODE_ITEMS = [
    ("MESH", "Mesh", "Generate mesh creation code"),
    ("GEOMETRY_NODES", "Geometry Nodes", "Generate Geometry Nodes code"),
    ("SHADER_NODES", "Shader Nodes", "Generate Shader Nodes code"),
]

_SYSTEM_PROMPTS = {
    "MESH": (
        "You are a Blender 5.1 Python scripting expert. "
        "Generate a complete, working Python script using bpy that creates the requested mesh. "
        "Use ONLY Blender 5.1 API. Do NOT use mesh.use_auto_smooth or mesh.calc_normals_split(). "
        "Use ng.interface.new_socket() for Geometry Nodes, never ng.inputs.new(). "
        "Use bpy.context.temp_override() for context. "
        "Return ONLY the Python code, no explanations."
    ),
    "GEOMETRY_NODES": (
        "You are a Blender 5.1 Geometry Nodes expert. "
        "Generate a complete Python script that creates a Geometry Nodes modifier. "
        "CRITICAL: Use ONLY ng.interface.new_socket(name=..., in_out='INPUT'|'OUTPUT', socket_type=...). "
        "NEVER use ng.inputs.new() or ng.outputs.new(). "
        "Use bpy.context.temp_override() for context overrides. "
        "Return ONLY the Python code, no explanations."
    ),
    "SHADER_NODES": (
        "You are a Blender 5.1 Shader Nodes expert. "
        "Generate a complete Python script that creates a shader node tree. "
        "Use ng.interface.new_socket(name=..., in_out='INPUT'|'OUTPUT', socket_type=...). "
        "NEVER use ng.inputs.new() or ng.outputs.new(). "
        "Use bpy.context.temp_override() for context overrides. "
        "Return ONLY the Python code, no explanations."
    ),
}


class Qwen4NodeLLM(bpy.types.Node):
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

    def draw_buttons(self, context, layout):
        layout.prop(self, "mode", text="")
        layout.prop(self, "temperature", text="Temp")
        layout.prop(self, "api_url", text="URL")
        layout.prop(self, "model_name", text="Model")
        if self.last_error:
            box = layout.box()
            box.label(text="Error:", icon='ERROR')
            box.label(text=self.last_error[:120])

    def execute(self):
        self.last_error = ""

        prompt = _get_socket_value(self.inputs.get("Prompt"))
        context_data = _get_socket_value(self.inputs.get("Context"))
        image_b64 = _get_socket_value(self.inputs.get("Image"))

        messages = []
        system_prompt = _SYSTEM_PROMPTS.get(self.mode, _SYSTEM_PROMPTS["MESH"])
        messages.append({"role": "system", "content": system_prompt})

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

        messages.append({"role": "user", "content": user_content})

        # NO max_tokens per specification
        request_body = {
            "model": self.model_name,
            "messages": messages,
            "temperature": self.temperature,
        }

        try:
            data = json.dumps(request_body, ensure_ascii=False).encode('utf-8')
            req = urllib.request.Request(
                self.api_url,
                data=data,
                headers={'Content-Type': 'application/json'},
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=300) as response:
                result = json.loads(response.read().decode('utf-8'))

            code = result.get('choices', [{}])[0].get('message', {}).get('content', '')
            if not code:
                self.last_error = "Empty response from LLM"
                code = "# ERROR: Empty response from LLM\n"

        except urllib.error.URLError as e:
            self.last_error = f"Connection error: {e.reason}"
            code = f"# ERROR: Cannot connect to LLM at {self.api_url}\n# {e.reason}\n"
        except Exception as e:
            self.last_error = str(e)
            code = f"# ERROR: {e}\n"

        _set_output(self, "Code", code)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodePrompt,
    Qwen4NodeSceneContext,
    Qwen4NodeViewportVision,
    Qwen4NodeLLM,
)