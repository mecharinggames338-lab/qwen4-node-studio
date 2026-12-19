# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Custom typed sockets.

Colour mapping (Blender base socket → visual colour):
  String  → NodeSocketString   (grey)
  Context → NodeSocketString   (grey, JSON payload)
  Image   → NodeSocketString   (grey, Base64 payload)
  Code    → NodeSocketString   (grey, Python source)
  Object  → NodeSocketObject   (green)

All data-carrying sockets use NodeSocketString for uniform string storage.
Object socket uses NodeSocketObject for native object references.
"""

import bpy


# ---------------------------------------------------------------------------
# Socket type definitions
# ---------------------------------------------------------------------------

class Qwen4SocketString(bpy.types.NodeSocketString):
    """Plain text / prompt socket."""
    bl_idname = "Qwen4SocketString"
    bl_label = "String"
    bl_icon = 'TEXT'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def draw(self, context, layout, node, text):
        self.label = text


class Qwen4SocketContext(bpy.types.NodeSocketString):
    """Scene / object context data socket (JSON payload)."""
    bl_idname = "Qwen4SocketContext"
    bl_label = "Context"
    bl_icon = 'OUTLINER_OB_EMPTY'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def draw(self, context, layout, node, text):
        self.label = text


class Qwen4SocketImage(bpy.types.NodeSocketString):
    """Image data socket (Base64-encoded screenshot)."""
    bl_idname = "Qwen4SocketImage"
    bl_label = "Image"
    bl_icon = 'IMAGE'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def draw(self, context, layout, node, text):
        self.label = text


class Qwen4SocketCode(bpy.types.NodeSocketString):
    """Python source code socket."""
    bl_idname = "Qwen4SocketCode"
    bl_label = "Code"
    bl_icon = 'FILE_TEXT'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def draw(self, context, layout, node, text):
        self.label = text


class Qwen4SocketObject(bpy.types.NodeSocketObject):
    """Blender object reference socket."""
    bl_idname = "Qwen4SocketObject"
    bl_label = "Object"
    bl_icon = 'OBJECT_DATAMODE'

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def draw(self, context, layout, node, text):
        self.label = text


# ---------------------------------------------------------------------------
# Registration helpers
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4SocketString,
    Qwen4SocketContext,
    Qwen4SocketImage,
    Qwen4SocketCode,
    Qwen4SocketObject,
)

# Mapping: logical name → built-in Blender socket type
# Using built-in types ensures default_value works correctly.
# Visual distinction comes from node colors and labels.
SOCKET_TYPES = {
    "string":  "NodeSocketString",
    "context": "NodeSocketString",
    "image":   "NodeSocketString",
    "code":    "NodeSocketString",
    "object":  "NodeSocketObject",
}