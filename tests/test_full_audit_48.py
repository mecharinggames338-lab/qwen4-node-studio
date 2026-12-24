# SPDX-License-Identifier: GPL-3.0-or-later
"""Full 48-node stress audit for Qwen4 Comfy & Node Studio (Blender 5.1).

Prepares a real test scene (mesh + material + UV, armature, empty, text),
then creates *every* registered ``Qwen4Node*`` node and:

  1. validates ``bl_icon`` and every ``icon='...'`` literal in the source
     against the live Blender 5.1 icon enum;
  2. runs ``execute()`` (async nodes go through ``run_async_generator_sync``
     with a mocked LLM that returns valid bpy code creating ``TestObj``);
  3. exercises the graph cache (hash / snapshot / restore);
  4. captures *every* exception, socket-name problem and API incompatibility.

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python tests/test_full_audit_48.py
"""

import os
import re
import sys
import traceback

import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"

# ---------------------------------------------------------------------------
# Mocked LLM — returns valid bpy code that creates a TestObj via data API.
# ---------------------------------------------------------------------------

MOCK_CODE = (
    "import bpy\n"
    "_m = bpy.data.meshes.new('TestObjMesh')\n"
    "_o = bpy.data.objects.new('TestObj', _m)\n"
    "_s = bpy.context.scene\n"
    "if _s is not None:\n"
    "    _s.collection.objects.link(_o)\n"
)


def _mock_request_llm(messages, api_url=None, model_name=None,
                      temperature=0.0, timeout=None):
    """Stand-in for ``llm_client.request_llm`` — always returns MOCK_CODE."""
    return (MOCK_CODE, "stop")


def _patch_llm(ng):
    """Patch every LLM entry point used by the nodes with the mock."""
    ng.llm_client.request_llm = _mock_request_llm
    for name in ("nodes_ai", "nodes_builders", "nodes_extended",
                 "nodes_v3", "nodes_v4", "nodes_v6"):
        mod = getattr(ng, name, None)
        if mod is not None and hasattr(mod, "request_llm"):
            mod.request_llm = _mock_request_llm
    dbg = getattr(ng, "node_debugger", None)
    if dbg is not None and hasattr(dbg, "_llm_request"):
        dbg._llm_request = lambda *a, **k: MOCK_CODE


def _import_ng():
    """Import node_graph, enabling the addon first if needed."""
    try:
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph
    except ImportError:
        import addon_utils
        addon_utils.enable(MOD)
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph


# ---------------------------------------------------------------------------
# Icon validation
# ---------------------------------------------------------------------------

def _valid_icons():
    """Return the set of valid Blender 5.1 icon identifiers."""
    prop = bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"]
    return {item.identifier for item in prop.enum_items}


def _scan_source_icons(addon_dir):
    """Statically extract every icon literal from the addon source."""
    pattern = re.compile(r"""(?:bl_icon|icon)\s*=\s*['"]([A-Z0-9_]+)['"]""")
    found = {}
    for root, _dirs, files in os.walk(addon_dir):
        if "__pycache__" in root:
            continue
        for fn in files:
            if not fn.endswith(".py"):
                continue
            path = os.path.join(root, fn)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    text = fh.read()
            except (OSError, UnicodeDecodeError):
                continue
            for match in pattern.finditer(text):
                icon = match.group(1)
                found.setdefault(icon, []).append(
                    os.path.relpath(path, addon_dir))
    return found


# ---------------------------------------------------------------------------
# Test scene preparation
# ---------------------------------------------------------------------------

_AUDIT_NAMES = ("AuditMesh", "AuditRig", "AuditEmpty", "AuditText",
                "TestObj")


def _cleanup_scene():
    """Remove leftover audit datablocks from previous runs."""
    for name in _AUDIT_NAMES:
        obj = bpy.data.objects.get(name)
        if obj is not None:
            bpy.data.objects.remove(obj, do_unlink=True)
    for coll in (bpy.data.meshes, bpy.data.armatures, bpy.data.curves):
        for name in ("AuditMesh", "AuditRigArm", "AuditText"):
            data = coll.get(name)
            if data is not None:
                try:
                    coll.remove(data)
                except (TypeError, RuntimeError):
                    pass
    mat = bpy.data.materials.get("AuditMat")
    if mat is not None:
        bpy.data.materials.remove(mat)


def _setup_scene():
    """Create AuditMesh / AuditRig / AuditEmpty / AuditText; return them."""
    import bmesh

    _cleanup_scene()
    scene = bpy.context.scene
    if scene is None:
        scene = bpy.data.scenes[0]

    # --- AuditMesh: cube with material + UV ---
    mesh = bpy.data.meshes.new("AuditMesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2.0)
    bm.to_mesh(mesh)
    bm.free()
    audit_mesh = bpy.data.objects.new("AuditMesh", mesh)
    scene.collection.objects.link(audit_mesh)
    if not mesh.uv_layers:
        mesh.uv_layers.new(name="UVMap")
    mat = bpy.data.materials.new("AuditMat")
    mesh.materials.append(mat)

    # --- AuditRig: armature with two bones ---
    # edit_bones require edit mode; in background we enter it via a full
    # temp_override (window/scene/view_layer/object) so the bones persist.
    arm_data = bpy.data.armatures.new("AuditRigArm")
    audit_rig = bpy.data.objects.new("AuditRig", arm_data)
    scene.collection.objects.link(audit_rig)
    try:
        audit_rig.select_set(True)
        bpy.context.view_layer.objects.active = audit_rig
        window = (bpy.context.window_manager.windows[0]
                  if bpy.context.window_manager.windows else None)
        with bpy.context.temp_override(
                window=window, scene=scene,
                view_layer=bpy.context.view_layer,
                object=audit_rig, active_object=audit_rig,
                selected_editable_objects=[audit_rig]):
            bpy.ops.object.mode_set(mode='EDIT')
            bone = arm_data.edit_bones.new("Bone")
            bone.head = (0.0, 0.0, 0.0)
            bone.tail = (0.0, 0.0, 1.0)
            bone2 = arm_data.edit_bones.new("Bone_001")
            bone2.head = (0.0, 0.0, 1.0)
            bone2.tail = (0.0, 0.0, 2.0)
            bone2.parent = bone
            bone2.use_connect = True
            bpy.ops.object.mode_set(mode='OBJECT')
    except (RuntimeError, AttributeError) as exc:
        print(f"[audit] armature bone setup note: {exc}")

    # --- AuditEmpty ---
    audit_empty = bpy.data.objects.new("AuditEmpty", None)
    audit_empty.empty_display_type = 'PLAIN_AXES'
    scene.collection.objects.link(audit_empty)

    # --- AuditText: FONT-curve text object ---
    font_curve = bpy.data.curves.new("AuditText", type='FONT')
    font_curve.body = "Audit"
    audit_text = bpy.data.objects.new("AuditText", font_curve)
    scene.collection.objects.link(audit_text)

    # Make AuditMesh the active/selected object (background-safe).
    try:
        for obj in scene.objects:
            obj.select_set(False)
        audit_mesh.select_set(True)
        bpy.context.view_layer.objects.active = audit_mesh
    except (RuntimeError, AttributeError) as exc:
        print(f"[audit] active-object setup note: {exc}")

    # Keep rendering cheap so heavy nodes stay fast in background.
    try:
        scene.render.resolution_percentage = 10
        scene.frame_start = 1
        scene.frame_end = 2
    except (AttributeError, RuntimeError):
        pass

    return {
        "mesh": audit_mesh,
        "rig": audit_rig,
        "empty": audit_empty,
        "text": audit_text,
    }


# Nodes that semantically need an armature rather than a mesh for object inputs.
_RIG_NODES = {"Qwen4NodePoseController"}


def _setup_node_inputs(node, objs):
    """Populate object sockets with audit objects; give strings a prompt."""
    target = objs["rig"] if node.bl_idname in _RIG_NODES else objs["mesh"]
    for sock in node.inputs:
        try:
            if not hasattr(sock, "default_value"):
                continue
            if sock.bl_idname == "NodeSocketObject":
                sock.default_value = target
            elif (sock.bl_idname == "NodeSocketString"
                  and not sock.default_value):
                sock.default_value = "audit test prompt"
        except (AttributeError, RuntimeError) as exc:
            print(f"[audit] input setup {node.bl_idname}/{sock.name}: {exc}")
# ---------------------------------------------------------------------------
# Single-node audit
# ---------------------------------------------------------------------------

def _audit_one_node(tree, bl_idname, info, objs, valid_icons, graph_cache):
    """Create, populate, execute and cache-audit one node. Returns a result."""
    res = {
        "bl_idname": bl_idname,
        "label": info.bl_label,
        "icon": info.bl_icon,
        "icon_ok": info.bl_icon in valid_icons,
        "create_ok": True,
        "execute_ok": True,
        "cache_ok": True,
        "errors": [],
        "warnings": [],
    }
    if not res["icon_ok"]:
        res["warnings"].append(f"invalid bl_icon: {info.bl_icon!r}")

    node = None
    try:
        node = tree.nodes.new(type=bl_idname)
    except Exception:  # noqa: BLE001
        res["create_ok"] = False
        res["errors"].append("node creation:\n" + traceback.format_exc())
        return res

    # Socket-name sanity (empty / whitespace-only names).  Inputs and
    # outputs are checked separately: a node may legitimately expose the
    # same name (e.g. "Target") on both an input and an output socket.
    for sock_list, kind in ((node.inputs, "input"), (node.outputs, "output")):
        seen = set()
        for sock in sock_list:
            nm = sock.name
            if not nm or not nm.strip():
                res["warnings"].append(
                    f"empty {kind} socket name ({sock.bl_idname})")
            if nm in seen:
                res["warnings"].append(
                    f"duplicate {kind} socket name: {nm!r}")
            seen.add(nm)

    try:
        _setup_node_inputs(node, objs)
    except Exception:  # noqa: BLE001
        res["errors"].append("input setup:\n" + traceback.format_exc())

    # execute() — async nodes internally drive run_async_generator_sync.
    try:
        node.execute()
    except Exception:  # noqa: BLE001
        res["execute_ok"] = False
        res["errors"].append("execute():\n" + traceback.format_exc())

    # graph_cache: hash / snapshot / restore must not raise.
    try:
        graph_cache.hash_node(node)
        entry = graph_cache.snapshot(node)
        if entry is not None:
            graph_cache.restore(node, entry)
    except Exception:  # noqa: BLE001
        res["cache_ok"] = False
        res["errors"].append("graph_cache:\n" + traceback.format_exc())

    try:
        tree.nodes.remove(node)
    except Exception:  # noqa: BLE001, S110
        pass
    return res


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def test_full_audit_48():
    ng = _import_ng()
    _patch_llm(ng)
    import bl_ext.user_default.qwen4_node_studio as pkg
    from bl_ext.user_default.qwen4_node_studio.node_graph import (
        graph_cache,
        node_registry,
    )

    valid_icons = _valid_icons()
    registry = node_registry.get_registry()
    addon_dir = os.path.dirname(pkg.__file__)

    print(f"=== Blender {bpy.app.version_string} | valid icons: "
          f"{len(valid_icons)} | registered nodes: {len(registry)} ===")

    # Static icon scan across the whole addon source.
    source_icons = _scan_source_icons(addon_dir)
    invalid_source_icons = {
        ic: files for ic, files in source_icons.items()
        if ic not in valid_icons
    }

    results = []
    bl_idnames = sorted(registry.keys())
    print(f"=== Auditing {len(bl_idnames)} nodes (fresh scene each) ===")
    for bl_idname in bl_idnames:
        info = registry[bl_idname]
        objs = _setup_scene()
        tree = bpy.data.node_groups.new(
            f"AuditTree_{bl_idname}", 'Qwen4NodeTree')
        try:
            res = _audit_one_node(
                tree, bl_idname, info, objs, valid_icons, graph_cache)
        finally:
            try:
                bpy.data.node_groups.remove(tree)
            except RuntimeError:
                pass
        results.append(res)
        ok = (res["create_ok"] and res["execute_ok"]
              and res["cache_ok"] and res["icon_ok"])
        print(f"[{'PASS' if ok else 'FAIL'}] {bl_idname}")
        for err in res["errors"]:
            print(f"   ERROR: {err}")
        for warn in res["warnings"]:
            print(f"   WARN: {warn}")

    # ---- Report ----
    passed = [r for r in results
              if r["create_ok"] and r["execute_ok"]
              and r["cache_ok"] and r["icon_ok"]]
    failed = [r for r in results if r not in passed]
    total_warnings = sum(len(r["warnings"]) for r in results)
    total_warnings += len(invalid_source_icons)

    print("\n" + "=" * 60)
    print("FULL AUDIT REPORT")
    print("=" * 60)
    print(f"Nodes: {len(results)} | PASS: {len(passed)} | FAIL: {len(failed)}")
    if failed:
        print("\n--- FAILED NODES ---")
        for r in failed:
            print(f"* {r['bl_idname']} ({r['label']})")
            for err in r["errors"]:
                print(err)
    if invalid_source_icons:
        print("\n--- INVALID SOURCE ICONS ---")
        for ic, files in sorted(invalid_source_icons.items()):
            print(f"* {ic}  (in {sorted(set(files))})")
    warn_nodes = [r for r in results if r["warnings"]]
    if warn_nodes:
        print("\n--- NODE WARNINGS ---")
        for r in warn_nodes:
            for w in r["warnings"]:
                print(f"* {r['bl_idname']}: {w}")

    print("\n" + "=" * 60)
    if not failed and total_warnings == 0:
        print(f"RESULT: {len(passed)}/{len(results)} PASS "
              f"(0 errors, 0 warnings)")
        print("FULL_AUDIT_OK")
    else:
        print(f"RESULT: {len(passed)}/{len(results)} PASS "
              f"({len(failed)} errors, {total_warnings} warnings)")
        print("FULL_AUDIT_FAILED")
    print("=" * 60)

    # Cleanup audit scene objects.
    _cleanup_scene()
    return len(failed) == 0 and total_warnings == 0


if __name__ == "__main__":
    ok = test_full_audit_48()
    sys.exit(0 if ok else 1)