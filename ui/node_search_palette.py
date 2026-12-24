# SPDX-License-Identifier: GPL-3.0-or-later
"""Node Search Palette — a ComfyUI/Unreal-style quick-add menu for the node editor.

Opens on double-click on empty canvas, Tab, or Shift+A.  Filters nodes by
name/description/category in real-time.  When a link drag is dropped on empty
space, the palette opens pre-filtered to compatible socket types and
automatically creates a link after node selection.
"""
from __future__ import annotations

import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from ..node_graph.node_registry import NodeTypeInfo, search_nodes

# ---------------------------------------------------------------------------
# Palette state (module-level singleton)
# ---------------------------------------------------------------------------

class _PaletteState:
    """Holds the current state of the node search palette."""

    def __init__(self):
        self.active: bool = False
        self.x: int = 0  # Screen X coordinate (for positioning)
        self.y: int = 0  # Screen Y coordinate
        self.node_x: float = 0.0  # Node graph X coordinate (where to create node)
        self.node_y: float = 0.0  # Node graph Y coordinate
        self.query: str = ""
        self.results: list[NodeTypeInfo] = []
        self.selected_index: int = 0
        self.filter_socket_type: str | None = None  # For link-drag mode
        self.link_source_node: bpy.types.Node | None = None
        self.link_source_socket: bpy.types.NodeSocket | None = None
        self.link_direction: str = "input"  # "input" or "output" (what we're looking for)

    def reset(self):
        """Reset state to defaults."""
        self.active = False
        self.x = 0
        self.y = 0
        self.node_x = 0.0
        self.node_y = 0.0
        self.query = ""
        self.results = []
        self.selected_index = 0
        self.filter_socket_type = None
        self.link_source_node = None
        self.link_source_socket = None
        self.link_direction = "input"


_state = _PaletteState()


def get_palette_state() -> _PaletteState:
    """Return the global palette state singleton."""
    return _state


# ---------------------------------------------------------------------------
# Helper: convert screen coords to node graph coords
# ---------------------------------------------------------------------------

def _screen_to_node_coords(context, screen_x: int, screen_y: int):
    """Convert screen coordinates to node graph (view2d) coordinates.

    Returns (node_x, node_y) or (None, None) if conversion fails.
    """
    space = context.space_data
    region = context.region
    if space is None or region is None:
        return None, None

    view2d = space.view2d
    if view2d is None:
        return None, None

    # region_to_view expects (x, y) relative to the region origin.
    # Mouse coords from events are window-relative; subtract region origin.
    region_x = screen_x - region.x
    region_y = screen_y - region.y

    try:
        vx, vy = view2d.region_to_view(region_x, region_y)
        return vx, vy
    except Exception:  # noqa: BLE001 - coordinate conversion is best-effort
        return None, None


def _get_node_editor_context(context):
    """Return (space, region) for the node editor, or (None, None)."""
    if context.space_data and context.space_data.type == 'NODE_EDITOR':
        return context.space_data, context.region
    return None, None


# ---------------------------------------------------------------------------
# Helper: create node and optionally link it
# ---------------------------------------------------------------------------

def _create_node_at_position(bl_idname: str, node_x: float, node_y: float):
    """Create a node of the given type at the specified graph position.

    Returns the created node, or None on failure.
    """
    context = bpy.context
    tree = context.edit_node_tree
    if tree is None:
        return None

    try:
        node = tree.nodes.new(type=bl_idname)
        node.location = (node_x, node_y)
        return node
    except Exception as e:  # noqa: BLE001 - node creation failure is reported, not raised
        print(f"[Qwen4NodeStudio] Failed to create node {bl_idname}: {e}")
        return None


def _link_nodes(source_node, source_socket, target_node, target_socket):
    """Create a link between two sockets.

    Returns True on success.
    """
    if source_node is None or target_node is None:
        return False
    if source_socket is None or target_socket is None:
        return False

    tree = source_node.id_data
    try:
        tree.links.new(source_socket, target_socket)
        return True
    except Exception as e:  # noqa: BLE001 - link creation failure is reported, not raised
        print(f"[Qwen4NodeStudio] Failed to create link: {e}")
        return False


# ---------------------------------------------------------------------------
# Palette dimensions (pixels)
# ---------------------------------------------------------------------------

_PALETTE_WIDTH = 420
_PALETTE_HEADER_HEIGHT = 36
_PALETTE_ITEM_HEIGHT = 28
_PALETTE_MAX_VISIBLE = 12
_PALETTE_PADDING = 8
_PALETTE_BORDER = 2


def _palette_height(result_count: int) -> int:
    """Calculate total palette height given the number of results."""
    visible = min(result_count, _PALETTE_MAX_VISIBLE)
    return _PALETTE_HEADER_HEIGHT + visible * _PALETTE_ITEM_HEIGHT + _PALETTE_PADDING * 2


def _clamp_palette_position(screen_x: int, screen_y: int, width: int, height: int):
    """Clamp palette position so it stays within the node editor area bounds.

    Returns (x, y) clamped to the area.
    """
    area = bpy.context.area
    if area is None:
        return screen_x, screen_y

    # Use the area's bounding box for accurate clamping
    region = area.type and bpy.context.region
    if region is None:
        return screen_x, screen_y

    # Area bounds in window coordinates
    area_x = region.x
    area_y = region.y
    area_w = region.width
    area_h = region.height

    # Margin from edges
    margin = 10

    # Clamp X
    max_x = area_x + area_w - width - margin
    x = max(area_x + margin, min(screen_x, max_x))

    # Clamp Y
    max_y = area_y + area_h - height - margin
    y = max(area_y + margin, min(screen_y, max_y))

    return x, y


# ---------------------------------------------------------------------------
# Modal Operator
# ---------------------------------------------------------------------------

class QWEN4_OT_node_search_palette(bpy.types.Operator):
    """Node Search Palette — quick-add menu for the node editor."""

    bl_idname = "node.qwen4_search_palette"
    bl_label = "Node Search Palette"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012 - required Blender operator API

    # -- Properties ----------------------------------------------------------

    search_string: bpy.props.StringProperty(
        name="Search",
        description="Filter nodes by name",
        default="",
    )

    canvas_x: bpy.props.FloatProperty(name="Canvas X", default=0.0)
    canvas_y: bpy.props.FloatProperty(name="Canvas Y", default=0.0)

    screen_x: bpy.props.IntProperty(name="Screen X", default=0)
    screen_y: bpy.props.IntProperty(name="Screen Y", default=0)

    filter_socket_type: bpy.props.StringProperty(
        name="Filter Socket Type", default="",
    )

    link_source_node_name: bpy.props.StringProperty(
        name="Link Source Node", default="",
    )
    link_source_socket_index: bpy.props.IntProperty(
        name="Link Source Socket Index", default=-1,
    )
    link_direction: bpy.props.StringProperty(
        name="Link Direction", default="input",
    )

    selected_index: bpy.props.IntProperty(
        name="Selected Index", default=0, min=0,
    )

    scroll_offset: bpy.props.IntProperty(
        name="Scroll Offset", default=0, min=0,
    )

    # -- Internal state ------------------------------------------------------

    _handle = None
    _timer = None

    # -- Invoke --------------------------------------------------------------

    def invoke(self, context, event):
        """Set up the palette when invoked."""
        state = get_palette_state()

        # Capture mouse position for node creation
        mx = event.mouse_x
        my = event.mouse_y

        # Convert screen coords to node graph coords
        space, region = _get_node_editor_context(context)
        if space and region:
            try:
                vx, vy = space.view2d.region_to_view(
                    mx - region.x, my - region.y
                )
                self.canvas_x = vx
                self.canvas_y = vy
            except Exception:  # noqa: BLE001 - fall back to canvas origin
                self.canvas_x = 0.0
                self.canvas_y = 0.0

        self.screen_x = mx
        self.screen_y = my

        # Set up link-drag mode if applicable
        if state.link_source_node is not None:
            self.link_source_node_name = state.link_source_node.name
            self.link_source_socket_index = getattr(state, 'link_source_socket_index', -1)
            self.link_direction = state.link_direction
            self.filter_socket_type = state.filter_socket_type or ""

        # Reset search
        self.search_string = ""
        self.selected_index = 0
        self.scroll_offset = 0

        # Mark state active
        state.active = True
        state.x = mx
        state.y = my

        # Register draw handler
        args = (self, context.copy())
        self._handle = bpy.types.SpaceNodeEditor.draw_handler_add(
            self._draw_callback, args, 'WINDOW', 'POST_PIXEL'
        )

        # Add modal timer
        self._timer = context.window_manager.event_timer_add(
            0.01, window=context.window
        )
        context.window_manager.modal_handler_add(self)

        return {'RUNNING_MODAL'}

    # -- Modal ---------------------------------------------------------------

    def modal(self, context, event):
        """Handle events while the palette is open."""
        # -- Escape / right-click: cancel --
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._finish(context, cancel=True)

        # -- Enter: confirm selection --
        if event.type == 'ENTER' and event.value == 'PRESS':
            return self._finish(context, cancel=False)

        # -- Up / Down: navigate --
        results = self._get_results()
        if event.type in {'UP_ARROW', 'DOWN_ARROW'} and event.value == 'PRESS':
            if event.type == 'UP_ARROW':
                self.selected_index = max(0, self.selected_index - 1)
            else:
                self.selected_index = min(len(results) - 1, self.selected_index + 1)
            self._ensure_visible(results)
            return {'RUNNING_MODAL'}

        # -- Mouse move: update hover --
        if event.type == 'MOUSEMOVE':
            self._update_hover(context, event)
            return {'RUNNING_MODAL'}

        # -- Left click: select item --
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            idx = self._hit_test(context, event)
            if idx is not None and idx >= 0:
                self.selected_index = idx
                return self._finish(context, cancel=False)
            # Click outside palette: cancel
            return self._finish(context, cancel=True)

        # -- Text input: filter --
        if event.type == 'TEXTINPUT':
            self.search_string += event.text
            self.selected_index = 0
            self.scroll_offset = 0
            return {'RUNNING_MODAL'}

        # -- Backspace: delete char --
        if event.type == 'BACK_SPACE' and event.value == 'PRESS':
            self.search_string = self.search_string[:-1]
            self.selected_index = 0
            self.scroll_offset = 0
            return {'RUNNING_MODAL'}

        # -- Tab: confirm --
        if event.type == 'TAB' and event.value == 'PRESS':
            return self._finish(context, cancel=False)

        return {'RUNNING_MODAL'}

    # -- Finish / Cancel -----------------------------------------------------

    def _finish(self, context, cancel: bool):
        """Clean up and optionally create the node."""
        state = get_palette_state()

        # Remove draw handler
        if self._handle is not None:
            bpy.types.SpaceNodeEditor.draw_handler_remove(
                self._handle, 'WINDOW'
            )
            self._handle = None

        # Remove timer
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None

        state.active = False

        if not cancel:
            results = self._get_results()
            if 0 <= self.selected_index < len(results):
                node_info = results[self.selected_index]
                self._create_and_link(node_info)

        return {'CANCELLED'} if cancel else {'FINISHED'}

    def _create_and_link(self, node_info):
        """Create the selected node at the stored position, optionally linking."""
        node = _create_node_at_position(
            node_info.bl_idname, self.canvas_x, self.canvas_y
        )
        if node is None:
            return

        # If in link-drag mode, create the link
        state = get_palette_state()
        if (state.link_source_node is not None
                and state.link_source_socket is not None):
            source_node = state.link_source_node
            source_socket = state.link_source_socket

            if self.link_direction == "input":
                # Dragging from output -> looking for node with matching input
                if node.inputs:
                    for inp in node.inputs:
                        if inp.type == self.filter_socket_type or inp.enabled:
                            _link_nodes(source_node, source_socket, node, inp)
                            break
            else:
                # Dragging from input -> looking for node with matching output
                if node.outputs:
                    for out in node.outputs:
                        if out.type == self.filter_socket_type or out.enabled:
                            _link_nodes(node, out, source_node, source_socket)
                            break

        # Reset link state
        state.link_source_node = None
        state.link_source_socket = None
        state.filter_socket_type = None

    # -- Results / Navigation ------------------------------------------------

    def _get_results(self):
        """Return filtered node list based on current search string."""
        return search_nodes(
            query=self.search_string,
            filter_socket_type=self.filter_socket_type or None,
        )

    def _ensure_visible(self, results):
        """Adjust scroll_offset so the selected item is visible."""
        if self.selected_index < self.scroll_offset:
            self.scroll_offset = self.selected_index
        elif self.selected_index >= self.scroll_offset + _PALETTE_MAX_VISIBLE:
            self.scroll_offset = self.selected_index - _PALETTE_MAX_VISIBLE + 1

    def _update_hover(self, context, event):
        """Update selected_index based on mouse hover position."""
        idx = self._hit_test(context, event)
        if idx is not None and idx >= 0:
            self.selected_index = idx

    def _hit_test(self, context, event):
        """Return the index of the item under the mouse, or None if outside."""
        mx = event.mouse_x
        my = event.mouse_y

        px = self.screen_x
        py = self.screen_y
        results = self._get_results()
        ph = _palette_height(len(results))
        pw = _PALETTE_WIDTH

        if mx < px or mx > px + pw or my < py or my > py + ph:
            return None

        # Check if in header area
        if my < py + _PALETTE_HEADER_HEIGHT:
            return None

        # Calculate which item
        item_y = my - py - _PALETTE_HEADER_HEIGHT - _PALETTE_PADDING
        if item_y < 0:
            return None

        idx = int(item_y / _PALETTE_ITEM_HEIGHT) + self.scroll_offset
        if 0 <= idx < len(results):
            return idx

        return None

    # -- Draw ----------------------------------------------------------------

    def _draw_callback(self, operator, context):
        """Draw the palette overlay."""
        results = self._get_results()
        if not results:
            return

        pw = _PALETTE_WIDTH
        ph = _palette_height(len(results))
        px = self.screen_x
        py = self.screen_y

        # Clamp to screen
        px, py = _clamp_palette_position(px, py, pw, ph)
        self.screen_x = px
        self.screen_y = py

        # -- Background --
        gpu.state.blend_set('ALPHA')
        gpu.state.face_culling_set('FRONT')

        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        shader.bind()

        # Main panel background
        shader.uniform_float("color", (0.12, 0.12, 0.14, 0.95))
        vertices = [
            (px, py),
            (px + pw, py),
            (px + pw, py + ph),
            (px, py + ph),
        ]
        batch = batch_for_shader(shader, 'TRI_FAN', {"pos": vertices})
        batch.draw(shader)

        # -- Header (search field background) --
        header_y = py + _PALETTE_PADDING
        header_h = _PALETTE_HEADER_HEIGHT - _PALETTE_PADDING

        shader.uniform_float("color", (0.18, 0.18, 0.22, 1.0))
        search_vertices = [
            (px + _PALETTE_PADDING, header_y),
            (px + pw - _PALETTE_PADDING, header_y),
            (px + pw - _PALETTE_PADDING, header_y + header_h),
            (px + _PALETTE_PADDING, header_y + header_h),
        ]
        batch = batch_for_shader(shader, 'TRI_FAN', {"pos": search_vertices})
        batch.draw(shader)

        # -- List items --
        list_y = py + _PALETTE_HEADER_HEIGHT + _PALETTE_PADDING
        visible_count = min(len(results), _PALETTE_MAX_VISIBLE)

        for i in range(visible_count):
            result_idx = self.scroll_offset + i
            if result_idx >= len(results):
                break

            item_y = list_y + i * _PALETTE_ITEM_HEIGHT
            item_h = _PALETTE_ITEM_HEIGHT - 2

            # Highlight selected item
            if result_idx == self.selected_index:
                shader.uniform_float("color", (0.25, 0.45, 0.75, 0.9))
            else:
                if i % 2 == 0:
                    shader.uniform_float("color", (0.16, 0.16, 0.19, 0.8))
                else:
                    shader.uniform_float("color", (0.14, 0.14, 0.17, 0.8))

            item_vertices = [
                (px + _PALETTE_PADDING, item_y),
                (px + pw - _PALETTE_PADDING, item_y),
                (px + pw - _PALETTE_PADDING, item_y + item_h),
                (px + _PALETTE_PADDING, item_y + item_h),
            ]
            batch = batch_for_shader(shader, 'TRI_FAN', {"pos": item_vertices})
            batch.draw(shader)

        gpu.state.blend_set('NONE')
        gpu.state.face_culling_set('BACK')

    # -- Cancel (called by Blender on escape or window close) ----------------

    def cancel(self, context):
        """Clean up when the operator is cancelled externally."""
        state = get_palette_state()
        state.active = False

        if self._handle is not None:
            try:
                bpy.types.SpaceNodeEditor.draw_handler_remove(
                    self._handle, 'WINDOW'
                )
            except Exception:  # noqa: BLE001, S110 - cleanup must never raise
                pass
            self._handle = None

        if self._timer is not None:
            try:
                context.window_manager.event_timer_remove(self._timer)
            except Exception:  # noqa: BLE001, S110 - cleanup must never raise
                pass
            self._timer = None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def open_node_search_palette(
    context,
    x: int,
    y: int,
    link_source_node=None,
    link_source_socket=None,
    filter_socket_type: str = "",
    link_direction: str = "input",
):
    """Open the node search palette at the given screen position.

    Args:
        context: The Blender context (must be a node editor context).
        x: Screen X coordinate for palette positioning.
        y: Screen Y coordinate for palette positioning.
        link_source_node: Optional node to link from (for link-drag mode).
        link_source_socket: Optional socket to link from.
        filter_socket_type: Optional socket type to filter compatible nodes.
        link_direction: "input" or "output" — what we're looking for on the
            new node.
    """
    state = get_palette_state()

    # Reset state
    state.reset()

    # Set position
    state.x = x
    state.y = y

    # Convert screen coords to node graph coords
    node_x, node_y = _screen_to_node_coords(context, x, y)
    if node_x is not None:
        state.node_x = node_x
        state.node_y = node_y

    # Set link-drag mode if applicable
    if link_source_node is not None:
        state.link_source_node = link_source_node
        state.link_source_socket = link_source_socket
        state.filter_socket_type = filter_socket_type
        state.link_direction = link_direction

    # Invoke the operator
    try:
        bpy.ops.node.qwen4_search_palette('INVOKE_DEFAULT')
    except RuntimeError as e:
        print(f"[Qwen4NodeStudio] Failed to open palette: {e}")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

_classes = (
    QWEN4_OT_node_search_palette,
)


def register():
    """Register the node search palette operator."""
    for cls in _classes:
        bpy.utils.register_class(cls)


def unregister():
    """Unregister the node search palette operator."""
    for cls in reversed(_classes):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass