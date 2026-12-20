# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Safe registration utilities.

Provides idempotent class registration/unregistration to handle cases where
classes are already registered in Blender's RNA system (e.g., after Reload
Scripts or a failed previous registration attempt).
"""

import bpy


def safe_register_class(cls):
    """Register a Blender class idempotently.

    Handles the case where the class is already registered in Blender's
    RNA system (e.g., after a previous registration that wasn't fully
    cleaned up, or after Reload Scripts).

    Strategy:
      1. Try to unregister first (catches exception if not registered).
      2. Register the class.
    """
    # Always try to unregister first — handles already-registered case
    # regardless of whether our tracking flag is in sync.
    try:
        bpy.utils.unregister_class(cls)
    except Exception:  # noqa: BLE001, S110
        pass  # Not registered — safe to ignore

    # Now register
    bpy.utils.register_class(cls)


def safe_unregister_class(cls):
    """Unregister a Blender class idempotently.

    Handles the case where the class is not registered (e.g., after a
    failed registration or double-unregister).
    """
    try:
        bpy.utils.unregister_class(cls)
    except Exception:  # noqa: BLE001, S110
        pass  # Not registered — safe to ignore


def safe_set_scene_property(prop_name, prop_type):
    """Set a Scene property idempotently.

    Removes the existing property first if it exists, then sets the new one.
    """
    try:
        delattr(bpy.types.Scene, prop_name)
    except AttributeError:
        pass  # Property doesn't exist — safe to ignore

    setattr(bpy.types.Scene, prop_name, prop_type)


def safe_del_scene_property(prop_name):
    """Delete a Scene property idempotently."""
    try:
        delattr(bpy.types.Scene, prop_name)
    except AttributeError:
        pass  # Property doesn't exist — safe to ignore