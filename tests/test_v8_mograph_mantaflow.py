# SPDX-License-Identifier: GPL-3.0-or-later
"""v8.0 Motion & Mantaflow VFX Suite test for Qwen4 Comfy & Node Studio.

Verifies the two new nodes against the live Blender 5.1 build:

  * ``Qwen4NodeMoGraphEffector`` — builds a Geometry Nodes rig (grid of
    instances scaled / offset in Z by distance to an effector empty) and
    attaches a NODES modifier to the target object.
  * ``Qwen4NodeMantaflowSim`` — configures a Mantaflow flow + domain for
    each preset (SMOKE / FIRE / LIQUID), bakes the timeline and returns the
    domain object.

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python tests/test_v8_mograph_mantaflow.py
"""

import sys
import traceback

import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"

_RESULTS = []


def _check(label, condition, detail=""):
    """Record and print a single assertion result."""
    ok = bool(condition)
    _RESULTS.append((label, ok))
    mark = "PASS" if ok else "FAIL"
    suffix = f"  ({detail})" if detail else ""
    print(f"[{mark}] {label}{suffix}")
    return ok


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


def _cleanup():
    """Remove datablocks created by the v8 nodes between runs."""
    for name in ("Qwen4_MoGraph_Instance", "Qwen4_MoGraph_Effector",
                 "Qwen4_Mantaflow_Domain", "Qwen4_Mantaflow_Emitter"):
        obj = bpy.data.objects.get(name)
        if obj is not None:
            bpy.data.objects.remove(obj, do_unlink=True)
    for ng_name in ("Qwen4_MoGraph_Effector_Nodes",):
        ng = bpy.data.node_groups.get(ng_name)
        if ng is not None:
            bpy.data.node_groups.remove(ng)
    for mat_name in ("Qwen4_Volume_Smoke", "Qwen4_Volume_Fire"):
        mat = bpy.data.materials.get(mat_name)
        if mat is not None:
            bpy.data.materials.remove(mat)


def _make_tree():
    return bpy.data.node_groups.new("V8TestTree", 'Qwen4NodeTree')


def _remove_tree(tree):
    try:
        bpy.data.node_groups.remove(tree)
    except RuntimeError:
        pass


# ---------------------------------------------------------------------------
# Qwen4NodeMoGraphEffector
# ---------------------------------------------------------------------------

def _test_mograph(ng):
    print("\n=== Qwen4NodeMoGraphEffector ===")
    from bl_ext.user_default.qwen4_node_studio.node_graph import nodes_v8

    _check("MoGraph class exists",
           hasattr(nodes_v8, "Qwen4NodeMoGraphEffector"))
    _check("MoGraph in CLASSES",
           nodes_v8.Qwen4NodeMoGraphEffector in nodes_v8.CLASSES)

    tree = _make_tree()
    try:
        node = tree.nodes.new(type="Qwen4NodeMoGraphEffector")
        _check("MoGraph node created", node is not None)
        _check("MoGraph bl_label",
               node.bl_label == "MoGraph Field Effector", node.bl_label)
        _check("MoGraph bl_icon", node.bl_icon == 'MOD_ARRAY', node.bl_icon)
        _check("MoGraph custom colour", node.use_custom_color)

        in_names = [s.name for s in node.inputs]
        out_names = [s.name for s in node.outputs]
        _check("MoGraph has Target input", "Target" in in_names, str(in_names))
        _check("MoGraph has Target output", "Target" in out_names, str(out_names))

        _check("MoGraph grid_x default", node.grid_x == 10, str(node.grid_x))
        _check("MoGraph spacing default", abs(node.spacing - 0.6) < 1e-4,
               str(node.spacing))
        _check("MoGraph push_z default", abs(node.push_z - 1.2) < 1e-4,
               str(node.push_z))

        res = node.execute()
        _check("MoGraph execute FINISHED", res == {'FINISHED'}, str(res))

        inst = bpy.data.objects.get("Qwen4_MoGraph_Instance")
        _check("MoGraph instance object created", inst is not None)
        eff = bpy.data.objects.get("Qwen4_MoGraph_Effector")
        _check("MoGraph effector empty created", eff is not None)

        matrix_obj = inst
        nodes_mods = [m for m in matrix_obj.modifiers if m.type == 'NODES']
        _check("MoGraph NODES modifier attached", len(nodes_mods) >= 1,
               str([m.name for m in matrix_obj.modifiers]))

        ng_data = bpy.data.node_groups.get("Qwen4_MoGraph_Effector_Nodes")
        _check("MoGraph node group exists", ng_data is not None)
        if ng_data is not None:
            types = {n.bl_idname for n in ng_data.nodes}
            for expected in ('GeometryNodeMeshGrid',
                             'GeometryNodeMeshToPoints',
                             'GeometryNodeInstanceOnPoints',
                             'GeometryNodeRealizeInstances'):
                _check(f"MoGraph group has {expected}", expected in types)
    except Exception:  # noqa: BLE001
        _check("MoGraph test body", False, traceback.format_exc())
    finally:
        _remove_tree(tree)


# ---------------------------------------------------------------------------
# Qwen4NodeMantaflowSim
# ---------------------------------------------------------------------------

def _test_mantaflow(ng):
    print("\n=== Qwen4NodeMantaflowSim ===")
    from bl_ext.user_default.qwen4_node_studio.node_graph import nodes_v8

    _check("Mantaflow class exists", hasattr(nodes_v8, "Qwen4NodeMantaflowSim"))
    _check("Mantaflow in CLASSES",
           nodes_v8.Qwen4NodeMantaflowSim in nodes_v8.CLASSES)

    tree = _make_tree()
    try:
        node = tree.nodes.new(type="Qwen4NodeMantaflowSim")
        _check("Mantaflow node created", node is not None)
        _check("Mantaflow bl_label",
               node.bl_label == "Mantaflow Fluid & Smoke", node.bl_label)
        _check("Mantaflow bl_icon", node.bl_icon == 'MOD_FLUIDSIM',
               node.bl_icon)
        _check("Mantaflow custom colour", node.use_custom_color)

        in_names = [s.name for s in node.inputs]
        out_names = [s.name for s in node.outputs]
        _check("Mantaflow has Target input", "Target" in in_names, str(in_names))
        _check("Mantaflow has Target output", "Target" in out_names, str(out_names))

        _check("Mantaflow sim_preset default", node.sim_preset == 'SMOKE',
               node.sim_preset)
        _check("Mantaflow resolution default", node.resolution == 48,
               str(node.resolution))
        _check("Mantaflow target_frame default", node.target_frame == 25,
               str(node.target_frame))

        for preset in ('SMOKE', 'FIRE', 'LIQUID'):
            node.sim_preset = preset
            node.resolution = 24
            node.target_frame = 5
            try:
                res = node.execute()
            except Exception:  # noqa: BLE001
                _check(f"Mantaflow {preset} execute", False,
                       traceback.format_exc())
                continue
            _check(f"Mantaflow {preset} execute FINISHED",
                   res == {'FINISHED'}, str(res))
            domain = bpy.data.objects.get("Qwen4_Mantaflow_Domain")
            _check(f"Mantaflow {preset} domain created", domain is not None)
            if domain is not None:
                dom_mods = [m for m in domain.modifiers if m.type == 'FLUID']
                _check(f"Mantaflow {preset} FLUID modifier",
                       len(dom_mods) >= 1)
                if dom_mods:
                    dom = dom_mods[0].domain_settings
                    expected_type = 'LIQUID' if preset == 'LIQUID' else 'GAS'
                    _check(f"Mantaflow {preset} domain_type",
                           dom.domain_type == expected_type, dom.domain_type)
                    _check(f"Mantaflow {preset} cache_type ALL",
                           dom.cache_type == 'ALL', dom.cache_type)
                    _check(f"Mantaflow {preset} cache_frame_end",
                           dom.cache_frame_end == 5, str(dom.cache_frame_end))
            if domain is not None:
                bpy.data.objects.remove(domain, do_unlink=True)
    except Exception:  # noqa: BLE001
        _check("Mantaflow test body", False, traceback.format_exc())
    finally:
        _remove_tree(tree)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def test_v8_mograph_mantaflow():
    ng = _import_ng()
    _cleanup()
    try:
        _test_mograph(ng)
        _test_mantaflow(ng)
    finally:
        _cleanup()

    passed = sum(1 for _l, ok in _RESULTS if ok)
    failed = [l for l, ok in _RESULTS if not ok]
    print("\n" + "=" * 60)
    print(f"V8 SUITE TEST: {passed}/{len(_RESULTS)} PASS")
    if failed:
        print("--- FAILED ---")
        for label in failed:
            print(f"* {label}")
        print("V8_TEST_FAILED")
    else:
        print("V8_TEST_OK")
    print("=" * 60)
    return len(failed) == 0


if __name__ == "__main__":
    ok = test_v8_mograph_mantaflow()
    sys.exit(0 if ok else 1)