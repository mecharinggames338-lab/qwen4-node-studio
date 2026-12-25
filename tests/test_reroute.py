# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression test for NodeReroute transparency (node_graph/reroute.py).

Verifies:
  1. ``is_reroute()`` detects built-in ``NodeReroute`` nodes (None-safe).
  2. ``resolve_reroute_source()`` walks upstream through reroute chains and
     returns the real source socket; plain links pass through unchanged.
  3. ``resolve_reroute_target()`` mirrors that walk downstream.
  4. A broken reroute (unlinked input) falls back to its own socket.
  5. The depth cap keeps pathological chains from hanging.
  6. ``graph_cache`` excludes reroutes from hashing and caching.

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python tests/test_reroute.py
"""

import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"

FAILS = []


def _import_ng():
    """Import node_graph, enabling the addon first if needed."""
    try:
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph
    except ImportError:
        try:
            bpy.ops.preferences.addon_enable(module=MOD)
        except Exception:  # noqa: BLE001, S110
            pass
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph


def check(label, cond):
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        FAILS.append(label)


def main():
    _import_ng()
    from bl_ext.user_default.qwen4_node_studio.node_graph import graph_cache, reroute

    tree = bpy.data.node_groups.new("Qwen4RerouteTest", 'Qwen4NodeTree')
    try:
        prompt = tree.nodes.new("Qwen4NodePrompt")
        prompt.name = "RR_Prompt"
        llm = tree.nodes.new("Qwen4NodeLLM")
        llm.name = "RR_LLM"
        rr1 = tree.nodes.new("NodeReroute")
        rr1.name = "RR_R1"
        rr2 = tree.nodes.new("NodeReroute")
        rr2.name = "RR_R2"
        exec_node = tree.nodes.new("Qwen4NodeExecCode")
        exec_node.name = "RR_Exec"

        # 1. is_reroute ------------------------------------------------------
        check("is_reroute detects NodeReroute", reroute.is_reroute(rr1))
        check("is_reroute ignores regular nodes",
              not reroute.is_reroute(prompt))
        check("is_reroute is None-safe", not reroute.is_reroute(None))

        # Chain: Prompt -> LLM -> R1 -> R2 -> Exec
        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        tree.links.new(llm.outputs["Code"], rr1.inputs["Input"])
        tree.links.new(rr1.outputs["Output"], rr2.inputs["Input"])
        tree.links.new(rr2.outputs["Output"], exec_node.inputs["Code"])

        link_p_llm = prompt.outputs["Prompt"].links[0]
        link_llm_r1 = llm.outputs["Code"].links[0]
        link_r2_exec = rr2.outputs["Output"].links[0]

        # 2. resolve_reroute_source ------------------------------------------
        # NOTE: bpy_struct wrappers are recreated per access, so sockets are
        # compared with ``==`` (RNA-pointer equality), never ``is``.
        check("plain link passes through",
              reroute.resolve_reroute_source(link_p_llm)
              == prompt.outputs["Prompt"])
        check("link into reroute keeps its source",
              reroute.resolve_reroute_source(link_llm_r1)
              == llm.outputs["Code"])
        check("reroute chain resolves to real source",
              reroute.resolve_reroute_source(link_r2_exec)
              == llm.outputs["Code"])

        # 3. resolve_reroute_target ------------------------------------------
        check("link out of reroute keeps its target",
              reroute.resolve_reroute_target(link_r2_exec)
              == exec_node.inputs["Code"])
        check("reroute chain resolves to real target",
              reroute.resolve_reroute_target(link_llm_r1)
              == exec_node.inputs["Code"])

        # 4. broken reroute ----------------------------------------------------
        rr3 = tree.nodes.new("NodeReroute")
        rr3.name = "RR_R3"
        tree.links.new(rr3.outputs["Output"], exec_node.inputs["Code"])
        link_r3 = rr3.outputs["Output"].links[0]
        check("broken reroute falls back to own output",
              reroute.resolve_reroute_source(link_r3)
              == rr3.outputs["Output"])
        check("broken reroute target resolves normally",
              reroute.resolve_reroute_target(link_r3)
              == exec_node.inputs["Code"])

        # 5. depth cap ----------------------------------------------------------
        prev_out = prompt.outputs["Prompt"]
        last_link = None
        for i in range(150):
            rr = tree.nodes.new("NodeReroute")
            rr.name = f"RR_Deep_{i}"
            tree.links.new(prev_out, rr.inputs["Input"])
            last_link = rr.inputs["Input"].links[0]
            prev_out = rr.outputs["Output"]
        resolved_deep = reroute.resolve_reroute_source(last_link)
        check("depth-capped chain returns a usable socket",
              resolved_deep is not None)

        # 6. cache exclusion ----------------------------------------------------
        check("reroute is never hashed", graph_cache.hash_node(rr1) == "")
        check("reroute is never cached", not graph_cache.should_cache(rr1))
    finally:
        bpy.data.node_groups.remove(tree)

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILURE(S)")
        for f in FAILS:
            print("  - " + f)
        raise SystemExit(1)
    print("RESULT: ALL CHECKS PASSED")


if __name__ == "__main__":
    main()