# SPDX-License-Identifier: GPL-3.0-or-later
"""Qwen4 Comfy & Node Studio - AI Graph Architect (v2.1)."""

import json
import re
import traceback
import urllib.error
import urllib.request

import bpy

from . import node_registry
from .llm_client import AsyncLLMTask
from .node_base import Qwen4Node

# ---------------------------------------------------------------------------
# Dynamic node catalogue - built from the live node registry (no manual list)
# ---------------------------------------------------------------------------

# The Graph Generator is the architect itself; it is never offered to the LLM.
_ARCHITECT_BL_IDNAME = "Qwen4NodeGraphGenerator"

_SOCKET_TYPE_ABBR = {"String": "str", "Object": "obj"}
_NODE_BASE_PROPS = None  # cached identifiers of bpy.types.Node RNA props


def _short_socket_type(sock_info):
    """Map a registry socket type to the compact catalogue token."""
    return _SOCKET_TYPE_ABBR.get(sock_info.short_type, sock_info.short_type.lower())


def _enum_identifiers(prop):
    """Return enum item identifiers, tolerating dynamic enums."""
    try:
        return [it.identifier for it in prop.enum_items]
    except Exception:  # noqa: BLE001
        try:
            return [it.identifier for it in prop.enum_items_static]
        except Exception:  # noqa: BLE001
            return []


def _describe_node_props(bl_idname):
    """Introspect the settable RNA properties of a registered node class.

    Returns compact descriptors like ``variant_count(int,min=2,max=6,
    default=3)`` or ``style_preset(enum:A,B,default=A)``.
    """
    cls = getattr(bpy.types, bl_idname, None)
    if cls is None:
        return []
    global _NODE_BASE_PROPS
    if _NODE_BASE_PROPS is None:
        _NODE_BASE_PROPS = {p.identifier for p in bpy.types.Node.bl_rna.properties}
    out = []
    for prop in cls.bl_rna.properties:
        ident = prop.identifier
        if ident in _NODE_BASE_PROPS or prop.is_readonly:
            continue
        ptype = prop.type
        try:
            if ptype == "ENUM":
                items = _enum_identifiers(prop)
                if items:
                    desc = f"{ident}(enum:{','.join(items)})"
                else:
                    desc = f"{ident}(enum)"
                if prop.default is not None:
                    desc += f",default={prop.default}"
                out.append(desc)
            elif ptype in ("INT", "FLOAT"):
                extras = []
                if prop.hard_min > -1e9:
                    extras.append(f"min={prop.hard_min:g}")
                if prop.hard_max < 1e9:
                    extras.append(f"max={prop.hard_max:g}")
                extras.append(f"default={prop.default:g}")
                out.append(f"{ident}({ptype.lower()}," + ",".join(extras) + ")")
            elif ptype == "BOOLEAN":
                desc = f"{ident}(bool)"
                if not prop.default:
                    desc += ",default=False"
                out.append(desc)
            elif ptype == "STRING":
                desc = f"{ident}(str)"
                d = prop.default
                if d and len(d) <= 40:
                    desc += f",default={d!r}"
                out.append(desc)
            elif ptype == "POINTER":
                ftype = getattr(prop.fixed_type, "identifier", "") or ""
                token = _SOCKET_TYPE_ABBR.get(ftype, ftype.lower() or "ptr")
                out.append(f"{ident}({token})")
            # COLLECTION and other container props are not graph-relevant.
        except Exception:  # noqa: BLE001, S112 - property introspection is best-effort
            continue
    return out


def _build_node_catalogue():
    """Build the node-type catalogue dynamically from the live registry.

    Every registered ``Qwen4Node*`` class (except the Graph Generator itself)
    contributes one numbered line: bl_idname, input/output sockets (name +
    type) and its settable RNA properties with defaults/ranges.  Future node
    classes are picked up automatically - there is no manual list to keep in
    sync.  Returns ``(catalogue_text, node_count)``.
    """
    registry = node_registry.get_registry()
    lines = []
    for bl_idname in sorted(registry):
        if bl_idname == _ARCHITECT_BL_IDNAME:
            continue
        info = registry[bl_idname]
        parts = [bl_idname]
        if info.inputs:
            ins = ",".join(
                f'[{i}]"{s.name}"({_short_socket_type(s)})'
                for i, s in enumerate(info.inputs))
            parts.append(f"In:[{ins}]")
        if info.outputs:
            outs = ",".join(
                f'[{i}]"{s.name}"({_short_socket_type(s)})'
                for i, s in enumerate(info.outputs))
            parts.append(f'Out:[{outs}]')
        props = _describe_node_props(bl_idname)
        if props:
            parts.append("Props:" + ",".join(props))
        desc = (info.description or "").strip()
        if desc:
            if len(desc) > 180:
                desc = desc[:177] + "..."
            parts.append(desc)
        lines.append(f"{len(lines) + 1}. " + " - ".join(parts))
    header = f"NODE TYPES ({len(lines)}):"
    return header + "\n" + "\n".join(lines), len(lines)

# Few-shot graph examples (verified socket names) so the model learns the
# mandatory pipeline shapes. Locations are illustrative only - auto_layout_graph
# re-positions every node topologically after the build.
_FEWSHOT_QC = json.dumps({
    "nodes": [
        {"id": 0, "type": "Qwen4NodePrompt", "location": [0, 0],
         "props": {"prompt_text": "A stylized fox character with a big bushy tail, friendly standing pose, game-ready"}},
        {"id": 1, "type": "Qwen4NodePromptCombiner", "location": [380, 0],
         "props": {"style_preset": "STYLIZED"}},
        {"id": 2, "type": "Qwen4NodeLLM", "location": [760, 0],
         "props": {"mode": "MESH"}},
        {"id": 3, "type": "Qwen4NodeExecCode", "location": [1140, 0]},
        {"id": 4, "type": "Qwen4NodeMultiViewVision", "location": [1520, -240]},
        {"id": 5, "type": "Qwen4NodeImagePreview", "location": [1900, -240]},
        {"id": 6, "type": "Qwen4NodeVisionCritic", "location": [1900, 120]},
        {"id": 7, "type": "Qwen4NodeExecCode", "location": [2280, 120]},
    ],
    "links": [
        {"from_node": 0, "from_socket": "Prompt", "to_node": 1, "to_socket": "Main Prompt"},
        {"from_node": 1, "from_socket": "Combined", "to_node": 2, "to_socket": "Prompt"},
        {"from_node": 2, "from_socket": "Code", "to_node": 3, "to_socket": "Code"},
        {"from_node": 2, "from_socket": "Code", "to_node": 6, "to_socket": "Code"},
        {"from_node": 0, "from_socket": "Prompt", "to_node": 6, "to_socket": "Prompt"},
        {"from_node": 4, "from_socket": "Image", "to_node": 5, "to_socket": "Image"},
        {"from_node": 4, "from_socket": "Image", "to_node": 6, "to_socket": "Image"},
        {"from_node": 6, "from_socket": "Code", "to_node": 7, "to_socket": "Code"},
    ],
}, ensure_ascii=False)

_FEWSHOT_GAMEDEV = json.dumps({
    "nodes": [
        {"id": 0, "type": "Qwen4NodePrompt", "location": [0, 0],
         "props": {"prompt_text": "A hard-surface sci-fi cargo crate with panel lines and beveled edges, UE5-ready game asset"}},
        {"id": 1, "type": "Qwen4NodePromptCombiner", "location": [380, 0],
         "props": {"style_preset": "HARDSURFACE"}},
        {"id": 2, "type": "Qwen4NodeLLM", "location": [760, 0],
         "props": {"mode": "MESH"}},
        {"id": 3, "type": "Qwen4NodeExecCode", "location": [1140, 0]},
        {"id": 4, "type": "Qwen4NodeMultiViewVision", "location": [1520, -240]},
        {"id": 5, "type": "Qwen4NodeImagePreview", "location": [1900, -240]},
        {"id": 6, "type": "Qwen4NodeVisionCritic", "location": [1900, 120]},
        {"id": 7, "type": "Qwen4NodeExecCode", "location": [2280, 120]},
        {"id": 8, "type": "Qwen4NodeMeshPolish", "location": [2660, 120]},
        {"id": 9, "type": "Qwen4NodeGameDevPrep", "location": [3040, 120]},
        {"id": 10, "type": "Qwen4NodeBatchExport", "location": [3420, 120],
         "props": {"export_format": "FBX"}},
        {"id": 11, "type": "Qwen4NodeStudioLightCam", "location": [1520, 480]},
        {"id": 12, "type": "Qwen4NodeExecCode", "location": [1900, 480]},
        {"id": 13, "type": "Qwen4NodeRenderOutput", "location": [2280, 480]},
        {"id": 14, "type": "Qwen4NodeImagePreview", "location": [2660, 480]},
    ],
    "links": [
        {"from_node": 0, "from_socket": "Prompt", "to_node": 1, "to_socket": "Main Prompt"},
        {"from_node": 1, "from_socket": "Combined", "to_node": 2, "to_socket": "Prompt"},
        {"from_node": 2, "from_socket": "Code", "to_node": 3, "to_socket": "Code"},
        {"from_node": 2, "from_socket": "Code", "to_node": 6, "to_socket": "Code"},
        {"from_node": 0, "from_socket": "Prompt", "to_node": 6, "to_socket": "Prompt"},
        {"from_node": 4, "from_socket": "Image", "to_node": 5, "to_socket": "Image"},
        {"from_node": 4, "from_socket": "Image", "to_node": 6, "to_socket": "Image"},
        {"from_node": 6, "from_socket": "Code", "to_node": 7, "to_socket": "Code"},
        {"from_node": 8, "from_socket": "Target", "to_node": 9, "to_socket": "Object"},
        {"from_node": 0, "from_socket": "Prompt", "to_node": 11, "to_socket": "Prompt"},
        {"from_node": 11, "from_socket": "Code", "to_node": 12, "to_socket": "Code"},
        {"from_node": 13, "from_socket": "Image", "to_node": 14, "to_socket": "Image"},
    ],
}, ensure_ascii=False)


def _get_system_prompt():
    """Assemble the system prompt with the dynamic catalogue (built lazily).

    The catalogue is rebuilt from the live registry on every call, so newly
    registered node classes are immediately visible to the architect.
    """
    catalogue, count = _build_node_catalogue()
    return (
        "You are a Blender 5.1 node-graph architect. "
        "Design a node graph using ONLY the node types listed below. "
        "\n\n" + catalogue + "\n\n"
        "Return ONLY valid JSON: {\"nodes\":[{\"id\":0,\"type\":\"...\",\"location\":[x,y],\"props\":{}}],\"links\":[{\"from_node\":0,\"from_socket\":\"...\",\"to_node\":1,\"to_socket\":\"...\"}]}\n"
        f"Rules: unique int ids from 0, type=one of the {count} bl_idnames listed above, "
        "location=[x,y], props optional, links connect sockets by name (or by "
        "integer socket index); from_node/to_node may be an int id (a new node) "
        "or a string node name (an existing node on the canvas, Extend mode). "
        "\n"
        "MANDATORY PIPELINE RULES - apply to EVERY graph you design:\n"
        "R1 PROMPT CHAIN: always start with Qwen4NodePrompt; wire its 'Prompt' output into Qwen4NodePromptCombiner 'Main Prompt' and set the style_preset prop (STYLIZED / GAMEDEV / GEONODES / HARDSURFACE); wire 'Combined' into the generator (Qwen4NodeLLM / Qwen4NodeGeoNodes / Qwen4NodeShaderPBR).\n"
        "R2 VISUAL QC LOOP: after the build Qwen4NodeExecCode ALWAYS add a vision loop - Qwen4NodeMultiViewVision captures the object and its 'Image' output feeds Qwen4NodeImagePreview AND Qwen4NodeVisionCritic 'Image'; the generated code feeds VisionCritic 'Code' and the prompt feeds VisionCritic 'Prompt'; VisionCritic 'Code' then feeds a second Qwen4NodeExecCode that applies the fix. (Qwen4NodeIterativeRefiner is an acceptable one-node alternative.)\n"
        "R3 GAME-DEV EXPORT: for game assets chain Qwen4NodeMeshPolish -> Qwen4NodeGameDevPrep -> Qwen4NodeBatchExport (set export_format to FBX or GLB).\n"
        "R4 RENDER & PREVIEW: to present the result set up lighting/world with Qwen4NodeWorldEnv or Qwen4NodeStudioLightCam (its 'Code' output -> Qwen4NodeExecCode), then Qwen4NodeRenderOutput or Qwen4NodeVideoRender -> Qwen4NodeImagePreview.\n"
        "R5 MOTION & VFX: for motion-design waves / arrays / staggered grids use Qwen4NodeMoGraphEffector (grid of instances scaled and offset in Z by distance to an effector empty — set grid_x/grid_y/spacing/falloff_radius/push_z). For realistic smoke, fire & explosion or liquid splash use Qwen4NodeMantaflowSim (set sim_preset to SMOKE / FIRE / LIQUID, resolution and target_frame; it builds an auto-baked domain with a volumetric material). Both take an Object 'Target' in and return an Object 'Target' out.\n"
        "\n"
        "EXAMPLE 1 - stylized character with a 360-degree visual QC loop (R1+R2):\n"
        + _FEWSHOT_QC + "\n\n"
        "EXAMPLE 2 - hard-surface game asset: visual QC + UE5 export + rendered preview (R1+R2+R3+R4):\n"
        + _FEWSHOT_GAMEDEV + "\n\n"
        "No Qwen4NodeGraphGenerator. No markdown. ONLY JSON.\n"
    )


def _extract_json(text):
    m = re.search(r'```(?:json)?\s*\n(.*?)```', text, re.DOTALL)
    if m:
        return m.group(1).strip()
    s = text.find('{')
    if s == -1:
        return text
    d = 0
    for i in range(s, len(text)):
        if text[i] == '{': d += 1
        elif text[i] == '}':
            d -= 1
            if d == 0: return text[s:i+1]
    return text


def _validate_graph(gd, existing_map=None):
    """Validate an LLM graph description against the live node registry.

    Checks performed:
      - ``nodes`` is a non-empty list of objects, each with a unique int
        ``id`` and a ``type`` that exists in the registry (bl_idname check).
      - ``links`` reference known nodes (int id of a new node, or string
        name of an existing node in Extend mode) and their sockets by
        name or by in-range integer index.

    Returns a list of human-readable error strings; an empty list means the
    graph is valid and can be built.
    """
    errors = []
    if not isinstance(gd, dict):
        return ["graph root must be a JSON object"]

    nodes = gd.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return ["'nodes' must be a non-empty list"]

    registry = node_registry.get_registry()
    id_map = {}
    for i, nd in enumerate(nodes):
        if not isinstance(nd, dict):
            errors.append(f"nodes[{i}] must be an object")
            continue
        nid, ntype = nd.get("id"), nd.get("type", "")
        if not isinstance(nid, int) or isinstance(nid, bool):
            errors.append(f"nodes[{i}].id must be an int, got {nid!r}")
        elif nid in id_map:
            errors.append(f"duplicate node id {nid}")
        else:
            id_map[nid] = nd
        if ntype == _ARCHITECT_BL_IDNAME:
            errors.append(
                f"nodes[{i}].type '{ntype}' is forbidden (the architect node)")
        elif ntype not in registry:
            errors.append(
                f"nodes[{i}].type '{ntype}' is not a registered node type")

    links = gd.get("links", [])
    if not isinstance(links, list):
        errors.append("'links' must be a list")
        links = []

    for i, ld in enumerate(links):
        if not isinstance(ld, dict):
            errors.append(f"links[{i}] must be an object")
            continue
        fn, tn = ld.get("from_node"), ld.get("to_node")
        fs, ts = ld.get("from_socket"), ld.get("to_socket")

        # Resolve the source node and its output socket names.
        if isinstance(fn, int) and not isinstance(fn, bool):
            src_nd = id_map.get(fn)
            if src_nd is None:
                errors.append(f"links[{i}]: from_node id {fn} not found in 'nodes'")
                continue
            info = registry.get(src_nd.get("type", ""))
            src_names = [s.name for s in info.outputs] if info else []
            src_label = f"node {fn}"
        elif isinstance(fn, str) and existing_map and fn in existing_map:
            src_names = [s.name for s in existing_map[fn].outputs]
            src_label = f"existing node '{fn}'"
        else:
            errors.append(
                f"links[{i}]: from_node {fn!r} does not reference a known node")
            continue

        # Resolve the target node and its input socket names.
        if isinstance(tn, int) and not isinstance(tn, bool):
            dst_nd = id_map.get(tn)
            if dst_nd is None:
                errors.append(f"links[{i}]: to_node id {tn} not found in 'nodes'")
                continue
            info = registry.get(dst_nd.get("type", ""))
            dst_names = [s.name for s in info.inputs] if info else []
            dst_label = f"node {tn}"
        elif isinstance(tn, str) and existing_map and tn in existing_map:
            dst_names = [s.name for s in existing_map[tn].inputs]
            dst_label = f"existing node '{tn}'"
        else:
            errors.append(
                f"links[{i}]: to_node {tn!r} does not reference a known node")
            continue

        # Socket references: a name (str) or an integer index.
        for ref, names, side, label in (
                (fs, src_names, "from_socket", src_label),
                (ts, dst_names, "to_socket", dst_label)):
            if isinstance(ref, int) and not isinstance(ref, bool):
                if not 0 <= ref < len(names):
                    errors.append(
                        f"links[{i}]: {side} index {ref} out of range for "
                        f"{label} ({len(names)} sockets)")
            elif isinstance(ref, str):
                if ref not in names:
                    errors.append(
                        f"links[{i}]: {side} '{ref}' not found on {label} "
                        f"(available: {', '.join(names) or 'none'})")
            else:
                errors.append(
                    f"links[{i}]: {side} must be a socket name or index, "
                    f"got {ref!r}")
    return errors


# Module-level guard: only one AI Architect build may run at a time.
_active_runner = None


def _llm_request(messages):
    """Send chat messages to the local LLM; return the raw assistant content.

    Pure network I/O (urllib) - safe to run inside an ``AsyncLLMTask``
    background thread because it never touches ``bpy`` data.
    """
    body = json.dumps(
        {"model": "qwen4", "messages": messages, "temperature": 0.0},
        ensure_ascii=False,
    ).encode('utf-8')
    req = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions",
        data=body,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        result = json.loads(resp.read().decode('utf-8'))
    return result.get('choices', [{}])[0].get('message', {}).get('content', '') or ''


def _snapshot_existing_nodes(tree, exclude_gen=True):
    """Snapshot existing nodes for the Extend Existing mode.

    Returns ``(snapshot, max_x)`` where *snapshot* is a list of dicts
    (name, type, location, outputs with indices) and *max_x* is the
    rightmost X coordinate among the snapshot nodes (None if empty).
    """
    snapshot = []
    max_x = None
    for node in tree.nodes:
        if node.bl_idname == "NodeFrame":
            continue
        if exclude_gen and node.bl_idname == "Qwen4NodeGraphGenerator":
            continue
        outputs = [
            {"index": i, "name": sock.name}
            for i, sock in enumerate(node.outputs)
        ]
        snapshot.append({
            "name": node.name,
            "type": node.bl_idname,
            "location": [round(node.location.x, 1), round(node.location.y, 1)],
            "outputs": outputs,
        })
        if max_x is None or node.location.x > max_x:
            max_x = node.location.x
    return snapshot, max_x


def _build_graph(tree, gd, existing_map=None):
    """Create nodes and links from the LLM graph description.

    *existing_map* maps an existing node's ``name`` to the node; links may
    reference existing nodes by name in ``from_node``/``to_node`` (Extend
    mode). Returns ``(node_count, link_count, new_nodes)``.
    """
    nl = gd.get("nodes", [])
    ll = gd.get("links", [])
    if not nl:
        return 0, 0, []
    c = {}
    for nd in nl:
        nid, nt = nd.get("id"), nd.get("type", "")
        loc = nd.get("location", [0, 0])
        if not nt:
            continue
        try:
            node = tree.nodes.new(type=nt)
        except TypeError:
            continue
        node.location = (loc[0], loc[1]) if len(loc) >= 2 else (0, 0)
        for pn, pv in nd.get("props", {}).items():
            if hasattr(node, pn):
                try:
                    setattr(node, pn, pv)
                except (TypeError, ValueError):
                    pass
        c[nid] = node
    lc = 0
    for ld in ll:
        fn, fs = ld.get("from_node"), ld.get("from_socket", "")
        tn, ts = ld.get("to_node"), ld.get("to_socket", "")
        f = existing_map.get(fn) if isinstance(fn, str) and existing_map else c.get(fn)
        t = existing_map.get(tn) if isinstance(tn, str) and existing_map else c.get(tn)
        if f is None or t is None:
            continue
        o, i_ = f.outputs.get(fs), t.inputs.get(ts)
        if o is None or i_ is None:
            continue
        try:
            tree.links.new(o, i_)
            lc += 1
        except Exception as e:  # noqa: BLE001
            print(f"[Qwen4] Link error: {e}")
    return len(c), lc, list(c.values())


def auto_layout_graph(tree, new_nodes, base_x=0.0, x_step=380.0, y_step=280.0):
    """Topological column layout so nodes and links never overlap.

    Depth = dependency distance from inputs to outputs (iterative relaxation
    over the links between *new_nodes*). X = ``base_x + depth * x_step``;
    nodes sharing a column stack vertically with ``y_step`` spacing, keeping
    their relative vertical order.
    """
    if not new_nodes:
        return
    new_set = set(new_nodes)
    depth = {n: 0 for n in new_nodes}
    for _ in range(len(new_nodes)):
        changed = False
        for link in tree.links:
            a, b = link.from_node, link.to_node
            if a in new_set and b in new_set and depth[b] < depth[a] + 1:
                depth[b] = depth[a] + 1
                changed = True
        if not changed:
            break
    columns = {}
    for n in new_nodes:
        columns.setdefault(depth[n], []).append(n)
    for d, nodes in columns.items():
        nodes.sort(key=lambda n: n.location.y)
        x = base_x + d * x_step
        for row, n in enumerate(nodes):
            n.location = (x, row * y_step)


# Stage grouping: map each node bl_idname to a pipeline stage (1-4).
_STAGE_LABELS = (
    "1. Ввод и Промпты",
    "2. Генерация",
    "3. Оптимизация и Материалы",
    "4. Финализация и Экспорт",
)
_STAGE_COLORS = (
    (0.25, 0.30, 0.42),
    (0.32, 0.24, 0.42),
    (0.24, 0.36, 0.30),
    (0.42, 0.32, 0.24),
)
_STAGE_BY_TYPE = {
    # Stage 1 - input & prompts
    "Qwen4NodePrompt": 1,
    "Qwen4NodeSceneContext": 1,
    "Qwen4NodeViewportVision": 1,
    "Qwen4NodeReferenceImage": 1,
    "Qwen4NodeMultiViewVision": 1,
    "Qwen4NodeSelectObject": 1,
    "Qwen4NodePromptCombiner": 1,
    "Qwen4NodeGlobalHub": 1,
    # Stage 2 - generation
    "Qwen4NodeLLM": 2,
    "Qwen4NodeExecCode": 2,
    "Qwen4NodeGeoNodes": 2,
    "Qwen4NodeShaderPBR": 2,
    "Qwen4NodeAutoRig": 2,
    "Qwen4NodeVisionCritic": 2,
    "Qwen4NodeVariantLoop": 2,
    "Qwen4NodeAnimator": 2,
    "Qwen4NodeIterativeRefiner": 2,
    "Qwen4NodePhysicsSim": 2,
    "Qwen4NodeVFXParticles": 2,
    "Qwen4NodeSurfaceScatter": 2,
    "Qwen4NodeChatRefiner": 2,
    "Qwen4NodeTerrainBuilder": 2,
    "Qwen4NodeBooleanKitbash": 2,
    "Qwen4NodeClonerArray": 2,
    "Qwen4NodeCurveArchitect": 2,
    "Qwen4NodeGreebleDetailer": 2,
    "Qwen4NodeSymmetryMirror": 2,
    "Qwen4NodeVoxelRemesh": 2,
    "Qwen4NodeBatchQueue": 2,
    "Qwen4NodeAudioReactor": 2,
    "Qwen4NodePoseController": 2,
    # Stage 3 - optimization & materials
    "Qwen4NodeMeshPolish": 3,
    "Qwen4NodeAutoLOD": 3,
    "Qwen4NodeTextureBaker": 3,
    "Qwen4NodePBRFolderLoader": 3,
    "Qwen4NodeMultiMatBaker": 3,
    "Qwen4NodeSceneOrganizer": 3,
    "Qwen4NodeAssetMarker": 3,
    # Stage 4 - finalization & export
    "Qwen4NodeGameDevPrep": 4,
    "Qwen4NodeBatchExport": 4,
    "Qwen4NodeImagePreview": 4,
    "Qwen4NodeStudioLightCam": 4,
    "Qwen4NodeRenderOutput": 4,
    "Qwen4NodeVideoRender": 4,
    "Qwen4NodeCameraSwitcher": 4,
    "Qwen4NodeWorldEnv": 4,
}


def _group_into_frames(tree, nodes, margin=40.0):
    """Group *nodes* into stage NodeFrames by pipeline stage.

    For every non-empty stage a NodeFrame is created whose bounds enclose all
    member nodes (with *margin* padding); the nodes are then parented to it.
    Parenting rebases each child ``location`` to ``absolute - frame.location``
    while preserving its on-canvas position, so the layout set by
    :func:`auto_layout_graph` is kept. Frames are skipped by the executor, the
    serializer and the auto-arrange operator.
    """
    if not nodes:
        return
    buckets = {}
    for n in nodes:
        if n.bl_idname == "NodeFrame":
            continue
        stage = _STAGE_BY_TYPE.get(n.bl_idname)
        if stage is None:
            continue
        buckets.setdefault(stage, []).append(n)

    for stage, members in buckets.items():
        min_x = min(n.location.x for n in members)
        min_y = min(n.location.y for n in members)
        max_x = max(n.location.x + n.width for n in members)
        max_y = max(n.location.y + n.height for n in members)

        frame = tree.nodes.new(type="NodeFrame")
        frame.label = _STAGE_LABELS[stage - 1]
        frame.shrink = False
        frame.use_custom_color = True
        frame.color = _STAGE_COLORS[stage - 1]
        frame.location = (min_x - margin, min_y - margin)
        frame.width = (max_x - min_x) + 2.0 * margin
        frame.height = (max_y - min_y) + 2.0 * margin
        for n in members:
            n.parent = frame


class _ArchitectRunner:
    """Timer-driven, non-blocking AI graph architect (v2.1).

    Runs the LLM request in a background thread (``AsyncLLMTask``) and polls
    it via ``bpy.app.timers`` so the Blender UI never freezes while large
    JSON graphs are generated. While waiting, the status bar shows
    ``"AI Architect проектирует граф... (X.Xс)"``.

    Self-correction loop: on a JSON parse error the runner retries once,
    sending the ``JSONDecodeError`` text back to the model. A parsed graph
    is then validated against the live node registry (bl_idnames + socket
    references); validation errors are sent back to the model for up to two
    correction attempts. A valid graph is built on the main thread and
    re-laid-out topologically via :func:`auto_layout_graph`.
    """

    def __init__(self, tree, gen, scene):
        self.tree = tree
        self.gen = gen
        self.scene = scene
        self.task = None
        self.messages = []
        self.retry_count = 0
        self.validation_retries = 0
        self.is_running = False

    # -- public API ---------------------------------------------------------

    def start(self):
        """Snapshot the canvas, build the prompt and launch the first task."""
        prompt = self.gen.graph_prompt.strip()
        if self.gen.clear_existing:
            user_content = prompt
        else:
            snapshot, max_x = _snapshot_existing_nodes(self.tree)
            user_content = self._extend_prompt(prompt, snapshot, max_x)

        self.messages = [
            {"role": "system", "content": _get_system_prompt()},
            {"role": "user", "content": user_content},
        ]
        self.is_running = True
        self._launch_task()
        self._set_status("AI Architect проектирует граф... (0.0с)")
        self._tag_redraw()
        bpy.app.timers.register(self._tick, first_interval=0.1)

    def _extend_prompt(self, prompt, snapshot, max_x):
        """Append the existing-graph snapshot + Extend-mode instructions."""
        if not snapshot:
            return prompt
        max_x = 0.0 if max_x is None else max_x
        snap_json = json.dumps(snapshot, ensure_ascii=False)
        return (
            f"{prompt}\n\n"
            f"EXISTING GRAPH ON CANVAS (do NOT delete or modify these nodes):\n"
            f"{snap_json}\n\n"
            f"EXTEND MODE INSTRUCTIONS:\n"
            f"- Return ONLY the NEW nodes and links (do not repeat existing ones).\n"
            f"- Place new nodes to the RIGHT of the rightmost existing node "
            f"(x > {max_x:.0f}).\n"
            f"- To wire a new node into an existing node's output, reference the "
            f"existing node by its \"name\" (a string) in \"from_node\".\n"
            f"- Example: {{\"from_node\": \"Prompt\", \"from_socket\": \"Prompt\", "
            f"\"to_node\": 0, \"to_socket\": \"Prompt\"}} links the existing "
            f"\"Prompt\" node output into the new node with id 0.\n"
        )

    # -- timer loop ---------------------------------------------------------

    def _launch_task(self):
        self.task = AsyncLLMTask(lambda: _llm_request(self.messages))
        self.task.start()

    def _tick(self):
        """``bpy.app.timers`` callback. Returns the next interval or None."""
        if not self.is_running:
            return None
        try:
            if self.task is None or not self.task.done:
                elapsed = self.task.elapsed if self.task else 0.0
                self._set_status(
                    f"AI Architect проектирует граф... ({elapsed:.1f}с)")
                self._tag_redraw()
                return 0.1
            self._process_result()
        except Exception:  # noqa: BLE001
            print(f"[Qwen4 Architect] Runner error:\n{traceback.format_exc()}")
            self._finalize("AI Architect: internal error (see console)")
            return None
        return 0.1 if self.is_running else None

    def _process_result(self):
        """Parse the LLM reply; self-correct on JSON / validation errors."""
        if self.task.error is not None:
            err = self.task.error
            if isinstance(err, urllib.error.URLError):
                self._finalize(f"AI Architect: cannot connect ({err.reason})")
            else:
                self._finalize(f"AI Architect: LLM failed ({err})")
            return

        raw = self.task.code or ""
        try:
            gd = json.loads(_extract_json(raw))
        except json.JSONDecodeError as e:
            if self.retry_count < 1:
                self.retry_count += 1
                self.messages.append({"role": "assistant", "content": raw})
                self.messages.append({
                    "role": "user",
                    "content": (
                        f"Your response was not valid JSON: {e}. "
                        "Fix it and return ONLY valid JSON."
                    ),
                })
                self._set_status("AI Architect: invalid JSON, retrying...")
                self._launch_task()
                return
            self._finalize(f"AI Architect: invalid JSON ({e})")
            return

        # Validate the graph description (bl_idnames + socket references)
        # and self-correct up to two times by sending the errors back to
        # the model.
        errors = _validate_graph(gd, self._existing_map())
        if errors:
            if self.validation_retries < 2:
                self.validation_retries += 1
                self.messages.append({"role": "assistant", "content": raw})
                self.messages.append({
                    "role": "user",
                    "content": (
                        "Your graph JSON failed validation:\n- "
                        + "\n- ".join(errors[:12])
                        + "\nFix these issues and return ONLY the corrected "
                          "JSON."
                    ),
                })
                self._set_status(
                    f"AI Architect: graph validation failed "
                    f"({len(errors)} errors), retrying...")
                self._launch_task()
                return
            self._finalize(
                f"AI Architect: graph validation failed: {errors[0]}")
            return

        self._build_and_finalize(gd)
    
    def _existing_map(self):
        """Map existing node names -> nodes for Extend mode (None in Clear)."""
        if self.gen.clear_existing:
            return None
        return {
            n.name: n for n in self.tree.nodes
            if n.bl_idname not in (_ARCHITECT_BL_IDNAME, "NodeFrame")
        }

    def _build_and_finalize(self, gd):
        """Create the graph on the main thread, then auto-layout it."""
        if self.gen.clear_existing:
            self.gen.location = (-1000, 0)
            for n in [x for x in self.tree.nodes
                      if x.bl_idname != _ARCHITECT_BL_IDNAME]:
                self.tree.nodes.remove(n)
            existing_map = None
            base_x = 0.0
        else:
            existing_map = self._existing_map()
            _, max_x = _snapshot_existing_nodes(self.tree)
            base_x = 0.0 if max_x is None else max_x + 380.0

        nc, lc, new_nodes = _build_graph(self.tree, gd, existing_map)
        if nc == 0:
            self._finalize("AI Architect: empty graph")
            return

        # Automatic topological layout after every successful build.
        auto_layout_graph(self.tree, new_nodes, base_x=base_x)
        _group_into_frames(self.tree, new_nodes)
        self._finalize(f"Built: {nc} nodes, {lc} links")

        if self.gen.auto_execute:
            bpy.ops.qwen4.run_graph()

    # -- status / UI helpers -------------------------------------------------

    def _finalize(self, message):
        global _active_runner
        self.is_running = False
        _active_runner = None
        self._set_status(message)
        self._tag_redraw()
        print(f"[Qwen4 Architect] {message}")

    def _set_status(self, message):
        if self.scene is not None and hasattr(self.scene, "qwen4_props"):
            self.scene.qwen4_props.last_status = message

    def _tag_redraw(self):
        wm = bpy.context.window_manager
        if wm is None:
            return
        for win in wm.windows:
            for area in win.screen.areas:
                area.tag_redraw()


class Qwen4NodeGraphGenerator(Qwen4Node):
    """AI Architect v2.1 - builds a node graph from text (non-blocking).

    Non-blocking LLM generation (AsyncLLMTask + bpy.app.timers), Extend
    Existing mode (adds nodes to the right of the current graph), topological
    auto-layout after every build, a dynamic node catalogue built from the
    live registry and a self-correction loop (one JSON retry + up to two
    graph-validation retries).
    """
    bl_idname = "Qwen4NodeGraphGenerator"
    bl_label = "Graph Generator (AI Architect)"
    bl_width_default = 340
    bl_icon = 'URL'

    graph_prompt: bpy.props.StringProperty(name="Описание графа", default="", subtype='NONE')
    clear_existing: bpy.props.BoolProperty(name="Очистить старые ноды", default=True)
    auto_execute: bpy.props.BoolProperty(name="Сразу запустить граф", default=False)

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 340
        self.use_custom_color = True
        self.color = (0.32, 0.20, 0.42)

    def draw_node_body(self, context, layout):
        layout.prop(self, "graph_prompt", text="")
        layout.prop(self, "clear_existing", text="Очистить старые ноды")
        layout.prop(self, "auto_execute", text="Сразу запустить граф")
        layout.separator()
        row = layout.row()
        row.scale_y = 1.4
        row.operator("qwen4.build_ai_graph", text="Собрать граф (AI)", icon='NODETREE')

    def execute(self):
        pass


class Qwen4_OT_build_ai_graph(bpy.types.Operator):
    """Build a node graph from the AI Architect description."""
    bl_idname = "qwen4.build_ai_graph"
    bl_label = "Build AI Graph"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    def execute(self, context):
        global _active_runner

        tree = self._find_tree(context)
        if tree is None:
            self.report({'ERROR'}, "No Qwen4NodeTree found")
            return {'CANCELLED'}

        gen = None
        for n in tree.nodes:
            if n.bl_idname == "Qwen4NodeGraphGenerator":
                gen = n
                break
        if gen is None:
            self.report({'ERROR'}, "No Graph Generator node found")
            return {'CANCELLED'}

        prompt = gen.graph_prompt.strip()
        if not prompt:
            self.report({'WARNING'}, "Graph description is empty")
            return {'CANCELLED'}

        if _active_runner is not None:
            self.report({'WARNING'}, "AI Architect is already building a graph")
            return {'CANCELLED'}

        _active_runner = _ArchitectRunner(tree, gen, context.scene)
        _active_runner.start()

        self.report({'INFO'}, "AI Architect started (non-blocking)")
        return {'FINISHED'}

    def _find_tree(self, context):
        scene = context.scene
        if scene and hasattr(scene, 'qwen4_props'):
            t = bpy.data.node_groups.get(scene.qwen4_props.tree_name)
            if t and t.bl_idname == "Qwen4NodeTree": return t
        sd = getattr(context, 'space_data', None)
        t = getattr(sd, 'node_tree', None) if sd else None
        if t and t.bl_idname == "Qwen4NodeTree": return t
        for t in bpy.data.node_groups:
            if t.bl_idname == "Qwen4NodeTree": return t
        return None


CLASSES = (
    Qwen4NodeGraphGenerator,
    Qwen4_OT_build_ai_graph,
)
