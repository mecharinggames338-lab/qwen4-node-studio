# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Undo/Redo history for node graphs.

Maintains per-tree past/future stacks of serialized snapshots (max 50 steps).
Snapshots are captured via a periodic timer that compares the current tree
state to the last recorded one, plus explicit calls before destructive
operators (load, auto-layout, paste-and-build, delete).

State model (three-pointer undo):
  - ``_present`` holds the serialized state of the tree as last recorded.
  - When the tree changes, the *previous* ``_present`` is pushed onto ``past``
    (this becomes the undo point) and ``_present`` is updated to the new state.
  - ``undo()`` pops from ``past``, pushes the current state onto ``future``.
  - ``redo()`` pops from ``future``, pushes the current state onto ``past``.

The module exposes:
  - ``GraphHistory``  — per-tree history manager
  - ``get_history(tree)`` — retrieve or create history for a tree
  - ``start_polling()`` / ``stop_polling()`` — timer lifecycle
  - ``snapshot_tree(tree)`` — force-capture current state
"""

from collections import deque

import bpy

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_HISTORY = 50
"""Maximum number of undo steps retained per tree."""

_POLL_INTERVAL = 0.5
"""Seconds between tree-state polls (timer interval)."""

# ---------------------------------------------------------------------------
# Lazy imports to break the circular dependency node_graph <-> ui
# ---------------------------------------------------------------------------


def _serialize(tree):
    """Serialize *tree* to a JSON-safe dict (lazy import)."""
    from ..ui.workspace_manager import _serialize_tree
    return _serialize_tree(tree)


def _deserialize(tree, data):
    """Rebuild *tree* from serialized *data* (lazy import)."""
    from ..ui.workspace_manager import _deserialize_tree
    return _deserialize_tree(tree, data)


# ---------------------------------------------------------------------------
# Per-tree history storage
# ---------------------------------------------------------------------------

_histories: dict = {}
"""Module-level registry: tree name -> GraphHistory instance."""


class GraphHistory:
    """Undo/redo stacks for a single Qwen4NodeTree.

    Snapshots are serialized dicts (same shape as save/load JSON).
    The ``past`` deque is capped at :data:`MAX_HISTORY` entries; the ``future``
    deque is cleared whenever a new change is recorded.
    """

    def __init__(self):
        self.past: deque = deque(maxlen=MAX_HISTORY)
        self.future: deque = deque()
        self._present: dict | None = None
        """Last serialized state used as the undo baseline."""
        self._suppress = False
        """When True, recording is a no-op (used during undo/redo)."""

    # -- snapshot management --------------------------------------------------

    def snapshot(self, tree):
        """Record the current tree state.

        First call establishes the baseline (no undo point created).
        Subsequent calls push the *previous* state onto ``past`` only when the
        tree actually changed, and clear the future stack (new branch).
        Returns True if an undo point was recorded.
        """
        if self._suppress:
            return False
        current = _serialize(tree)
        if self._present is None:
            self._present = current
            return False
        if current == self._present:
            return False
        self.past.append(self._present)
        self._present = current
        self.future.clear()
        
        # Cache validity is decided per-node by graph_cache.hash_node()
        # (RNA props + effective inputs); no whole-tree invalidation needed.
        
        return True

    # -- undo / redo -----------------------------------------------------------

    def undo(self, tree):
        """Restore the previous state. Returns True if an undo was performed."""
        if not self.past:
            return False
        current = _serialize(tree)
        self.future.append(current)
        data = self.past.pop()
        self._suppress = True
        try:
            _deserialize(tree, data)
        finally:
            self._suppress = False
        self._present = data
        
        # Invalidate cache on undo
        from . import graph_cache
        graph_cache.invalidate(tree)
        
        _tag_redraw()
        return True

    def redo(self, tree):
        """Restore the next (redo) state. Returns True if a redo was performed."""
        if not self.future:
            return False
        current = _serialize(tree)
        self.past.append(current)
        data = self.future.pop()
        self._suppress = True
        try:
            _deserialize(tree, data)
        finally:
            self._suppress = False
        self._present = data
        
        # Invalidate cache on redo
        from . import graph_cache
        graph_cache.invalidate(tree)
        
        _tag_redraw()
        return True

    # -- queries --------------------------------------------------------------

    def can_undo(self):
        return len(self.past) > 0

    def can_redo(self):
        return len(self.future) > 0

    def clear(self):
        """Drop all history (called when tree is removed or addon unregisters)."""
        self.past.clear()
        self.future.clear()
        self._present = None
        
        # Invalidate all caches (tree is being removed)
        from . import graph_cache
        graph_cache.invalidate_all()


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def get_history(tree) -> GraphHistory | None:
    """Return the :class:`GraphHistory` for *tree*, creating it if needed."""
    if tree is None:
        return None
    key = tree.name
    if key not in _histories:
        _histories[key] = GraphHistory()
    return _histories[key]


def snapshot_tree(tree):
    """Force-capture the current state of *tree* into its history."""
    h = get_history(tree)
    if h is not None:
        h.snapshot(tree)


def clear_all_histories():
    """Remove all stored histories (idempotent, safe for unregister)."""
    _histories.clear()


def _tag_redraw():
    """Tag Node Editor areas for redraw (best-effort, safe in background)."""
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'NODE_EDITOR':
                    area.tag_redraw()
    except Exception:  # noqa: BLE001, S110
        pass


# ---------------------------------------------------------------------------
# Timer-based polling (dirty check)
# ---------------------------------------------------------------------------

_timer_registered = False


def _poll_trees():
    """Timer callback: check all Qwen4 trees for changes and record undo points."""
    alive = set()
    for tree in bpy.data.node_groups:
        if tree.bl_idname != "Qwen4NodeTree":
            continue
        alive.add(tree.name)
        h = get_history(tree)
        if h is None:
            continue
        if h._suppress:
            continue
        h.snapshot(tree)
    # Prune histories for trees that no longer exist
    for key in list(_histories.keys()):
        if key not in alive:
            del _histories[key]
    # Continue polling
    return _POLL_INTERVAL


def start_polling():
    """Register the periodic tree-change poller (idempotent)."""
    global _timer_registered
    if _timer_registered:
        return
    try:
        bpy.app.timers.register(_poll_trees, first_interval=_POLL_INTERVAL)
        _timer_registered = True
    except Exception:  # noqa: BLE001, S110
        pass


def stop_polling():
    """Unregister the periodic tree-change poller (idempotent)."""
    global _timer_registered
    if not _timer_registered:
        return
    try:
        bpy.app.timers.unregister(_poll_trees)
    except Exception:  # noqa: BLE001, S110
        pass
    _timer_registered = False