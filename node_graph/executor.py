# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Graph executor.

Performs DFS topological sort and executes nodes in dependency order.
Visual feedback via node.use_custom_color:
  IDLE    → default (no custom colour)
  RUNNING → yellow  (1.0, 0.8, 0.0)
  DONE    → green   (0.0, 0.8, 0.2)
  ERROR   → red     (0.9, 0.1, 0.1)
"""

import traceback
from enum import Enum

import bpy

# ---------------------------------------------------------------------------
# Socket value helpers (for object reference passing)
# ---------------------------------------------------------------------------

def _get_socket_value(socket):
    """Read effective value: linked output first, else own default.
    
    Handles both string and object sockets correctly.
    """
    if socket is None:
        return None
    
    # If socket has links, get value from the linked output
    if socket.links:
        from_socket = socket.links[0].from_socket
        # Check if it's an object socket
        if hasattr(from_socket, 'default_value'):
            return from_socket.default_value
        return None
    
    # Otherwise, use the socket's own default value
    if hasattr(socket, 'default_value'):
        return socket.default_value
    return None


class NodeStatus(Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    DONE = "DONE"
    ERROR = "ERROR"


# Colour constants (RGBA 0-1) — soft, non-intrusive palette
_STATUS_COLORS = {
    NodeStatus.IDLE: None,
    NodeStatus.RUNNING: (0.85, 0.65, 0.15),   # soft yellow-orange
    NodeStatus.DONE: (0.2, 0.75, 0.3),        # soft green
    NodeStatus.ERROR: (0.8, 0.15, 0.15),      # red
}


def _set_node_status(node, status: NodeStatus):
    """Apply visual status feedback to a node."""
    color = _STATUS_COLORS.get(status)
    if color is None:
        node.use_custom_color = False
    else:
        node.use_custom_color = True
        node.color = color


def _restore_node_colors(tree, original_colors, error_nodes):
    """Timer callback: restore original category colors for non-error nodes.

    Error nodes stay red so the user can see which nodes failed.
    Implicitly returns None to unregister the one-shot timer.
    """
    for node in tree.nodes:
        if node in original_colors and node not in error_nodes:
            orig_color, orig_use_custom = original_colors[node]
            node.use_custom_color = orig_use_custom
            node.color = orig_color


def _set_scene_status(context, message: str):
    """Print a log line and mirror it into scene.qwen4_props.last_status.

    Guarantees the user always sees which step is running or failed,
    both in the console and in the N-panel / scene properties.
    """
    print(f"[Qwen4 Exec] {message}")
    scene = context.scene
    if scene is not None and hasattr(scene, 'qwen4_props'):
        scene.qwen4_props.last_status = message


def _build_dependency_graph(tree):
    """Build adjacency list: node → set of nodes it depends on (inputs from)."""
    deps = {}
    for node in tree.nodes:
        deps[node] = set()
        for inp in node.inputs:
            for link in inp.links:
                deps[node].add(link.from_node)
    return deps


def _topological_sort_dfs(tree):
    """DFS-based topological sort. Returns execution order (list of nodes)."""
    deps = _build_dependency_graph(tree)
    visited = set()
    temp_mark = set()
    order = []

    def dfs(node):
        if node in temp_mark:
            raise RuntimeError(f"Cycle detected at node: {node.name}")
        if node in visited:
            return
        temp_mark.add(node)
        for dep in deps.get(node, set()):
            dfs(dep)
        temp_mark.discard(node)
        visited.add(node)
        order.append(node)

    for node in tree.nodes:
        if node not in visited:
            dfs(node)

    return order


def execute_tree(tree, context=None):
    """Execute all nodes in the tree in topological order.

    Returns a list of (node_name, status, message) tuples.
    """
    if context is None:
        context = bpy.context

    results = []
    original_colors = {}  # Save original colors for restoration
    error_nodes = set()   # Track nodes that failed

    # Save original colors before execution
    for node in tree.nodes:
        original_colors[node] = (tuple(node.color), node.use_custom_color)

    # Reset all node statuses
    for node in tree.nodes:
        _set_node_status(node, NodeStatus.IDLE)

    _set_scene_status(
        context,
        f"Executing tree '{tree.name}' "
        f"({len(tree.nodes)} nodes, {len(tree.links)} links)",
    )

    try:
        execution_order = _topological_sort_dfs(tree)
        print(f"[Qwen4 Exec] Execution order: {[n.name for n in execution_order]}")
    except RuntimeError as e:
        # Cycle detected — mark all nodes as error
        for node in tree.nodes:
            _set_node_status(node, NodeStatus.ERROR)
        results.append(("__graph__", NodeStatus.ERROR, str(e)))
        _set_scene_status(context, f"ERROR: Cycle detected: {e}")
        return results

    for node in execution_order:
        _set_node_status(node, NodeStatus.RUNNING)
        _set_scene_status(context, f"Running: {node.name} ({node.bl_idname})")

        # Force UI update
        if context and context.window_manager:
            for win in context.window_manager.windows:
                for area in win.screen.areas:
                    area.tag_redraw()

        try:
            node.execute()
            _set_node_status(node, NodeStatus.DONE)
            results.append((node.name, NodeStatus.DONE, "OK"))
            _set_scene_status(context, f"✓ {node.name}: OK")
        except Exception:  # noqa: BLE001
            _set_node_status(node, NodeStatus.ERROR)
            error_nodes.add(node)
            tb = traceback.format_exc()
            results.append((node.name, NodeStatus.ERROR, tb[:500]))
            print(f"[Qwen4 Exec] ✗ Node '{node.name}' FAILED:\n{tb}")
            last_line = tb.strip().splitlines()[-1] if tb.strip() else "unknown error"
            _set_scene_status(context, f"✗ {node.name}: {last_line[:120]}")

    # Final UI redraw
    if context and context.window_manager:
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                area.tag_redraw()

    # Register one-shot timer to restore original colors after 1.5 seconds
    if original_colors:
        bpy.app.timers.register(
            lambda: _restore_node_colors(tree, original_colors, error_nodes),
            first_interval=1.5,
        )

    done_count = sum(1 for _, s, _ in results if s == NodeStatus.DONE)
    error_count = sum(1 for _, s, _ in results if s == NodeStatus.ERROR)
    _set_scene_status(
        context,
        f"Done: {done_count}/{len(results)} OK, {error_count} errors",
    )

    return results


# ---------------------------------------------------------------------------
# Operator: Run Graph
# ---------------------------------------------------------------------------

class Qwen4_OT_run_graph(bpy.types.Operator):
    """Execute the Qwen4 node graph in topological order."""
    bl_idname = "qwen4.run_graph"
    bl_label = "Run Qwen4 Graph"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    @classmethod
    def poll(cls, context):
        # Must have a Qwen4NodeTree accessible
        tree = _get_tree_from_context(context)
        return tree is not None

    def execute(self, context):
        tree = _get_tree_from_context(context)
        if tree is None:
            self.report({'ERROR'}, "No Qwen4NodeTree found")
            return {'CANCELLED'}

        results = execute_tree(tree, context)

        # Report summary
        done_count = sum(1 for _, s, _ in results if s == NodeStatus.DONE)
        error_count = sum(1 for _, s, _ in results if s == NodeStatus.ERROR)
        total = len(results)

        if error_count > 0:
            self.report({'WARNING'}, f"Graph: {done_count}/{total} OK, {error_count} errors")
        else:
            self.report({'INFO'}, f"Graph executed: {done_count}/{total} nodes OK")

        return {'FINISHED'}


def _get_tree_from_context(context):
    """Try to find the Qwen4NodeTree from the current context.

    Search order (works from ANY editor, incl. the VIEW_3D N-panel where
    context.space_data is a SpaceView3D, not a SpaceNodeEditor):
      1. scene.qwen4_props.tree_name  →  bpy.data.node_groups.get(...)
      2. context.space_data.node_tree (only when space_data is NODE_EDITOR)
      3. All screen areas of type NODE_EDITOR (area.spaces.active.node_tree)
      4. Any Qwen4NodeTree in bpy.data.node_groups
    """
    # Method 1: From scene property
    scene = context.scene
    if scene is not None and hasattr(scene, 'qwen4_props'):
        tree_name = scene.qwen4_props.tree_name
        tree = bpy.data.node_groups.get(tree_name)
        if tree and tree.bl_idname == "Qwen4NodeTree":
            print(f"[Qwen4 Exec] Tree found via scene property '{tree_name}'")
            return tree

    # Method 2: From active node editor (if space_data is NODE_EDITOR)
    space_data = getattr(context, 'space_data', None)
    tree = getattr(space_data, 'node_tree', None) if space_data is not None else None
    if tree and tree.bl_idname == "Qwen4NodeTree":
        print(f"[Qwen4 Exec] Tree found via context.space_data: '{tree.name}'")
        return tree

    # Method 3: Search all screen areas for NODE_EDITOR with Qwen4NodeTree
    if context.window:
        for area in context.window.screen.areas:
            if area.type == 'NODE_EDITOR':
                space = area.spaces.active
                tree = getattr(space, 'node_tree', None) if space else None
                if tree and tree.bl_idname == "Qwen4NodeTree":
                    print(f"[Qwen4 Exec] Tree found via screen area: '{tree.name}'")
                    return tree

    # Method 4: Search all node groups
    for tree in bpy.data.node_groups:
        if tree.bl_idname == "Qwen4NodeTree":
            print(f"[Qwen4 Exec] Tree found via bpy.data.node_groups: '{tree.name}'")
            return tree

    print("[Qwen4 Exec] No Qwen4NodeTree found in any context")
    return None


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4_OT_run_graph,
)