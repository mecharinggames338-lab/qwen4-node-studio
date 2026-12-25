# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression test for the Workflow Library + reroute-aware serialization.

Verifies:
  1. The bundled ``workflows/`` library ships the two v7.0 templates and
     ``_library_names()`` lists them; both deserialize cleanly.
  2. ``_sanitize_workflow_name()`` strips unsafe characters.
  3. ``_serialize_tree()`` records ``eff_from_node``/``eff_from_socket`` for
     links originating from a NodeReroute.
  4. A serialize -> deserialize round-trip preserves the reroute chain.
  5. When the reroute node is missing from the file, the ``eff_*`` fallback
     re-creates the link from the real source (data flow survives).
  6. Both library operators are registered.

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python tests/test_workflow_library.py
"""

import json
import os

import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"

FAILS = []


def _import_wm():
    """Import workspace_manager, enabling the addon first if needed."""
    try:
        from bl_ext.user_default.qwen4_node_studio.ui import workspace_manager
        wm = workspace_manager
    except ImportError:
        try:
            bpy.ops.preferences.addon_enable(module=MOD)
        except Exception:  # noqa: BLE001, S110
            pass
        from bl_ext.user_default.qwen4_node_studio.ui import workspace_manager
        wm = workspace_manager
    # Ensure the addon is actually registered (idempotent).
    if not hasattr(bpy.ops.qwen4, "save_library_workflow"):
        try:
            bpy.ops.preferences.addon_enable(module=MOD)
        except Exception:  # noqa: BLE001, S110
            pass
    return wm


def check(label, cond):
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        FAILS.append(label)


def main():
    wm = _import_wm()

    # 1. bundled templates -----------------------------------------------------
    names = wm._library_names()
    check("library lists studio_tank", "studio_tank" in names)
    check("library lists panelka_building", "panelka_building" in names)

    expected = {"studio_tank": (5, 4), "panelka_building": (6, 5)}
    lib_dir = wm._library_dir()
    for stem, (exp_nodes, exp_links) in expected.items():
        path = os.path.join(lib_dir, stem + ".json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                tdata = json.load(fh)
        except (OSError, ValueError) as exc:
            check(f"template {stem} loads", False)
            print(f"       {exc}")
            continue
        scratch = bpy.data.node_groups.new(
            f"Qwen4LibTpl_{stem}", 'Qwen4NodeTree')
        try:
            tnc, tlc = wm._deserialize_tree(scratch, tdata)
            check(f"template {stem} deserializes fully "
                  f"({exp_nodes} nodes / {exp_links} links)",
                  (tnc, tlc) == (exp_nodes, exp_links))
        finally:
            bpy.data.node_groups.remove(scratch)

    # 2. name sanitising --------------------------------------------------------
    check("sanitize strips unsafe chars",
          wm._sanitize_workflow_name("  My/Graph:1 ") == "MyGraph1")
    check("sanitize handles empty", wm._sanitize_workflow_name("") == "")
    check("sanitize handles dots-only",
          wm._sanitize_workflow_name("...") == "")
    check("sanitize handles None", wm._sanitize_workflow_name(None) == "")

    # 3-5. reroute-aware serialization ------------------------------------------
    src = bpy.data.node_groups.new("Qwen4LibSrc", 'Qwen4NodeTree')
    dst = bpy.data.node_groups.new("Qwen4LibDst", 'Qwen4NodeTree')
    try:
        prompt = src.nodes.new("Qwen4NodePrompt")
        prompt.name = "LibPrompt"
        prompt.prompt_text = "library round-trip"
        rr = src.nodes.new("NodeReroute")
        rr.name = "LibReroute"
        exec_node = src.nodes.new("Qwen4NodeExecCode")
        exec_node.name = "LibExec"
        src.links.new(prompt.outputs["Prompt"], rr.inputs["Input"])
        src.links.new(rr.outputs["Output"], exec_node.inputs["Code"])

        data = wm._serialize_tree(src)

        rr_link = next(
            (ld for ld in data["links"] if ld["from_node"] == "LibReroute"),
            None,
        )
        check("reroute link records eff_from_node",
              rr_link is not None
              and rr_link.get("eff_from_node") == "LibPrompt")
        check("reroute link records eff_from_socket",
              rr_link is not None
              and rr_link.get("eff_from_socket") == "Prompt")

        # 4. round-trip preserves the reroute chain -----------------------------
        nc, lc = wm._deserialize_tree(dst, data)
        check("round-trip node count", nc == 3 and len(dst.nodes) == 3)
        check("round-trip link count", lc == 2 and len(dst.links) == 2)

        # 5. eff_* fallback when the reroute is missing -------------------------
        data_no_rr = {
            "tree_name": data["tree_name"],
            "nodes": [
                nd for nd in data["nodes"] if nd["type"] != "NodeReroute"
            ],
            "links": data["links"],
        }
        nc2, lc2 = wm._deserialize_tree(dst, data_no_rr)
        check("fallback drops reroute node",
              nc2 == 2 and len(dst.nodes) == 2)
        check("fallback re-creates link via eff_*",
              lc2 == 1 and len(dst.links) == 1)
        if len(dst.links) == 1:
            link = dst.links[0]
            check("fallback link source is the real node",
                  link.from_node.name == "LibPrompt"
                  and link.from_socket.name == "Prompt")
            check("fallback link target is intact",
                  link.to_node.name == "LibExec"
                  and link.to_socket.name == "Code")
    finally:
        bpy.data.node_groups.remove(src)
        bpy.data.node_groups.remove(dst)

    # 6. operators registered ----------------------------------------------------
    check("save_library_workflow registered",
          hasattr(bpy.ops.qwen4, "save_library_workflow"))
    check("load_library_workflow registered",
          hasattr(bpy.ops.qwen4, "load_library_workflow"))

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILURE(S)")
        for f in FAILS:
            print("  - " + f)
        raise SystemExit(1)
    print("RESULT: ALL CHECKS PASSED")


if __name__ == "__main__":
    main()