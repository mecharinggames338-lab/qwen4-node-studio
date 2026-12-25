# SPDX-License-Identifier: GPL-3.0-or-later
"""Node type registry for the Node Search Palette.

Provides a unified catalogue of every ``Qwen4Node*`` node type registered in
the add-on, together with its display label, icon, description, category and
socket signature (input/output names + types).  The palette uses this data to
populate its search list and to filter results when a link drag is dropped on
empty canvas space.

The registry is built lazily on first access by introspecting the live
``bpy.types`` classes, so it always reflects the current registration state.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import bpy

# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------

@dataclass
class SocketInfo:
    """Lightweight description of a single node socket."""
    name: str
    socket_type: str  # e.g. "NodeSocketString", "NodeSocketObject"

    @property
    def short_type(self) -> str:
        """Return the short type name without the 'NodeSocket' prefix."""
        return self.socket_type.replace("NodeSocket", "")


@dataclass
class NodeTypeInfo:
    """Metadata for a single registered node type."""
    bl_idname: str
    bl_label: str
    bl_icon: str
    description: str
    category: str
    inputs: list[SocketInfo] = field(default_factory=list)
    outputs: list[SocketInfo] = field(default_factory=list)

    def search_text(self) -> str:
        """Concatenated searchable string (label + description + category)."""
        return f"{self.bl_label} {self.description} {self.category}".lower()


# ---------------------------------------------------------------------------
# Category mapping (bl_idname -> human-readable category)
# ---------------------------------------------------------------------------

_CATEGORY_MAP: dict[str, str] = {
    # AI / Vision
    "Qwen4NodePrompt": "AI",
    "Qwen4NodeSceneContext": "AI",
    "Qwen4NodeViewportVision": "AI",
    "Qwen4NodeReferenceImage": "AI",
    "Qwen4NodeMultiViewVision": "AI",
    "Qwen4NodeLLM": "AI",
    "Qwen4NodeImagePreview": "AI",
    "Qwen4NodeVisionCritic": "AI",
    "Qwen4NodeIterativeRefiner": "AI",
    "Qwen4NodeChatRefiner": "AI",
    # Builders / Execution
    "Qwen4NodeExecCode": "Builders",
    "Qwen4NodeGameDevPrep": "Builders",
    # Geometry / Mesh
    "Qwen4NodeSelectObject": "Geometry",
    "Qwen4NodePromptCombiner": "Geometry",
    "Qwen4NodeGeoNodes": "Geometry",
    "Qwen4NodeBooleanKitbash": "Geometry",
    "Qwen4NodeClonerArray": "Geometry",
    "Qwen4NodeCurveArchitect": "Geometry",
    "Qwen4NodeGreebleDetailer": "Geometry",
    "Qwen4NodeSymmetryMirror": "Geometry",
    "Qwen4NodeVoxelRemesh": "Geometry",
    "Qwen4NodeMeshPolish": "Geometry",
    "Qwen4NodeSurfaceScatter": "Geometry",
    "Qwen4NodeTerrainBuilder": "Geometry",
    "Qwen4NodeMoGraphEffector": "Geometry",
    # Materials / Shading
    "Qwen4NodeShaderPBR": "Materials",
    "Qwen4NodePBRFolderLoader": "Materials",
    "Qwen4NodeTextureBaker": "Materials",
    "Qwen4NodeMultiMatBaker": "Materials",
    # Animation / Rigging
    "Qwen4NodeAutoRig": "Animation",
    "Qwen4NodePoseController": "Animation",
    "Qwen4NodeAnimator": "Animation",
    "Qwen4NodeVariantLoop": "Animation",
    # Rendering / Output
    "Qwen4NodeRenderOutput": "Rendering",
    "Qwen4NodeVideoRender": "Rendering",
    "Qwen4NodeBatchExport": "Rendering",
    "Qwen4NodeBatchQueue": "Rendering",
    "Qwen4NodeStudioLightCam": "Rendering",
    "Qwen4NodeCameraSwitcher": "Rendering",
    "Qwen4NodeWorldEnv": "Rendering",
    # Scene / Organization
    "Qwen4NodeSceneOrganizer": "Scene",
    "Qwen4NodeAssetMarker": "Scene",
    "Qwen4NodeGlobalHub": "Scene",
    # Physics / Simulation
    "Qwen4NodePhysicsSim": "Simulation",
    "Qwen4NodeVFXParticles": "Simulation",
    "Qwen4NodeAudioReactor": "Simulation",
    "Qwen4NodeMantaflowSim": "Simulation",
    # Optimization
    "Qwen4NodeAutoLOD": "Optimization",
}


def _get_category(bl_idname: str) -> str:
    """Return the category for a given bl_idname, or 'Other'."""
    return _CATEGORY_MAP.get(bl_idname, "Other")


# ---------------------------------------------------------------------------
# Registry builder
# ---------------------------------------------------------------------------

_registry_cache: dict[str, NodeTypeInfo] | None = None


def _iter_subclasses(root):
    """Yield every subclass of ``root``, recursively (depth-first).

    ``bpy.types.Node.__subclasses__()`` only returns *direct* subclasses. Since
    all Qwen4 nodes derive from the shared :class:`Qwen4Node` base, a flat walk
    would see ``Qwen4Node`` itself (which is never registered) and miss every
    concrete node. This walker descends the whole hierarchy instead.
    """
    seen = set()
    stack = [root]
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        subs = cls.__subclasses__()
        stack.extend(subs)
        yield cls


def _build_registry() -> dict[str, NodeTypeInfo]:
    """Introspect all registered Qwen4Node* classes and build the registry.

    For each class we create a temporary node in a throwaway tree to extract
    the socket definitions from ``init()``.  The tree is removed immediately
    after inspection.
    """
    registry: dict[str, NodeTypeInfo] = {}

    # Create a temporary tree for socket introspection.
    tmp_tree = bpy.data.node_groups.new("__qwen4_registry_tmp__", "Qwen4NodeTree")
    try:
        for cls in _iter_subclasses(bpy.types.Node):
            bl_idname = getattr(cls, "bl_idname", "")
            if not bl_idname.startswith("Qwen4Node"):
                continue

            bl_label = getattr(cls, "bl_label", bl_idname)
            bl_icon = getattr(cls, "bl_icon", "NODE")
            description = getattr(cls, "__doc__", "") or ""
            # Clean up the docstring (take first line, strip whitespace).
            description = description.strip().split("\n")[0] if description else ""

            category = _get_category(bl_idname)

            # Create a temporary node to trigger init() and read sockets.
            inputs: list[SocketInfo] = []
            outputs: list[SocketInfo] = []
            try:
                tmp_node = tmp_tree.nodes.new(type=bl_idname)
                for sock in tmp_node.inputs:
                    inputs.append(SocketInfo(name=sock.name, socket_type=sock.bl_idname))
                for sock in tmp_node.outputs:
                    outputs.append(SocketInfo(name=sock.name, socket_type=sock.bl_idname))
                tmp_tree.nodes.remove(tmp_node)
            except Exception as exc:  # noqa: BLE001 - socket probing is best-effort
                # If node creation fails (e.g. poll() rejects), keep the node in
                # the registry but without socket information.
                print(f"[Qwen4] Registry: no sockets for {bl_idname}: {exc}")

            registry[bl_idname] = NodeTypeInfo(
                bl_idname=bl_idname,
                bl_label=bl_label,
                bl_icon=bl_icon,
                description=description,
                category=category,
                inputs=inputs,
                outputs=outputs,
            )
    finally:
        bpy.data.node_groups.remove(tmp_tree)

    return registry


def get_registry() -> dict[str, NodeTypeInfo]:
    """Return the node type registry, building it on first call."""
    global _registry_cache
    if _registry_cache is None:
        _registry_cache = _build_registry()
    return _registry_cache


def invalidate_cache() -> None:
    """Force the registry to be rebuilt on next access."""
    global _registry_cache
    _registry_cache = None


def get_node_type_info(bl_idname: str) -> NodeTypeInfo | None:
    """Return metadata for a specific node type, or None if not found."""
    return get_registry().get(bl_idname)


def search_nodes(query: str, filter_socket_type: str | None = None,
                 require_input: bool = False, require_output: bool = False) -> list[NodeTypeInfo]:
    """Search the registry by query string and optional socket filters.

    Args:
        query: Search term (case-insensitive, matches label/description/category).
        filter_socket_type: If set, only return nodes that have a socket of this
            type (e.g. "NodeSocketObject").
        require_input: If True, only return nodes that have at least one input.
        require_output: If True, only return nodes that have at least one output.

    Returns:
        List of matching NodeTypeInfo, sorted by label.
    """
    registry = get_registry()
    query_lower = query.lower().strip() if query else ""

    results: list[NodeTypeInfo] = []
    for info in registry.values():
        # Filter by socket type if specified.
        if filter_socket_type:
            has_matching_input = any(s.socket_type == filter_socket_type for s in info.inputs)
            has_matching_output = any(s.socket_type == filter_socket_type for s in info.outputs)
            if not (has_matching_input or has_matching_output):
                continue

        # Filter by presence of inputs/outputs.
        if require_input and not info.inputs:
            continue
        if require_output and not info.outputs:
            continue

        # Filter by query.
        if query_lower and query_lower not in info.search_text():
            continue

        results.append(info)

    # Sort by label for consistent ordering.
    results.sort(key=lambda x: x.bl_label)
    return results


def get_compatible_socket_types(bl_idname: str, direction: str = "input") -> list[str]:
    """Return the socket types available on a node type in the given direction.

    Args:
        bl_idname: The node type identifier.
        direction: "input" or "output".

    Returns:
        List of socket type strings (e.g. ["NodeSocketObject", "NodeSocketString"]).
    """
    info = get_node_type_info(bl_idname)
    if not info:
        return []

    if direction == "input":
        return list({s.socket_type for s in info.inputs})
    else:
        return list({s.socket_type for s in info.outputs})