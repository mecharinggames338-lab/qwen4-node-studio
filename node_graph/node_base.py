# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — shared node base class.

:class:`Qwen4Node` centralises the per-node execution-status indicator and
the live text/image previews. Concrete node classes inherit from it and
implement :meth:`Qwen4Node.draw_node_body` instead of overriding
``draw_buttons`` directly.

``Qwen4Node`` itself is **not** registered as a Blender class (no bl_idname):
it is a pure Python base whose subclasses carry the registration.
"""

import bpy

from . import node_status


class Qwen4Node(bpy.types.Node):
    """Base class for all Qwen4 nodes.

    Provides a unified ``draw_buttons`` that:
    1. Draws the execution-status indicator.
    2. Delegates to :meth:`draw_node_body` (the node's own UI).
    3. Draws the error box and live text/image previews.
    """

    # Set to ``True`` by subclasses that render their own image preview inside
    # :meth:`draw_node_body` (e.g. ``Qwen4NodeImagePreview``). The generic
    # thumbnail drawn by ``node_status.draw_image_preview`` is then skipped so
    # the two previews do not stack on top of each other.
    draws_own_image_preview = False

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def draw_buttons(self, context, layout):
        """Unified draw: status indicator -> body -> error/previews."""
        node_status.draw_status_indicator(layout, self)
        self.draw_node_body(context, layout)
        node_status.draw_error_box(layout, self)
        node_status.draw_text_preview(layout, self)
        if not self.draws_own_image_preview:
            node_status.draw_image_preview(layout, self)

    def draw_node_body(self, context, layout):
        """Override in subclasses to draw the node's own UI.

        Default implementation does nothing (for nodes without custom UI).
        """