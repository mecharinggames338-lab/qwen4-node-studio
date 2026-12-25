# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Graph execution cache.

Caches unchanged node branches to skip re-execution on repeated runs.
Uses per-node RNA-param + effective-input hashing with skip-on-hit logic.

Cache key: hash of (node RNA properties + effective input values + LLM endpoint)
Cache value: (hash, outputs, previews) tuple

Invalidation:
  - After tree deserialization (load)
  - After undo/redo
  - After structural edits (node add/remove, link changes)
  - On force run (bypass cache)
"""

import hashlib
import json

from . import node_status
from .llm_client import resolve_llm_endpoint, store_code_for_transfer
from .reroute import is_reroute, resolve_reroute_source

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SKIP_NODE_PROPS = {
    'name', 'label', 'location', 'location_absolute', 'width', 'height',
    'color', 'use_custom_color', 'dimensions', 'type', 'select', 'hide',
    'mute', 'lock', 'parent', 'warning_propagation', 'inputs',
    'outputs', 'internal_links', 'bl_idname', 'bl_label',
    'last_error', 'attempts_used',
    # Cache-specific props (not part of node logic)
    '_q4_status', '_q4_error', '_q4_preview_text', '_q4_preview_image',
    '_q4_time', '_q4_time_cached',
    'bridge_running', 'is_running',
}

NEVER_CACHE = {
    'Qwen4NodeSceneContext',
    'Qwen4NodeViewportVision',
    'Qwen4NodeReferenceImage',
    'Qwen4NodeMultiViewVision',
    'Qwen4NodeImagePreview',
    'Qwen4NodeSelectObject',
}
"""Node types that must always execute (scene-dependent, non-deterministic)."""

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_cache: dict = {}
"""Module-level registry: tree_name -> {node_name: (hash, outputs, previews)}"""


def invalidate(tree):
    """Clear cache for *tree* (called after structural changes)."""
    if tree is None:
        return
    key = tree.name
    _cache.pop(key, None)


def invalidate_all():
    """Clear entire cache (called on addon unregister)."""
    _cache.clear()


# ---------------------------------------------------------------------------
# Hashing helpers
# ---------------------------------------------------------------------------


def _get_socket_value(socket):
    """Read effective value: linked output first, else own default.

    Links that originate from a ``NodeReroute`` bend point are resolved
    through to the real source socket (see :func:`.reroute.resolve_reroute_source`).
    """
    if socket is None:
        return ""
    if socket.links:
        from_socket = resolve_reroute_source(socket.links[0])
        # Virtual / data sockets lack default_value; guard against AttributeError.
        if from_socket is not None and hasattr(from_socket, "default_value"):
            return from_socket.default_value
        return ""
    if hasattr(socket, "default_value"):
        return socket.default_value
    return ""


def _hash_socket(socket):
    """Hash a socket's effective value (handles object sockets specially)."""
    if socket is None:
        return ""
    
    # Object sockets: hash by object name/pointer + relevant transform
    if hasattr(socket, 'default_value') and socket.default_value is not None:
        val = socket.default_value
        # Check if it's an object (bpy.types.Object)
        if hasattr(val, 'name') and hasattr(val, 'type'):
            # It's a Blender object - hash by name + transform
            try:
                obj_hash = hashlib.sha256(
                    f"{val.name}:{val.type}:{val.location[0]:.3f}:{val.location[1]:.3f}:{val.location[2]:.3f}".encode()
                ).hexdigest()[:16]
                return f"obj:{obj_hash}"
            except (AttributeError, TypeError):
                pass
    
    # String/numeric socket: hash the value
    val = _get_socket_value(socket)
    if val is None:
        return ""
    return str(val)


def _hash_node_rna(node):
    """Hash all settable scalar RNA properties of *node*."""
    props = {}
    for prop in node.bl_rna.properties:
        name = prop.identifier
        if name in _SKIP_NODE_PROPS or prop.is_readonly:
            continue
        ptype = prop.type
        if ptype not in ('BOOLEAN', 'INT', 'FLOAT', 'STRING', 'ENUM'):
            continue
        try:
            value = getattr(node, name)
        except Exception:  # noqa: BLE001, S112
            continue
        try:
            if ptype == 'BOOLEAN':
                props[name] = bool(value)
            elif ptype == 'INT':
                props[name] = int(value)
            elif ptype == 'FLOAT':
                props[name] = float(value)
            else:  # STRING / ENUM
                props[name] = str(value)
        except (TypeError, ValueError):
            continue
    return props


def _hash_effective_inputs(node, memo=None, visiting=None):
    """Hash all effective input values (linked or default).
    
    Args:
        node: The node to hash inputs for.
        memo: Optional dict for memoizing hash_node results (node_name -> hash).
        visiting: Optional set for cycle detection (node_names currently being hashed).
    """
    if memo is None:
        memo = {}
    if visiting is None:
        visiting = set()
    
    inputs = {}
    for socket in node.inputs:
        if socket.links:
            # Linked input: hash the source node's output. Links crossing a
            # NodeReroute bend point are resolved to the real source node, so
            # the hash reflects the true data flow (reroute moves never
            # invalidate the cache, and reroute chains never break it).
            link = socket.links[0]
            from_socket = resolve_reroute_source(link)
            from_node = from_socket.node if from_socket is not None else link.from_node
            if is_reroute(from_node):
                # Unresolvable reroute chain: fall back to the raw link.
                from_node = link.from_node
                from_socket = link.from_socket
            # Recursively hash the source node with cycle guard
            source_hash = hash_node(from_node, memo=memo, visiting=visiting)
            inputs[socket.name] = f"link:{source_hash}:{_hash_socket(from_socket)}"
        else:
            # Unlinked input: hash the default value
            inputs[socket.name] = _hash_socket(socket)
    return inputs


def hash_node(node, memo=None, visiting=None):
    """Compute cache key for *node*.
    
    Returns a hex digest string combining:
      - Node RNA properties (all settable scalars)
      - Effective input values (recursive)
      - LLM endpoint (api_url, model_name) for AI nodes
    
    Args:
        node: The node to hash.
        memo: Optional dict for memoizing hash results (node_name -> hash).
        visiting: Optional set for cycle detection (node_names currently being hashed).
    """
    if node is None:
        return ""
    
    # Never cache certain node types
    if node.bl_idname in NEVER_CACHE:
        return ""
    
    # Skip frames
    if node.bl_idname == "NodeFrame":
        return ""
    
    # Skip reroute bend points (never executed, never cached)
    if is_reroute(node):
        return ""
    
    # Cycle detection
    if visiting is None:
        visiting = set()
    if memo is None:
        memo = {}
    
    node_key = node.name
    if node_key in visiting:
        # Cycle detected - return a placeholder hash
        return "cycle_detected"
    
    # Check memo
    if node_key in memo:
        return memo[node_key]
    
    visiting.add(node_key)
    
    # Build hash components
    rna_props = _hash_node_rna(node)
    effective_inputs = _hash_effective_inputs(node, memo=memo, visiting=visiting)
    
    # Add LLM endpoint salt for AI nodes
    llm_salt = ""
    if hasattr(node, 'api_url') or hasattr(node, 'model_name'):
        try:
            api_url, model_name = resolve_llm_endpoint(node)
            llm_salt = f"{api_url}:{model_name}"
        except Exception:  # noqa: BLE001, S110
            # LLM endpoint resolution failed; use empty salt (non-critical)
            pass
    
    # Combine into a single hash
    hash_data = {
        'rna': rna_props,
        'inputs': effective_inputs,
        'llm': llm_salt,
    }
    hash_str = json.dumps(hash_data, sort_keys=True, ensure_ascii=False)
    result = hashlib.sha256(hash_str.encode('utf-8')).hexdigest()
    
    # Store in memo and remove from visiting
    memo[node_key] = result
    visiting.discard(node_key)
    
    return result


# ---------------------------------------------------------------------------
# Snapshot / Restore
# ---------------------------------------------------------------------------


def snapshot(node):
    """Capture current outputs and previews for *node*.
    
    Returns (hash, outputs, previews) tuple or None if node should not be cached.
    """
    if node is None:
        return None
    
    cache_key = hash_node(node)
    if not cache_key:
        return None
    
    # Capture outputs (text/image previews)
    outputs = {}
    previews = {}
    
    # Text preview
    text_preview = node_status.get_preview_text(node)
    if text_preview:
        previews['text'] = text_preview
    
    # Image preview
    image_preview = node_status.get_preview_image(node)
    if image_preview:
        previews['image'] = image_preview
    
    # Code outputs (for replay via store_code_for_transfer)
    # Check if node has code output sockets
    for socket in node.outputs:
        if socket.name == 'code' or socket.name == 'Code':
            # This node produces code - capture it
            code_value = _get_socket_value(socket)
            if code_value:
                outputs['code'] = code_value
    
    return (cache_key, outputs, previews)


def restore(node, entry):
    """Restore cached outputs and previews for *node*.
    
    *entry* is a (hash, outputs, previews) tuple from :func:`snapshot`.
    
    Replays:
      1. store_code_for_transfer for code outputs
      2. set_preview_text / set_preview_image
      3. set_status(DONE)
    """
    if node is None or entry is None:
        return
    
    _cache_key, outputs, previews = entry
    
    # Replay code outputs
    if 'code' in outputs:
        code = outputs['code']
        # Store code for transfer (downstream nodes can resolve it)
        store_code_for_transfer(code)
    
    # Restore previews
    if 'text' in previews:
        node_status.set_preview_text(node, previews['text'])
    if 'image' in previews:
        node_status.set_preview_image(node, previews['image'])
    
    # Set status to DONE
    node_status.set_status(node, node_status.NodeStatus.DONE)


def get_cached(tree, node):
    """Look up cache entry for *node* in *tree*.
    
    Returns (hash, outputs, previews) tuple if cache hit, None otherwise.
    """
    if tree is None or node is None:
        return None
    
    tree_key = tree.name
    if tree_key not in _cache:
        return None
    
    node_key = node.name
    if node_key not in _cache[tree_key]:
        return None
    
    return _cache[tree_key][node_key]


def get_cached_if_valid(tree, node, memo=None):
    """Return the cache entry only if the node's current hash matches.

    Unlike :func:`get_cached`, this verifies the stored hash against the
    node's *current* hash (RNA properties + effective inputs + LLM endpoint)
    before reporting a hit. Returns None on a miss — no entry, a stale
    entry, or a node type that must never be cached. A stale entry is
    dropped so the next :func:`store_cached` replaces it.

    *memo* is an optional dict shared across a whole run to memoize the
    recursive :func:`hash_node` results (see :func:`hash_node`).
    """
    if tree is None or node is None:
        return None
    if not should_cache(node):
        return None
    tree_cache = _cache.get(tree.name)
    if not tree_cache:
        return None
    node_key = node.name
    entry = tree_cache.get(node_key)
    if entry is None:
        return None
    if entry[0] != hash_node(node, memo=memo):
        # Stale entry: the node changed since it was cached. Drop it.
        tree_cache.pop(node_key, None)
        return None
    return entry


def store_cached(tree, node, entry):
    """Store cache entry for *node* in *tree*.
    
    *entry* is a (hash, outputs, previews) tuple from :func:`snapshot`.
    """
    if tree is None or node is None or entry is None:
        return
    
    tree_key = tree.name
    if tree_key not in _cache:
        _cache[tree_key] = {}
    
    node_key = node.name
    _cache[tree_key][node_key] = entry


def should_cache(node):
    """Check if *node* should be cached (not in NEVER_CACHE, not a frame, not a reroute)."""
    if node is None:
        return False
    if node.bl_idname in NEVER_CACHE:
        return False
    if is_reroute(node):
        return False
    return node.bl_idname != "NodeFrame"