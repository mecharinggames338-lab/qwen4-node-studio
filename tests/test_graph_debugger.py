# SPDX-License-Identifier: GPL-3.0-or-later
"""Test the Graph Test & Auto-Fix debugger (static audit + JSON patcher).

Verifies:
1. audit_graph returns [] for a clean Prompt -> LLM graph
2. empty prompt_text on a Prompt node is reported
3. dangling required input on an LLM node is reported
4. broken QWEN4_TEXT: reference is reported
5. ERROR status (node_status) and last_error property are reported
6. meta nodes (debugger, frames) are skipped
7. audit_graph reports socket type mismatches (stub tree)
8. apply_graph_patch handles all five patch keys
9. malformed JSON raises ValueError

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python tests/test_graph_debugger.py
"""

import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"


def _import_ng():
    """Import node_graph, enabling the addon first if needed."""
    try:
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph
    except ImportError:
        # Enable addon if not already enabled
        import addon_utils
        addon_utils.enable("bl_ext.user_default.qwen4_node_studio")
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph


def _get_tree(name):
    """Get or create a Qwen4NodeTree datablock and clear its nodes."""
    tree = bpy.data.node_groups.get(name)
    if tree is None:
        tree = bpy.data.node_groups.new(name, 'Qwen4NodeTree')
    for node in list(tree.nodes):
        tree.nodes.remove(node)
    return tree


def test_audit():
    """Static audit checks on a Prompt -> LLM graph."""
    _import_ng()
    from bl_ext.user_default.qwen4_node_studio.node_graph import (
        debugger_audit,
        node_status,
    )

    tree = _get_tree("TestDebuggerAuditTree")
    try:
        prompt = tree.nodes.new("Qwen4NodePrompt")
        prompt.name = "AuditPrompt"
        prompt.prompt_text = "a clean prompt"
        llm = tree.nodes.new("Qwen4NodeLLM")
        llm.name = "AuditLLM"
        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])

        # Test 1: clean graph -> no errors
        errors = debugger_audit.audit_graph(tree)
        assert errors == [], f"clean graph should audit clean, got {errors}"
        print("✓ Test 1: clean graph audits clean")

        # Test 2: empty prompt_text is reported
        prompt.prompt_text = ""
        errors = debugger_audit.audit_graph(tree)
        assert any("prompt_text" in e for e in errors), \
            f"empty prompt_text should be reported, got {errors}"
        print("✓ Test 2: empty prompt_text reported")
        prompt.prompt_text = "a clean prompt"

        # Test 3: dangling required input is reported
        tree.links.remove(llm.inputs["Prompt"].links[0])
        errors = debugger_audit.audit_graph(tree)
        assert any("required input 'Prompt' is empty" in e for e in errors), \
            f"dangling required input should be reported, got {errors}"
        print("✓ Test 3: dangling required input reported")
        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])

        # Test 4: broken QWEN4_TEXT: reference is reported
        tree.links.remove(llm.inputs["Prompt"].links[0])
        llm.inputs["Prompt"].default_value = "QWEN4_TEXT:NoSuchTextBlock"
        errors = debugger_audit.audit_graph(tree)
        assert any("NoSuchTextBlock" in e for e in errors), \
            f"broken text reference should be reported, got {errors}"
        print("✓ Test 4: broken QWEN4_TEXT reference reported")
        llm.inputs["Prompt"].default_value = ""
        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])

        # Test 5: ERROR status is reported
        node_status.set_status(llm, node_status.NodeStatus.ERROR)
        node_status.set_error(llm, "boom: connection refused")
        errors = debugger_audit.audit_graph(tree)
        assert any("runtime error" in e and "boom" in e for e in errors), \
            f"ERROR status should be reported, got {errors}"
        print("✓ Test 5: ERROR status reported")
        node_status.set_status(llm, node_status.NodeStatus.IDLE)
        node_status.set_error(llm, "")

        # Test 6: last_error property is reported
        llm.last_error = "socket timeout"
        errors = debugger_audit.audit_graph(tree)
        assert any("last_error" in e and "socket timeout" in e
                   for e in errors), \
            f"last_error property should be reported, got {errors}"
        print("✓ Test 6: last_error property reported")
        llm.last_error = ""

        # Test 7: meta nodes are skipped
        tree.nodes.new("Qwen4NodeGraphDebugger")
        tree.nodes.new("NodeFrame")
        errors = debugger_audit.audit_graph(tree)
        assert errors == [], f"meta nodes should be skipped, got {errors}"
        print("✓ Test 7: meta nodes skipped")
    finally:
        bpy.data.node_groups.remove(tree)

    print("✓ All debugger audit tests passed!")


def test_check_links_mismatch():
    """audit_graph reports socket type mismatches (stub tree)."""
    _import_ng()
    from bl_ext.user_default.qwen4_node_studio.node_graph import debugger_audit

    class StubSock:
        def __init__(self, name, bl_idname, node=None):
            self.name = name
            self.bl_idname = bl_idname
            self.node = node

    class StubNode:
        def __init__(self, name):
            self.name = name

    class StubLink:
        def __init__(self, fn, fs, tn, ts):
            self.from_node = fn
            self.from_socket = fs
            self.to_node = tn
            self.to_socket = ts

    class StubTree:
        def __init__(self, links):
            self.links = links
            self.nodes = []

    src = StubNode("SrcNode")
    dst = StubNode("DstNode")
    ok = StubLink(src, StubSock("Prompt", "NodeSocketString", src),
                  dst, StubSock("Prompt", "NodeSocketString", dst))
    bad = StubLink(src, StubSock("Prompt", "NodeSocketString", src),
                   dst, StubSock("Code", "NodeSocketObject", dst))
    tree = StubTree([ok, bad])

    errors = debugger_audit.audit_graph(tree)
    assert len(errors) == 1, f"exactly one mismatch expected, got {errors}"
    assert "incompatible socket types" in errors[0], errors[0]
    print("✓ Test: socket type mismatch reported")


def test_patcher():
    """apply_graph_patch handles all five patch keys + malformed JSON."""
    _import_ng()
    from bl_ext.user_default.qwen4_node_studio.node_graph import debugger_patcher

    tree = _get_tree("TestDebuggerPatchTree")
    try:
        prompt = tree.nodes.new("Qwen4NodePrompt")
        prompt.name = "PatchPrompt"
        llm = tree.nodes.new("Qwen4NodeLLM")
        llm.name = "PatchLLM"

        # Test 1: update_props
        patch = ('{"update_props": [{"node": "PatchPrompt",'
                 ' "props": {"prompt_text": "patched text"}}]}')
        applied = debugger_patcher.apply_graph_patch(tree, patch)
        assert "update_props" in applied, \
            f"update_props not applied: {applied}"
        assert prompt.prompt_text == "patched text", \
            f"prompt_text not patched, got {prompt.prompt_text!r}"
        print("✓ Test 1: update_props applied")

        # Test 2: remove_links
        tree.links.new(prompt.outputs["Prompt"], llm.inputs["Prompt"])
        patch = ('{"remove_links": [{"from_node": "PatchPrompt",'
                 ' "from_socket": "Prompt", "to_node": "PatchLLM",'
                 ' "to_socket": "Prompt"}]}')
        applied = debugger_patcher.apply_graph_patch(tree, patch)
        assert "remove_links" in applied, \
            f"remove_links not applied: {applied}"
        assert len(llm.inputs["Prompt"].links) == 0, "link should be removed"
        print("✓ Test 2: remove_links applied")

        # Test 3: add_links
        patch = ('{"add_links": [{"from_node": "PatchPrompt",'
                 ' "from_socket": "Prompt", "to_node": "PatchLLM",'
                 ' "to_socket": "Prompt"}]}')
        applied = debugger_patcher.apply_graph_patch(tree, patch)
        assert "add_links" in applied, f"add_links not applied: {applied}"
        assert len(llm.inputs["Prompt"].links) == 1, "link should be added"
        print("✓ Test 3: add_links applied")

        # Test 4: add_nodes
        patch = ('{"add_nodes": [{"bl_idname": "Qwen4NodePrompt",'
                 ' "name": "PatchPrompt2", "location": [400, 0],'
                 ' "props": {"prompt_text": "extra"}}]}')
        applied = debugger_patcher.apply_graph_patch(tree, patch)
        assert "add_nodes" in applied, f"add_nodes not applied: {applied}"
        p2 = tree.nodes.get("PatchPrompt2")
        assert p2 is not None, "node should be created"
        assert p2.prompt_text == "extra", "node props should be applied"
        print("✓ Test 4: add_nodes applied")

        # Test 5: remove_nodes
        patch = '{"remove_nodes": ["PatchPrompt2"]}'
        applied = debugger_patcher.apply_graph_patch(tree, patch)
        assert "remove_nodes" in applied, \
            f"remove_nodes not applied: {applied}"
        assert tree.nodes.get("PatchPrompt2") is None, "node should be removed"
        print("✓ Test 5: remove_nodes applied")

        # Test 6: malformed JSON raises ValueError
        for bad in ("not json at all", "{broken json}", ""):
            try:
                debugger_patcher.apply_graph_patch(tree, bad)
            except ValueError:
                pass  # expected
            else:
                raise AssertionError(f"malformed JSON should raise: {bad!r}")
        print("✓ Test 6: malformed JSON raises ValueError")
    finally:
        bpy.data.node_groups.remove(tree)

    print("✓ All debugger patcher tests passed!")


if __name__ == "__main__":
    test_audit()
    test_check_links_mismatch()
    test_patcher()
    print("\n🎉 All debugger tests passed!")