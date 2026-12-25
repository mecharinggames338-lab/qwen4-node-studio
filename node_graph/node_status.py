# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — per-node execution status + live previews.

Centralises:
* :class:`NodeStatus` — the execution state of a single node.
* Per-node state storage (status, last error, last text/image output) via
  node custom properties, so the state travels with the node and survives
  redraws without touching the node's own RNA.
* Shared draw helpers used by :class:`~.node_base.Qwen4Node.draw_buttons`.
"""

import base64
import os
import tempfile
from enum import Enum

import bpy


class NodeStatus(Enum):
    """Execution state of a single node."""

    IDLE = "IDLE"
    RUNNING = "RUNNING"
    DONE = "DONE"
    ERROR = "ERROR"


# Border colours (RGBA 0-1) — identical to the historical executor palette.
STATUS_COLORS = {
    NodeStatus.IDLE: None,
    NodeStatus.RUNNING: (0.85, 0.65, 0.15),   # soft yellow-orange
    NodeStatus.DONE: (0.2, 0.75, 0.3),        # soft green
    NodeStatus.ERROR: (0.8, 0.15, 0.15),      # red
}

# Status icons for the in-node indicator.
STATUS_ICONS = {
    NodeStatus.IDLE: "NONE",
    NodeStatus.RUNNING: "TIME",
    NodeStatus.DONE: "CHECKMARK",
    NodeStatus.ERROR: "ERROR",
}

# Custom-property keys used to persist per-node state.
_PROP_STATUS = "_q4_status"
_PROP_ERROR = "_q4_error"
_PROP_TEXT = "_q4_preview_text"
_PROP_IMAGE = "_q4_preview_image"
_PROP_TIME = "_q4_time"
_PROP_TIME_CACHED = "_q4_time_cached"

# Preview storage limits — keep the .blend small and the node compact.
_PREVIEW_MAX_DIM = 320     # longest side of the stored thumbnail, in pixels
_TEXT_STORE_LIMIT = 8000   # max characters kept for the text preview
_TEXT_DRAW_LINES = 8       # max text lines drawn inside the node body


# ---------------------------------------------------------------------------
# State accessors
# ---------------------------------------------------------------------------

def set_status(node, status):
    """Persist the execution *status* on *node*."""
    try:
        node[_PROP_STATUS] = status.value
    except (TypeError, AttributeError):
        pass


def get_status(node):
    """Return the stored :class:`NodeStatus` (IDLE when unset)."""
    raw = node.get(_PROP_STATUS)
    if not raw:
        return NodeStatus.IDLE
    try:
        return NodeStatus(raw)
    except ValueError:
        return NodeStatus.IDLE


def set_error(node, text):
    """Persist the last error message on *node* (empty string clears it)."""
    try:
        node[_PROP_ERROR] = text or ""
    except (TypeError, AttributeError):
        pass


def get_error(node):
    """Return the last error message ("" when none)."""
    return node.get(_PROP_ERROR, "") or ""


def set_timing(node, elapsed, cached=False):
    """Persist the execution time (seconds) of *node* for the status row.

    ``elapsed`` is the wall-clock duration measured by the executor with
    ``time.perf_counter()``; ``cached`` marks a cache hit (shown as 0.00s).
    """
    try:
        node[_PROP_TIME] = float(elapsed)
        node[_PROP_TIME_CACHED] = bool(cached)
    except (TypeError, AttributeError, ValueError):
        pass


def get_timing(node):
    """Return ``(elapsed_seconds, cached)`` for *node* (``(0.0, False)`` when unset)."""
    try:
        elapsed = float(node.get(_PROP_TIME, 0.0) or 0.0)
        cached = bool(node.get(_PROP_TIME_CACHED, False))
    except (TypeError, AttributeError, ValueError):
        elapsed, cached = 0.0, False
    return elapsed, cached


def set_preview_text(node, text):
    """Persist the last text output for the in-node preview."""
    try:
        node[_PROP_TEXT] = text or ""
    except (TypeError, AttributeError):
        pass


def get_preview_text(node):
    """Return the last text output ("" when none)."""
    return node.get(_PROP_TEXT, "") or ""


def set_preview_image(node, image_b64):
    """Persist the last image output (Base64) for the in-node preview."""
    try:
        node[_PROP_IMAGE] = image_b64 or ""
    except (TypeError, AttributeError):
        pass


def get_preview_image(node):
    """Return the last image output (Base64, "" when none)."""
    return node.get(_PROP_IMAGE, "") or ""


# ---------------------------------------------------------------------------
# Output capture (Base64 sniffing + thumbnail downscaling)
# ---------------------------------------------------------------------------

def _decode_b64(image_b64):
    """Decode a Base64 payload (plain or data-URI) to bytes, or None."""
    if not image_b64:
        return None
    payload = image_b64
    if payload.startswith("data:"):
        payload = payload.partition(",")[2]
    # Some encoders insert newlines; Base64 ignores whitespace anyway.
    payload = "".join(payload.split())
    if not payload:
        return None
    try:
        return base64.b64decode(payload)
    except Exception:  # noqa: BLE001
        return None


def _looks_like_image(value):
    """True when *value* looks like a Base64-encoded image payload.

    All Qwen4 image sockets carry Base64 strings (see ``sockets.py``), so the
    payload has to be sniffed by magic bytes rather than by socket type.
    """
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("data:image"):
        return True
    payload = "".join(value.split())
    # 24 Base64 chars == 18 raw bytes, enough for every magic we check.
    head = payload[:24]
    head = head[:len(head) - (len(head) % 4)]
    if len(head) < 8:
        return False
    try:
        raw = base64.b64decode(head)
    except Exception:  # noqa: BLE001
        return False
    magics = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"BM")
    return any(raw.startswith(m) for m in magics)


def make_thumbnail_b64(image_b64, max_dim=_PREVIEW_MAX_DIM):
    """Downscale a Base64 PNG to a thumbnail and re-encode it as Base64.

    A full 1024px render is 1-3 MB of Base64; storing that verbatim in a node
    custom property would bloat every .blend. Returns the original payload
    untouched when it is already small enough, and "" on any failure.
    """
    if not image_b64:
        return ""
    raw = _decode_b64(image_b64)
    if raw is None:
        return ""

    img = None
    temp_in = None
    temp_out = None
    try:
        temp_in = os.path.join(
            tempfile.gettempdir(), f"qwen4_thumb_in_{os.getpid()}.png")
        with open(temp_in, 'wb') as f:
            f.write(raw)
        img = bpy.data.images.load(temp_in, check_existing=False)
        w, h = img.size
        if max(w, h) <= max_dim:
            return image_b64
        scale = max_dim / max(w, h)
        img.scale(max(1, round(w * scale)), max(1, round(h * scale)))
        temp_out = os.path.join(
            tempfile.gettempdir(), f"qwen4_thumb_out_{os.getpid()}.png")
        img.filepath_raw = temp_out
        img.file_format = 'PNG'
        img.save()
        with open(temp_out, 'rb') as f:
            return base64.b64encode(f.read()).decode('ascii')
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] NodeStatus: thumbnail failed: {e}")
        return ""
    finally:
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception as e:  # noqa: BLE001
                print(f"[Qwen4] NodeStatus: image cleanup failed: {e}")
        for path in (temp_in, temp_out):
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass


def capture_output(node, name, value):
    """Store *value* as the node's live in-node preview.

    Called by the ``_set_output`` helpers of every node module. Base64 image
    payloads are downscaled to a thumbnail first; everything else is kept as
    text. Non-string and empty values are ignored.
    """
    if not isinstance(value, str) or not value.strip():
        return
    if _looks_like_image(value):
        set_preview_image(node, make_thumbnail_b64(value))
    else:
        set_preview_text(node, value[:_TEXT_STORE_LIMIT])


def clear_node_state(node):
    """Reset status + error + previews + timing back to a clean IDLE state.

    Mirrors the executor's colour restore contract (executor.py:252/381):
    the node returns to its pristine look before a fresh run begins.
    """
    set_status(node, NodeStatus.IDLE)
    set_error(node, "")
    set_preview_text(node, "")
    set_preview_image(node, "")
    set_timing(node, 0.0, cached=False)


# ---------------------------------------------------------------------------
# Image decoding helper (shared by Qwen4NodeImagePreview and the thumbnail)
# ---------------------------------------------------------------------------

def decode_image_to_icon(image_b64, node_name="Qwen4_NodePreview"):
    """Decode a Base64 PNG into ``bpy.data.images`` and return its icon id.

    Each *node_name* gets its own datablock and temp file, so two nodes drawn
    in the same frame never clobber each other's payload: with a single shared
    datablock the first node's ``icon_id`` is invalidated by the second node's
    ``reload()`` before the UI rasterises it.

    Returns 0 if the image is unavailable or decoding fails.
    """
    if not image_b64:
        return 0

    raw = _decode_b64(image_b64)
    if raw is None:
        return 0

    safe = "".join(c if c.isalnum() else "_" for c in node_name)[:48]
    image_name = f"Qwen4_Preview_{safe}"
    img = bpy.data.images.get(image_name)
    if img is None:
        img = bpy.data.images.new(
            name=image_name, width=1, height=1, alpha=True,
        )

    temp_path = os.path.join(
        tempfile.gettempdir(), f"qwen4_node_preview_{safe}.png")
    try:
        with open(temp_path, 'wb') as f:
            f.write(raw)
        # An image created with bpy.data.images.new() defaults to
        # source='GENERATED', which silently ignores filepath_raw — the PNG
        # payload would never be read and the node would draw a 1x1 block.
        img.source = 'FILE'
        img.filepath_raw = temp_path
        img.file_format = 'PNG'
        img.reload()
        img.preview_ensure()
        return img.preview.icon_id
    except Exception as e:  # noqa: BLE001
        print(f"[Qwen4] NodePreview: decode failed: {e}")
        return 0
    # The temp file is deliberately kept: the datablock is persistent and is
    # reloaded on every draw, so filepath_raw must stay resolvable. Deleting
    # it here would leave the image pointing at a missing file between draws.


# ---------------------------------------------------------------------------
# Draw helpers
# ---------------------------------------------------------------------------

def draw_status_indicator(layout, node):
    """Draw a compact status row (icon + label + timing) at the top of the node.

    The label reads ``"Done (1.84s)"`` / ``"Cached (0.00s)"`` once the node
    has been executed; plain ``"Running"`` / ``"Error"`` otherwise.
    """
    status = get_status(node)
    if status == NodeStatus.IDLE:
        return  # nothing to show when idle

    icon = STATUS_ICONS.get(status, "NONE")
    elapsed, cached = get_timing(node)
    if status == NodeStatus.DONE:
        label = f"Done ({elapsed:.2f}s)" if not cached else "Cached (0.00s)"
    else:
        label = status.value
    row = layout.row()
    row.label(text="", icon=icon)
    row.label(text=label)


def draw_error_box(layout, node):
    """Draw the last error message in a box (last traceback line)."""
    error = get_error(node)
    if not error:
        return

    box = layout.box()
    box.label(text="Error:", icon='ERROR')
    # Show the last line of the traceback (most informative).
    lines = error.strip().splitlines()
    last_line = lines[-1] if lines else ""
    # Truncate long lines so the node stays compact.
    if len(last_line) > 80:
        last_line = last_line[:77] + "..."
    box.label(text=last_line)


def draw_text_preview(layout, node):
    """Draw the last text output as a compact, multi-line box.

    Long payloads are clipped to ``_TEXT_DRAW_LINES`` lines; the Copy button
    hands the *full* stored text to the clipboard.
    """
    text = get_preview_text(node)
    if not text:
        return

    box = layout.box()
    header = box.row()
    header.label(text=f"Output ({len(text)} chars)", icon='TEXT')

    lines = text.splitlines()
    shown = lines[:_TEXT_DRAW_LINES]
    for line in shown:
        # Node bodies are narrow: clip per line instead of wrapping.
        box.label(text=line[:90] + ("..." if len(line) > 90 else ""))
    hidden = len(lines) - len(shown)
    if hidden > 0:
        box.label(text=f"... +{hidden} more line(s)")

    row = box.row()
    row.operator(
        "qwen4.copy_node_preview", text="Copy", icon='COPYDOWN',
    ).node_name = node.name


def draw_image_preview(layout, node):
    """Draw the last image output as a thumbnail with an Open button."""
    image_b64 = get_preview_image(node)
    if not image_b64:
        return

    icon_id = decode_image_to_icon(image_b64, node_name=node.name)
    if icon_id:
        layout.template_icon(icon_value=icon_id, scale=3.0)
    else:
        layout.label(text="No image", icon='IMAGE')

    row = layout.row()
    row.operator(
        "qwen4.view_node_image", text="Open", icon='FILE_IMAGE',
    ).node_name = node.name


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

def _resolve_node(context, node_name):
    """Find a node by name inside the tree currently being edited.

    Node names are unique per tree, so the name alone is enough to locate the
    node that drew the button.
    """
    space = getattr(context, "space_data", None)
    if space is None:
        return None
    tree = getattr(space, "edit_tree", None) or getattr(space, "tree", None)
    if tree is None:
        return None
    return tree.nodes.get(node_name)


class Qwen4_OT_copy_node_preview(bpy.types.Operator):
    """Copy the node's full text preview to the clipboard."""

    bl_idname = "qwen4.copy_node_preview"
    bl_label = "Copy Preview"
    bl_options = {'REGISTER'}  # noqa: RUF012

    node_name: bpy.props.StringProperty(name="Node", default="")

    def execute(self, context):
        node = _resolve_node(context, self.node_name)
        if node is None:
            self.report({'WARNING'}, "Node not found in the current tree")
            return {'CANCELLED'}
        text = get_preview_text(node)
        if not text:
            self.report({'WARNING'}, "This node has no text preview")
            return {'CANCELLED'}
        context.window_manager.clipboard = text
        return {'FINISHED'}


class Qwen4_OT_view_node_image(bpy.types.Operator):
    """Open the node's image preview in an Image Editor, else the OS viewer."""

    bl_idname = "qwen4.view_node_image"
    bl_label = "View Image Preview"
    bl_options = {'REGISTER'}  # noqa: RUF012

    node_name: bpy.props.StringProperty(name="Node", default="")

    def execute(self, context):
        node = _resolve_node(context, self.node_name)
        if node is None:
            self.report({'WARNING'}, "Node not found in the current tree")
            return {'CANCELLED'}
        image_b64 = get_preview_image(node)
        if not image_b64:
            self.report({'WARNING'}, "This node has no image preview")
            return {'CANCELLED'}
        raw = _decode_b64(image_b64)
        if raw is None:
            self.report({'ERROR'}, "Could not decode the image preview")
            return {'CANCELLED'}

        temp_path = os.path.join(tempfile.gettempdir(), "qwen4_node_view.png")
        try:
            with open(temp_path, 'wb') as f:
                f.write(raw)
        except OSError as e:
            self.report({'ERROR'}, f"Could not write the preview file: {e}")
            return {'CANCELLED'}

        # Prefer an existing Image Editor area; fall back to the OS viewer.
        for area in context.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                stale = bpy.data.images.get("Qwen4_NodeView")
                if stale is not None:
                    bpy.data.images.remove(stale)
                area.spaces.active.image = bpy.data.images.load(
                    temp_path, check_existing=False)
                area.tag_redraw()
                return {'FINISHED'}

        if hasattr(os, "startfile"):
            os.startfile(temp_path)
            return {'FINISHED'}

        self.report({'WARNING'}, "Open an Image Editor to view the preview")
        return {'CANCELLED'}


CLASSES = (
    Qwen4_OT_copy_node_preview,
    Qwen4_OT_view_node_image,
)