# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Debugger: static graph audit.

Checks performed by :func:`audit_graph` (no execution required):

* dangling required inputs — a required socket is neither linked nor filled
  with a non-empty default value;
* broken ``QWEN4_TEXT:`` references on required string inputs;
* socket type mismatches on existing links;
* empty required node fields (e.g. an empty Prompt node);
* runtime errors of the last run — nodes in ``ERROR`` status (via
  :mod:`.node_status`) and per-node ``last_error`` properties.

Returns a flat list of human-readable error strings; an empty list means the
graph passed every static and runtime check.
"""

import bpy

from . import node_status
from .reroute import resolve_reroute_source, resolve_reroute_target

# Service / meta nodes are never audited (they carry no pipeline data).
META_BL_IDNAMES = frozenset({
    "Qwen4NodeGraphDebugger",
    "Qwen4NodeGraphGenerator",
    "NodeFrame",
})

# Input sockets that must be linked or carry a non-empty default value.
_REQUIRED_INPUTS = {
    "Qwen4NodeExecCode": ("Code",),
    "Qwen4NodeLLM": ("Prompt",),
    "Qwen4NodeGeoNodes": ("Prompt",),
    "Qwen4NodeShaderPBR": ("Prompt",),
}

# Node properties that must be non-empty for the graph to be meaningful.
_REQUIRED_PROPS = {
    "Qwen4NodePrompt": ("prompt_text",),
}


def _is_meta(node):
    """True for service nodes (debugger, architect, frames) — never audited."""
    return node.bl_idname in META_BL_IDNAMES


def _check_links(tree):
    """Report existing links whose source/target socket types do not match.

    Links crossing ``NodeReroute`` bend points are resolved through to the
    real source/target sockets first: reroute sockets report a generic type
    (e.g. ``NodeSocketColor``) and would otherwise produce false mismatches.
    """
    errors = []
    for link in tree.links:
        src = resolve_reroute_source(link)
        dst = resolve_reroute_target(link)
        if src is None or dst is None:
            continue
        if src.bl_idname != dst.bl_idname:
            errors.append(
                f"Link {src.node.name}.{src.name} -> "
                f"{dst.node.name}.{dst.name}: incompatible socket types "
                f"({src.bl_idname} -> {dst.bl_idname})")
    return errors


def _check_required_inputs(tree):
    """Report required inputs that are empty or reference missing data."""
    errors = []
    for node in tree.nodes:
        if _is_meta(node):
            continue
        for sock_name in _REQUIRED_INPUTS.get(node.bl_idname, ()):
            sock = node.inputs.get(sock_name)
            if sock is None or sock.links:
                continue
            value = str(getattr(sock, "default_value", "") or "")
            if not value.strip():
                errors.append(
                    f"{node.name}: required input '{sock_name}' is empty")
            elif value.startswith("QWEN4_TEXT:"):
                text_name = value.split(":", 1)[1]
                if text_name not in bpy.data.texts:
                    errors.append(
                        f"{node.name}: '{sock_name}' references missing "
                        f"text datablock '{text_name}'")
    return errors


def _check_required_props(tree):
    """Report node fields that are required but empty."""
    errors = []
    for node in tree.nodes:
        if _is_meta(node):
            continue
        for prop_name in _REQUIRED_PROPS.get(node.bl_idname, ()):
            value = str(getattr(node, prop_name, "") or "")
            if not value.strip():
                errors.append(
                    f"{node.name}: required field '{prop_name}' is empty")
    return errors


def _collect_runtime_errors(tree):
    """Collect last-run errors (ERROR status + ``last_error`` property)."""
    errors = []
    for node in tree.nodes:
        if _is_meta(node):
            continue
        if node_status.get_status(node) == node_status.NodeStatus.ERROR:
            message = node_status.get_error(node).strip()
            last = message.splitlines()[-1] if message else "unknown error"
            errors.append(f"{node.name}: runtime error: {last}")
            continue
        last_error = str(getattr(node, "last_error", "") or "").strip()
        if last_error:
            errors.append(f"{node.name}: last_error: {last_error[:200]}")
    return errors


def audit_graph(tree):
    """Run every audit check and return a flat list of error strings.

    Combines the static link / input / field checks with the runtime errors
    collected from the previous execution, so a single call gives the full
    picture the auto-fix loop needs.
    """
    errors = []
    errors.extend(_check_links(tree))
    errors.extend(_check_required_inputs(tree))
    errors.extend(_check_required_props(tree))
    errors.extend(_collect_runtime_errors(tree))
    return errors