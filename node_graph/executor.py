# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Graph executor.

Performs DFS topological sort and executes nodes in dependency order.
Visual feedback is delegated to :mod:`.node_status`, which paints the node
border via ``use_custom_color`` and persists the state for the in-node
indicator:
  IDLE    → default (no custom colour)
  RUNNING → soft yellow-orange (0.85, 0.65, 0.15)
  DONE    → soft green          (0.2, 0.75, 0.3)
  ERROR   → red                 (0.8, 0.15, 0.15)
"""

import os
import tempfile
import time
import traceback

import bpy

from . import graph_cache, node_status
from .node_status import NodeStatus
from .reroute import is_reroute, resolve_reroute_source

# ---------------------------------------------------------------------------
# Pre-run scene backup (safety net — v5.0 Asset & Safety Suite)
# ---------------------------------------------------------------------------

BACKUP_FILENAME = "qwen4_pre_run_backup.blend"


def get_backup_path():
    """Backup location: next to the saved .blend, else the system temp dir."""
    if bpy.data.filepath:
        return os.path.join(
            os.path.dirname(bpy.data.filepath), BACKUP_FILENAME)
    return os.path.join(tempfile.gettempdir(), BACKUP_FILENAME)


def backup_scene():
    """Save a copy of the current scene as the pre-run backup (non-fatal).

    Uses ``save_as_mainfile(copy=True)`` so the user's current file remains
    the main file. Returns the backup path, or None on failure.
    """
    path = get_backup_path()
    try:
        bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
        print(f"[Qwen4 Exec] Pre-run backup saved: {path}")
        return path
    except Exception as exc:  # noqa: BLE001
        print(f"[Qwen4 Exec] Pre-run backup failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Socket value helpers (for object reference passing)
# ---------------------------------------------------------------------------

def _get_socket_value(socket):
    """Read effective value: linked output first, else own default.
    
    Handles both string and object sockets correctly. Links that originate
    from a ``NodeReroute`` bend point are resolved through to the real source
    socket (see :func:`.reroute.resolve_reroute_source`).
    """
    if socket is None:
        return None
    
    # If socket has links, get value from the linked output
    if socket.links:
        from_socket = resolve_reroute_source(socket.links[0])
        if from_socket is None:
            return None
        # Check if it's an object socket
        if hasattr(from_socket, 'default_value'):
            return from_socket.default_value
        return None
    
    # Otherwise, use the socket's own default value
    if hasattr(socket, 'default_value'):
        return socket.default_value
    return None


def _is_frame(node):
    """True for NodeFrame nodes — visual grouping only, never executed."""
    return node.bl_idname == "NodeFrame"


def _is_reroute(node):
    """True for NodeReroute nodes — pure wire bend points, never executed."""
    return is_reroute(node)


def _set_node_status(node, status):
    """Persist *status* on *node* and paint the matching border colour.

    Any non-ERROR status also clears the stored error message, so a stale
    error box never lingers while a node is re-running. ERROR sites must
    call :func:`node_status.set_error` *after* this helper.
    """
    node_status.set_status(node, status)
    if status != NodeStatus.ERROR:
        node_status.set_error(node, "")
    color = node_status.STATUS_COLORS.get(status)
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
        if _is_frame(node):
            continue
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
    """Build adjacency list: node → set of nodes it depends on (inputs from).

    Links that pass through ``NodeReroute`` bend points are resolved through
    to the real source node, so a reroute never becomes a dependency itself
    (it has no ``execute()`` and carries no data).
    """
    deps = {}
    for node in tree.nodes:
        if _is_frame(node):
            continue
        deps[node] = set()
        for inp in node.inputs:
            for link in inp.links:
                src = resolve_reroute_source(link)
                src_node = src.node if src is not None else link.from_node
                if not _is_reroute(src_node):
                    deps[node].add(src_node)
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
        if _is_frame(node) or _is_reroute(node):
            continue
        if node not in visited:
            dfs(node)

    return order


def _topological_sort_subset(tree, nodes):
    """DFS topological sort restricted to *nodes* (intra-subset deps only).

    Same algorithm as :func:`_topological_sort_dfs` but only considers links
    whose both ends belong to *nodes*, so a sub-graph can be executed without
    dragging in the rest of the tree. Links crossing ``NodeReroute`` bend
    points are resolved to their real source node before the membership test.
    """
    node_set = {
        n for n in nodes
        if not _is_frame(n) and not _is_reroute(n)
    }
    deps = {}
    for node in node_set:
        deps[node] = set()
        for inp in node.inputs:
            for link in inp.links:
                src = resolve_reroute_source(link)
                src_node = src.node if src is not None else link.from_node
                if src_node in node_set:
                    deps[node].add(src_node)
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

    for node in node_set:
        if node not in visited:
            dfs(node)

    return order


def _collect_subgraph_nodes(node):
    """Return *node* plus every ancestor reachable through input links.

    Used by "Run Selected Node": the selected node together with the whole
    sub-graph feeding into it (transitively via ``link.from_node``). Links
    crossing ``NodeReroute`` bend points are resolved to the real source node.
    """
    result = []
    seen = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        result.append(current)
        for inp in current.inputs:
            for link in inp.links:
                src = resolve_reroute_source(link)
                src_node = src.node if src is not None else link.from_node
                if _is_reroute(src_node):
                    continue
                if src_node not in seen:
                    stack.append(src_node)
    return result


def execute_tree(tree, context=None):
    """Execute all nodes in the tree in topological order.

    Returns a list of (node_name, status, message) tuples.
    """
    if context is None:
        context = bpy.context

    results = []
    original_colors = {}  # Save original colors for restoration
    error_nodes = set()   # Track nodes that failed

    # Save original colors before execution (frames keep their stage colour)
    for node in tree.nodes:
        if _is_frame(node) or _is_reroute(node):
            continue
        original_colors[node] = (tuple(node.color), node.use_custom_color)

    # Reset all node state (status, error, previews) before a fresh run
    for node in tree.nodes:
        if _is_frame(node) or _is_reroute(node):
            continue
        node_status.clear_node_state(node)
        _set_node_status(node, NodeStatus.IDLE)

    exec_nodes = [n for n in tree.nodes if not _is_frame(n) and not _is_reroute(n)]
    _set_scene_status(
        context,
        f"Executing tree '{tree.name}' "
        f"({len(exec_nodes)} nodes, {len(tree.links)} links)",
    )

    try:
        execution_order = _topological_sort_dfs(tree)
        print(f"[Qwen4 Exec] Execution order: {[n.name for n in execution_order]}")
    except RuntimeError as e:
        # Cycle detected — mark all nodes as error and invalidate cache
        graph_cache.invalidate(tree)
        for node in exec_nodes:
            _set_node_status(node, NodeStatus.ERROR)
            node_status.set_error(node, str(e))
        results.append(("__graph__", NodeStatus.ERROR, str(e)))
        _set_scene_status(context, f"ERROR: Cycle detected: {e}")
        return results

    # Cache-aware execution loop
    cache_hits = 0
    hash_memo = {}  # shared across the run for efficient recursive hashing
    for node in execution_order:
        # Reroute bend points carry no data and have no execute() — skip them.
        if _is_reroute(node):
            continue
        # Check cache for hit (hash-verified against the node's current state)
        cached_entry = graph_cache.get_cached_if_valid(tree, node, memo=hash_memo)
        if cached_entry:
            # Cache hit: restore outputs and skip execution
            graph_cache.restore(node, cached_entry)
            _set_node_status(node, NodeStatus.DONE)
            node_status.set_timing(node, 0.0, cached=True)
            results.append((node.name, NodeStatus.DONE, "Cached (0.00s)"))
            _set_scene_status(context, f"↩ {node.name}: Cached (0.00s)")
            cache_hits += 1
            continue
        
        # Cache miss: execute node
        _set_node_status(node, NodeStatus.RUNNING)
        _set_scene_status(context, f"Running: {node.name} ({node.bl_idname})")

        # Force UI update
        if context and context.window_manager:
            for win in context.window_manager.windows:
                for area in win.screen.areas:
                    area.tag_redraw()

        t0 = time.perf_counter()
        try:
            node.execute()
            elapsed = time.perf_counter() - t0
            _set_node_status(node, NodeStatus.DONE)
            node_status.set_timing(node, elapsed, cached=False)
            results.append((node.name, NodeStatus.DONE, f"Done ({elapsed:.2f}s)"))
            _set_scene_status(context, f"✓ {node.name}: Done ({elapsed:.2f}s)")
            
            # Snapshot for cache (only if node should be cached)
            if graph_cache.should_cache(node):
                entry = graph_cache.snapshot(node)
                if entry:
                    graph_cache.store_cached(tree, node, entry)
        except Exception:  # noqa: BLE001
            _set_node_status(node, NodeStatus.ERROR)
            error_nodes.add(node)
            tb = traceback.format_exc()
            node_status.set_error(node, tb)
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
    cache_msg = f", {cache_hits} cached" if cache_hits > 0 else ""
    _set_scene_status(
        context,
        f"Done: {done_count}/{len(results)} OK, {error_count} errors{cache_msg}",
    )

    return results


# ---------------------------------------------------------------------------
# Non-blocking graph runner (timer-driven, UI-friendly)
# ---------------------------------------------------------------------------

class GraphRunner:
    """Non-blocking, timer-driven graph executor.

    Runs the node graph without freezing Blender's UI:

    * Network (LLM) calls are executed in a background thread via
      :class:`~.llm_client.AsyncLLMTask`; the HTTP request never blocks the
      main thread.
    * All bpy work (``exec()``, socket writes, scene updates) stays on the
      main thread, driven by ``bpy.app.timers.register(..., first_interval=0.1)``.
    * While a background request is in flight the N-panel / status shows
      ``"Qwen4 думает... (X.Xс)"`` and the UI is redrawn every tick.
    * ``is_running`` (mirrored into ``scene.qwen4_props.is_running``) guards
      against double-launch.

    Node logic is shared with the synchronous path: network nodes expose an
    ``async_run()`` generator that yields ``AsyncLLMTask`` objects; this runner
    drives that generator, waiting on each task in a background thread.
    """

    def __init__(self, tree, scene, nodes=None):
        self.tree = tree
        self.scene = scene
        # Optional subset of nodes to execute (e.g. "Run Selected Node" and
        # its ancestors). When None the whole tree is executed.
        self.nodes_subset = nodes
        self.order = []
        self.index = 0
        self.gen = None            # current node generator (or None)
        self.waiting_task = None   # AsyncLLMTask currently in flight (or None)
        self.results = []
        self.original_colors = {}
        self.error_nodes = set()
        self.is_running = False

    # -- public API ---------------------------------------------------------

    def start(self):
        """Validate, snapshot state and kick off the timer loop.

        Returns True if execution started, False on a cycle / invalid graph.
        When ``nodes_subset`` is set only those nodes (and their intra-subset
        dependencies) are executed — used by "Run Selected Node".
        """
        target_nodes = (
            self.nodes_subset if self.nodes_subset is not None
            else list(self.tree.nodes)
        )
        target_nodes = [n for n in target_nodes if not _is_frame(n)]
        self.original_colors = {}
        for node in target_nodes:
            self.original_colors[node] = (
                tuple(node.color), node.use_custom_color)
            node_status.clear_node_state(node)
            _set_node_status(node, NodeStatus.IDLE)

        try:
            if self.nodes_subset is not None:
                self.order = _topological_sort_subset(
                    self.tree, self.nodes_subset)
            else:
                self.order = _topological_sort_dfs(self.tree)
        except RuntimeError as exc:
            for node in target_nodes:
                _set_node_status(node, NodeStatus.ERROR)
                node_status.set_error(node, str(exc))
            self._set_status(f"ERROR: Cycle detected: {exc}", print_log=True)
            return False

        self.index = 0
        self.results = []
        self._hash_memo = {}  # shared recursive-hash memo for this run
        self.error_nodes = set()
        self.gen = None
        self.waiting_task = None
        self.is_running = True
        self._set_scene_running(True)
        if self.nodes_subset is not None:
            scope = f"subgraph ({len(self.order)} nodes)"
        else:
            scope = (
                f"{len(target_nodes)} nodes, "
                f"{len(self.tree.links)} links"
            )
        self._set_status(
            f"Executing tree '{self.tree.name}' ({scope})",
            print_log=True,
        )
        # Safety net: snapshot the scene before any node can mutate it.
        props = (
            getattr(self.scene, "qwen4_props", None) if self.scene else None
        )
        if props is not None and getattr(props, "auto_backup", False):
            backup_scene()
        self._tag_redraw()
        bpy.app.timers.register(self._tick, first_interval=0.1)
        return True

    # -- timer loop ---------------------------------------------------------

    def _tick(self):
        """``bpy.app.timers`` callback. Returns the next interval or None."""
        if not self.is_running:
            return None
        try:
            self._process()
        except Exception:  # noqa: BLE001
            print(f"[Qwen4 Exec] Runner error:\n{traceback.format_exc()}")
            self._finalize()
            return None
        return 0.1 if self.is_running else None

    def _process(self):
        """Advance the state machine until blocked on a network task or done."""
        while self.is_running:
            # Case A: a network request is in flight
            if self.waiting_task is not None:
                if not self.waiting_task.done:
                    self._update_thinking_status()
                    return  # blocked; resume on the next tick
                completed = self.waiting_task
                self.waiting_task = None
                self._pump_generator(completed)
                continue

            # Case B: generator active but no task pending -> it finished
            # (defensive; the pump helpers normally close the node themselves)
            if self.gen is not None:
                self._finish_node()
                continue

            # Case C: no generator -> start the next node
            if self.index >= len(self.order):
                self._finalize()
                return

            # Check cache for hit (hash-verified against the node's state)
            node = self.order[self.index]
            cached_entry = graph_cache.get_cached_if_valid(
                self.tree, node, memo=self._hash_memo)
            if cached_entry:
                # Cache hit: restore outputs and skip execution
                graph_cache.restore(node, cached_entry)
                self._record_result(node, NodeStatus.DONE, "OK (cached)")
                self._set_status(f"↩ {node.name}: skipped (cached)", print_log=True)
                self.index += 1
                continue
            
            self._begin_node()
            # _begin_node either sets waiting_task (network node) or finishes
            # the node synchronously; the loop re-evaluates the state above.

    # -- node lifecycle -----------------------------------------------------

    def _begin_node(self):
        node = self.order[self.index]
        _set_node_status(node, NodeStatus.RUNNING)
        self._set_status(
            f"Running: {node.name} ({node.bl_idname})", print_log=True)
        self._tag_redraw()

        if hasattr(node, "async_run"):
            self.gen = node.async_run()
            self._pump_generator(None)
        else:
            try:
                node.execute()
                self._record_result(node, NodeStatus.DONE, "OK")
                
                # Snapshot for cache (only if node should be cached)
                if graph_cache.should_cache(node):
                    entry = graph_cache.snapshot(node)
                    if entry:
                        graph_cache.store_cached(self.tree, node, entry)
            except Exception:  # noqa: BLE001
                self._record_node_error()
            self.gen = None
            self.index += 1

    def _pump_generator(self, completed_task):
        """Advance the current generator and start the next network task.

        ``completed_task`` is None for the first pump (uses ``next()``); for
        subsequent pumps it is the finished :class:`AsyncLLMTask` sent back
        into the generator (uses ``send()``).
        """
        try:
            if completed_task is None:
                task = next(self.gen)
            else:
                task = self.gen.send(completed_task)
            self.waiting_task = task
            task.start()
        except StopIteration:
            self._finish_node()
        except Exception:  # noqa: BLE001
            self._record_node_error()
            self.gen = None
            self.waiting_task = None
            self.index += 1

    def _finish_node(self):
        node = self.order[self.index]
        _set_node_status(node, NodeStatus.DONE)
        self._record_result(node, NodeStatus.DONE, "OK")
        
        # Snapshot for cache (only if node should be cached)
        if graph_cache.should_cache(node):
            entry = graph_cache.snapshot(node)
            if entry:
                graph_cache.store_cached(self.tree, node, entry)
        
        self.gen = None
        self.index += 1

    def _record_result(self, node, status, message):
        self.results.append((node.name, status, message))

    def _record_node_error(self):
        node = self.order[self.index]
        _set_node_status(node, NodeStatus.ERROR)
        self.error_nodes.add(node)
        tb = traceback.format_exc()
        node_status.set_error(node, tb)
        self.results.append((node.name, NodeStatus.ERROR, tb[:500]))
        print(f"[Qwen4 Exec] Node '{node.name}' FAILED:\n{tb}")

    # -- finalize -----------------------------------------------------------

    def _finalize(self):
        self.is_running = False
        self._set_scene_running(False)
        done_count = sum(1 for _, s, _ in self.results if s == NodeStatus.DONE)
        error_count = sum(1 for _, s, _ in self.results if s == NodeStatus.ERROR)
        self._set_status(
            f"Done: {done_count}/{len(self.results)} OK, {error_count} errors",
            print_log=True,
        )
        self._tag_redraw()
        if self.original_colors:
            bpy.app.timers.register(
                lambda: _restore_node_colors(
                    self.tree, self.original_colors, self.error_nodes),
                first_interval=1.5,
            )

    # -- status / UI helpers -------------------------------------------------

    def _set_status(self, message, print_log=False):
        if print_log:
            print(f"[Qwen4 Exec] {message}")
        if self.scene is not None and hasattr(self.scene, "qwen4_props"):
            self.scene.qwen4_props.last_status = message

    def _update_thinking_status(self):
        elapsed = self.waiting_task.elapsed if self.waiting_task else 0.0
        self._set_status(f"Qwen4 думает... ({elapsed:.1f}с)")
        self._tag_redraw()

    def _set_scene_running(self, running):
        if self.scene is not None and hasattr(self.scene, "qwen4_props"):
            self.scene.qwen4_props.is_running = running

    def _tag_redraw(self):
        wm = bpy.context.window_manager
        if wm is None:
            return
        for win in wm.windows:
            for area in win.screen.areas:
                area.tag_redraw()


# ---------------------------------------------------------------------------
# Operator: Run Graph
# ---------------------------------------------------------------------------

class Qwen4_OT_run_graph(bpy.types.Operator):
    """Execute the Qwen4 node graph in topological order (non-blocking)."""
    bl_idname = "qwen4.run_graph"
    bl_label = "Run Qwen4 Graph"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012
    
    force: bpy.props.BoolProperty(
        name="Force",
        description="Bypass cache and re-execute all nodes",
        default=False,
    )

    @classmethod
    def poll(cls, context):
        # Must have a Qwen4NodeTree accessible and not already running
        tree = _get_tree_from_context(context)
        if tree is None:
            return False
        scene = getattr(context, "scene", None)
        props = getattr(scene, "qwen4_props", None) if scene is not None else None
        return not (props is not None and props.is_running)

    def execute(self, context):
        tree = _get_tree_from_context(context)
        if tree is None:
            self.report({'ERROR'}, "No Qwen4NodeTree found")
            return {'CANCELLED'}

        scene = getattr(context, "scene", None)
        props = getattr(scene, "qwen4_props", None) if scene is not None else None

        # Guard against double-launch (poll covers the UI button; this also
        # covers programmatic calls).
        if props is not None and props.is_running:
            self.report({'WARNING'}, "Graph is already running")
            return {'CANCELLED'}
        
        # Invalidate cache if force is True
        if self.force:
            graph_cache.invalidate(tree)

        runner = GraphRunner(tree, scene)
        if not runner.start():
            # start() already reported the cycle error via last_status
            self.report({'ERROR'}, "Cycle detected in node graph")
            return {'CANCELLED'}

        self.report({'INFO'}, "Graph execution started (non-blocking)")
        return {'FINISHED'}


class Qwen4_OT_run_selected(bpy.types.Operator):
    """Execute the active node and all its ancestors (non-blocking).

    Mirrors ComfyUI's "run to selected node": only the selected node and the
    sub-graph feeding into it (via input links) are executed, leaving the rest
    of the tree untouched.
    """
    bl_idname = "qwen4.run_selected"
    bl_label = "Run Selected Node"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012
    
    force: bpy.props.BoolProperty(
        name="Force",
        description="Bypass cache and re-execute all nodes",
        default=False,
    )

    @classmethod
    def poll(cls, context):
        tree = _get_tree_from_context(context)
        if tree is None or tree.nodes.active is None:
            return False
        scene = getattr(context, "scene", None)
        props = (
            getattr(scene, "qwen4_props", None) if scene is not None else None)
        return not (props is not None and props.is_running)

    def execute(self, context):
        tree = _get_tree_from_context(context)
        if tree is None:
            self.report({'ERROR'}, "No Qwen4NodeTree found")
            return {'CANCELLED'}

        active = tree.nodes.active
        if active is None:
            self.report({'WARNING'}, "No active node selected")
            return {'CANCELLED'}
        if active.bl_idname == "NodeFrame":
            self.report(
                {'WARNING'},
                "Cannot run a frame — select a functional node inside it",
            )
            return {'CANCELLED'}

        scene = getattr(context, "scene", None)
        props = (
            getattr(scene, "qwen4_props", None) if scene is not None else None)
        if props is not None and props.is_running:
            self.report({'WARNING'}, "Graph is already running")
            return {'CANCELLED'}
        
        # Invalidate cache if force is True
        if self.force:
            graph_cache.invalidate(tree)

        subgraph = _collect_subgraph_nodes(active)
        runner = GraphRunner(tree, scene, nodes=subgraph)
        if not runner.start():
            self.report({'ERROR'}, "Cycle detected in node subgraph")
            return {'CANCELLED'}

        self.report(
            {'INFO'},
            f"Running subgraph of {len(subgraph)} node(s) "
            f"up to '{active.name}'",
        )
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
    Qwen4_OT_run_selected,
)