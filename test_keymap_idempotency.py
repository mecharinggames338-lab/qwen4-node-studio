"""Idempotency test for qwen4_node_studio keymap + history-poll registration.

Verifies the two defects fixed in ui/workspace_manager.py:
  1. register_keymap() called twice must NOT duplicate keymap items.
  2. unregister_keymap() must remove the keymap object itself (no orphan in
     keyconfigs.addon.keymaps), so re-enabling never leaves a stale keymap.
Also sanity-checks history start_polling()/stop_polling() idempotency.

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python test_keymap_idempotency.py
"""
import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"


def _import_wm():
    """Import ui.workspace_manager, enabling the addon first if needed."""
    try:
        from bl_ext.user_default.qwen4_node_studio.ui import workspace_manager
        return workspace_manager
    except ImportError:
        try:
            bpy.ops.preferences.addon_enable(module=MOD)
        except Exception:  # noqa: BLE001, S110
            pass
        from bl_ext.user_default.qwen4_node_studio.ui import workspace_manager
        return workspace_manager


def cached_keymap():
    return bpy.app.driver_namespace.get("_qwen4_node_editor_keymap")


def qwen4_item_count(km):
    if km is None:
        return 0
    return sum(1 for it in km.keymap_items if it.idname.startswith("qwen4."))


def node_editor_keymap_count():
    try:
        kms = bpy.context.window_manager.keyconfigs.addon.keymaps
    except Exception:  # noqa: BLE001
        return 0
    return sum(1 for km in kms
               if km.name == "Node Editor" and km.space_type == "NODE_EDITOR")


def main():
    wm = _import_wm()

    # Clean slate: drop any qwen4 keymap left by a prior register().
    wm.unregister_keymap()
    baseline = node_editor_keymap_count()
    print(f"[setup] baseline 'Node Editor' keymaps = {baseline}")

    # --- Test 1: double register must NOT duplicate items ---
    km = wm.register_keymap()
    assert qwen4_item_count(km) == 4, f"first register: {qwen4_item_count(km)} items"
    km2 = wm.register_keymap()
    assert km2 is km, "keymap object must be reused on second register"
    assert qwen4_item_count(km2) == 4, \
        f"double register duplicated items: {qwen4_item_count(km2)}"
    print("[test1] PASS double register keeps exactly 4 items")

    # --- Test 2: unregister must remove the keymap object (no orphan) ---
    wm.unregister_keymap()
    assert cached_keymap() is None, "driver_namespace cache not cleared"
    assert node_editor_keymap_count() == baseline, \
        f"orphan keymap left: {node_editor_keymap_count()} != {baseline}"
    print("[test2] PASS unregister removes keymap object")

    # --- Test 3: repeated register/unregister cycles stay clean ---
    for _ in range(3):
        wm.register_keymap()
        assert qwen4_item_count(cached_keymap()) == 4
        wm.unregister_keymap()
        assert node_editor_keymap_count() == baseline
    print("[test3] PASS 3 register/unregister cycles stay clean")

    # --- Test 4: history poll start/stop idempotent ---
    from bl_ext.user_default.qwen4_node_studio.node_graph import history
    history.stop_polling()  # ensure known state
    assert history._timer_registered is False
    history.start_polling()
    first_flag = history._timer_registered
    history.start_polling()  # second call must be a no-op
    assert history._timer_registered == first_flag
    history.stop_polling()
    assert history._timer_registered is False
    history.stop_polling()  # second call must be a no-op
    assert history._timer_registered is False
    print("[test4] PASS history poll start/stop idempotent")

    print("IDEMPOTENCY_TEST_OK")


main()