# SPDX-License-Identifier: GPL-3.0-or-later
"""UI package — workspace manager and panels.

Exposes register()/unregister() for idempotent class registration.
"""

from ..utils import safe_register_class, safe_unregister_class
from . import workspace_manager, node_search_palette


def register():
    """Register UI classes (idempotent)."""
    for cls in workspace_manager.CLASSES:
        safe_register_class(cls)
    workspace_manager.register_statusbar()
    node_search_palette.register()


def unregister():
    """Unregister UI classes (idempotent)."""
    node_search_palette.unregister()
    workspace_manager.unregister_statusbar()
    for cls in reversed(workspace_manager.CLASSES):
        safe_unregister_class(cls)