# SPDX-License-Identifier: GPL-3.0-or-later
"""Test script for node search palette.

Run with: blender --background --python test_palette.py
"""

import sys

import bpy


def test_operator_registered():
    """Test that the node search palette operator is registered."""
    print("\n=== Testing Operator Registration ===")
    
    # ``bpy.ops.node.<name>`` raises AttributeError when the operator is not
    # registered, so probe with hasattr instead of touching the attribute.
    if hasattr(bpy.ops.node, "qwen4_search_palette"):
        print("✓ Operator 'node.qwen4_search_palette' is registered")
        return True
    print("✗ Operator 'node.qwen4_search_palette' NOT found")
    return False


def test_registry():
    """Test that the node registry works."""
    print("\n=== Testing Node Registry ===")
    
    try:
        # Import from the registered addon
        from bl_ext.user_default.qwen4_node_studio.node_graph import node_registry
        
        # Invalidate cache to ensure fresh registration
        node_registry.invalidate_cache()
        
        # Get registry (returns Dict[str, NodeTypeInfo])
        registry = node_registry.get_registry()
        
        print(f"Total nodes in registry: {len(registry)}")
        
        # Check for Qwen4 nodes (iterate over values, not keys)
        qwen4_nodes = [info for info in registry.values() if info.bl_idname.startswith("Qwen4Node")]
        print(f"Qwen4 nodes: {len(qwen4_nodes)}")
        
        if qwen4_nodes:
            print("\nSample Qwen4 nodes:")
            for info in qwen4_nodes[:5]:
                print(f"  - {info.bl_idname}: {info.bl_label} ({info.category})")
                print(f"    Inputs: {[s.name for s in info.inputs]}")
                print(f"    Outputs: {[s.name for s in info.outputs]}")
        
        return len(qwen4_nodes) > 0
    except ImportError as e:
        print(f"✗ Could not import node_registry: {e}")
        return False


def test_search():
    """Test node search functionality."""
    print("\n=== Testing Node Search ===")
    
    try:
        from bl_ext.user_default.qwen4_node_studio.node_graph import node_registry
        
        # Search for "material" nodes
        results = node_registry.search_nodes("material")
        print(f"Search 'material': {len(results)} results")
        
        if results:
            print("Top results:")
            for info in results[:3]:
                print(f"  - {info.bl_idname}: {info.bl_label}")
        
        # Search with socket type filter
        results_filtered = node_registry.search_nodes("", filter_socket_type="NodeSocketShader")
        print(f"\nSearch with shader filter: {len(results_filtered)} results")
        
        return True
    except ImportError as e:
        print(f"✗ Could not import node_registry: {e}")
        return False


def test_state():
    """Test palette state management."""
    print("\n=== Testing Palette State ===")
    
    try:
        from bl_ext.user_default.qwen4_node_studio.ui import node_search_palette
        
        state = node_search_palette.get_palette_state()
        
        # Reset state
        state.reset()
        
        # Set some values
        state.x = 100
        state.y = 200
        state.node_x = 1.5
        state.node_y = -2.3
        state.query = "test"
        state.active = True
        
        print(f"State x: {state.x}")
        print(f"State y: {state.y}")
        print(f"State node_x: {state.node_x}")
        print(f"State node_y: {state.node_y}")
        print(f"State query: {state.query}")
        print(f"State active: {state.active}")
        
        # Reset again
        state.reset()
        print(f"\nAfter reset - active: {state.active}, query: '{state.query}'")
        
        return True
    except ImportError as e:
        print(f"✗ Could not import node_search_palette: {e}")
        return False


def main():
    """Run all tests."""
    print("=" * 60)
    print("Node Search Palette Test Suite")
    print("=" * 60)
    
    # Test 1: Operator registration
    operator_ok = test_operator_registered()
    
    # Test 2: Registry
    registry_ok = test_registry()
    
    # Test 3: Search
    search_ok = test_search()
    
    # Test 4: State
    state_ok = test_state()
    
    # Summary
    print("\n" + "=" * 60)
    print("Test Summary:")
    print(f"  Operator Registration: {'PASS' if operator_ok else 'FAIL'}")
    print(f"  Registry: {'PASS' if registry_ok else 'FAIL'}")
    print(f"  Search: {'PASS' if search_ok else 'FAIL'}")
    print(f"  State: {'PASS' if state_ok else 'FAIL'}")
    print("=" * 60)
    
    if operator_ok and registry_ok and search_ok and state_ok:
        print("\n✓ All tests passed!")
        return 0
    else:
        print("\n✗ Some tests failed!")
        return 1


if __name__ == "__main__":
    sys.exit(main())