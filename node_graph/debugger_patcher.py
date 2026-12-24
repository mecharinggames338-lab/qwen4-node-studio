# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Debugger: fix-prompt builder and JSON patcher.

:func:`build_fix_prompt` turns the audit error list into a strict JSON-only
instruction for Qwen4. :func:`apply_graph_patch` parses the model's answer and
applies the five supported patch operations:

* ``update_props``  — set node properties (``{"node": ..., "props": {...}}``);
* ``remove_links``  — delete links by ``from_node/from_socket`` and
  ``to_node/to_socket`` names;
* ``add_links``     — create links between existing sockets;
* ``add_nodes``     — create nodes (``bl_idname``, ``name``, ``location``,
  ``props``);
* ``remove_nodes``  — delete nodes by name.

After a successful patch the graph is re-arranged via :func:`_relayout_tree`.
"""

import json

from .history import snapshot_tree
from .node_architect import auto_layout_graph
from .node_registry import get_node_type_info

# Patch operations accepted from the model, in application order.
_PATCH_KEYS = (
    "update_props",
    "remove_links",
    "add_links",
    "add_nodes",
    "remove_nodes",
)

_FIX_PROMPT_TEMPLATE = (
    "You are fixing a broken node graph. Audit errors found:\n{errors}\n\n"
    "Graph nodes (name | bl_idname | inputs | outputs):\n{nodes}\n\n"
    "Reply with ONLY a JSON object (no markdown, no explanations) with any of "
    "these keys:\n"
    '  "update_props": [{{"node": "<name>", "props": {{"<prop>": <value>}}}}]\n'
    '  "remove_links": [{{"from_node": "<n>", "from_socket": "<s>", '
    '"to_node": "<n>", "to_socket": "<s>"}}]\n'
    '  "add_links": [{{"from_node": "<n>", "from_socket": "<s>", '
    '"to_node": "<n>", "to_socket": "<s>"}}]\n'
    '  "add_nodes": [{{"bl_idname": "<id>", "name": "<name>", '
    '"location": [x, y], "props": {{...}}}}]\n'
    '  "remove_nodes": ["<name>", ...]\n'
    "Use only socket and bl_idname values that exist in the graph listing."
)


def build_fix_prompt(tree, errors):
    """Build the LLM instruction that asks Qwen4 for a JSON graph patch."""
    lines = []
    for node in tree.nodes:
        inputs = ", ".join(s.name for s in node.inputs) or "-"
        outputs = ", ".join(s.name for s in node.outputs) or "-"
        lines.append(
            f"{node.name} | {node.bl_idname} | in: {inputs} | out: {outputs}")
    return _FIX_PROMPT_TEMPLATE.format(
        errors="\n".join(f"- {e}" for e in errors),
        nodes="\n".join(lines),
    )


def _extract_json(text):
    """Extract the first JSON object from the model answer."""
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object found in model response")
    return json.loads(text[start:end + 1])


def _apply_update_props(tree, items):
    for item in items:
        node = tree.nodes.get(item.get("node", ""))
        if node is None:
            continue
        for key, value in (item.get("props") or {}).items():
            setattr(node, key, value)


def _apply_remove_links(tree, items):
    for item in items:
        src = tree.nodes.get(item.get("from_node", ""))
        dst = tree.nodes.get(item.get("to_node", ""))
        if src is None or dst is None:
            continue
        sock_from = src.outputs.get(item.get("from_socket", ""))
        sock_to = dst.inputs.get(item.get("to_socket", ""))
        if sock_from is None or sock_to is None:
            continue
        for link in list(sock_to.links):
            if link.from_socket == sock_from:
                tree.links.remove(link)


def _apply_add_links(tree, items):
    for item in items:
        src = tree.nodes.get(item.get("from_node", ""))
        dst = tree.nodes.get(item.get("to_node", ""))
        if src is None or dst is None:
            continue
        sock_from = src.outputs.get(item.get("from_socket", ""))
        sock_to = dst.inputs.get(item.get("to_socket", ""))
        if sock_from is None or sock_to is None:
            continue
        tree.links.new(sock_from, sock_to)


def _apply_add_nodes(tree, items):
    for item in items:
        bl_idname = item.get("bl_idname", "")
        info = get_node_type_info(bl_idname)
        if info is None:
            continue
        node = tree.nodes.new(type=bl_idname)
        name = item.get("name")
        if name:
            node.name = name
        location = item.get("location")
        if isinstance(location, (list, tuple)) and len(location) == 2:
            node.location = (float(location[0]), float(location[1]))
        for key, value in (item.get("props") or {}).items():
            if hasattr(node, key):
                setattr(node, key, value)


def _apply_remove_nodes(tree, items):
    for name in items:
        node = tree.nodes.get(name)
        if node is not None:
            tree.nodes.remove(node)


def _relayout_tree(tree):
    """Remove frames and re-arrange the remaining nodes.

    Mirrors the ``qwen4.auto_layout_graph`` operator: drop every NodeFrame,
    run the topological column layout on the rest, then snapshot the tree so
    the change is undoable.
    """
    for node in [n for n in tree.nodes if n.bl_idname == "NodeFrame"]:
        tree.nodes.remove(node)
    nodes = [n for n in tree.nodes if n.bl_idname != "NodeFrame"]
    auto_layout_graph(tree, nodes, 0, 250, 150)
    snapshot_tree(tree)


def apply_graph_patch(tree, patch_json):
    """Apply a Qwen4 JSON patch to ``tree``; return a list of applied ops.

    Raises ``ValueError`` when the answer contains no valid JSON object.
    Unknown keys and unresolvable node/socket names are skipped silently so a
    partially valid patch still improves the graph.
    """
    patch = _extract_json(patch_json)
    applied = []
    handlers = {
        "update_props": _apply_update_props,
        "remove_links": _apply_remove_links,
        "add_links": _apply_add_links,
        "add_nodes": _apply_add_nodes,
        "remove_nodes": _apply_remove_nodes,
    }
    for key in _PATCH_KEYS:
        items = patch.get(key)
        if not items:
            continue
        handlers[key](tree, items)
        applied.append(key)
    if applied:
        _relayout_tree(tree)
    return applied