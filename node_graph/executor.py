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


# Colour constants (RGBA 0-1)
_STATUS_COLORS = {
    NodeStatus.IDLE: None,
    NodeStatus.RUNNING: (1.0, 0.8, 0.0),
    NodeStatus.DONE: (0.0, 0.8, 0.2),
    NodeStatus.ERROR: (0.9, 0.1, 0.1),
}


def _set_node_status(node, status: NodeStatus):
    """Apply visual status feedback to a node."""
    color = _STATUS_COLORS.get(status)
    if color is None:
        node.use_custom_color = False
    else:
        node.use_custom_color = True
        node.color = color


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

    # Reset all node statuses
    for node in tree.nodes:
        _set_node_status(node, NodeStatus.IDLE)

    try:
        execution_order = _topological_sort_dfs(tree)
    except RuntimeError as e:
        # Cycle detected — mark all nodes as error
        for node in tree.nodes:
            _set_node_status(node, NodeStatus.ERROR)
        results.append(("__graph__", NodeStatus.ERROR, str(e)))
        return results

    for node in execution_order:
        _set_node_status(node, NodeStatus.RUNNING)

        # Force UI update
        if context and context.window_manager:
            for win in context.window_manager.windows:
                for area in win.screen.areas:
                    area.tag_redraw()

        try:
            node.execute()
            _set_node_status(node, NodeStatus.DONE)
            results.append((node.name, NodeStatus.DONE, "OK"))
        except Exception:
            _set_node_status(node, NodeStatus.ERROR)
            tb = traceback.format_exc()
            results.append((node.name, NodeStatus.ERROR, tb[:500]))
            print(f"[Qwen4] Node '{node.name}' execution failed:\n{tb}")

    # Final UI redraw
    if context and context.window_manager:
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                area.tag_redraw()

    return results


# ---------------------------------------------------------------------------
# Operator: Run Graph
# ---------------------------------------------------------------------------

class Qwen4_OT_run_graph(bpy.types.Operator):
    """Execute the Qwen4 node graph in topological order."""
    bl_idname = "qwen4.run_graph"
    bl_label = "Run Qwen4 Graph"
    bl_options = {'REGISTER', 'UNDO'}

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
    """Try to find the Qwen4NodeTree from the current context."""
    # Method 1: From scene property
    scene = context.scene
    if hasattr(scene, 'qwen4_props'):
        tree_name = scene.qwen4_props.tree_name
        tree = bpy.data.node_groups.get(tree_name)
        if tree and tree.bl_idname == "Qwen4NodeTree":
            return tree

    # Method 2: From active node editor
    if context.space_data and hasattr(context.space_data, 'node_tree'):
        tree = context.space_data.node_tree
        if tree and tree.bl_idname == "Qwen4NodeTree":
            return tree

    # Method 3: Search all node groups
    for tree in bpy.data.node_groups:
        if tree.bl_idname == "Qwen4NodeTree":
            return tree

    return None


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4_OT_run_graph,
)