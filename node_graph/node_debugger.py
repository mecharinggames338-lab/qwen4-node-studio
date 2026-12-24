# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Graph Test & Auto-Fix debugger node.

Static audit (:mod:`debugger_audit`) finds dangling inputs, broken text
references, socket-type mismatches, empty required fields and last-run errors.
The audit result is sent to Qwen4 as a strict JSON-only prompt
(:mod:`debugger_patcher`); the model's answer is parsed and applied as a
graph patch (update_props / remove_links / add_links / add_nodes / remove_nodes).

Non-blocking: the LLM request runs in a background thread
(:class:`~.llm_client.AsyncLLMTask`) and is polled via ``bpy.app.timers``
so the UI never freezes.
"""

import json
import traceback
import urllib.error
import urllib.request

import bpy

from . import node_status
from .debugger_audit import audit_graph
from .debugger_patcher import apply_graph_patch, build_fix_prompt
from .llm_client import (
    DEFAULT_TIMEOUT,
    AsyncLLMTask,
    resolve_llm_endpoint,
)
from .node_base import Qwen4Node

# Module-level guard: only one debugger runner at a time.
_active_runner = None


# ---------------------------------------------------------------------------
# Pure network I/O (safe inside AsyncLLMTask background thread)
# ---------------------------------------------------------------------------

def _llm_request(messages, api_url, model_name):
    """Send *messages* to the OpenAI-compatible endpoint; return the reply.

    Pure network I/O — touches NO ``bpy`` data, safe inside
    :class:`~.llm_client.AsyncLLMTask`.
    """
    body = json.dumps(
        {
            "model": model_name,
            "messages": messages,
            "temperature": 0.0,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    return (
        result.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "") or ""
    )


# ---------------------------------------------------------------------------
# Timer-driven runner
# ---------------------------------------------------------------------------

class _DebuggerRunner:
    """Non-blocking graph debugger: audit → LLM patch → apply.

    Holds only plain Python locals so the background thread never touches
    ``bpy``.  The timer callback (:meth:`_tick`) runs on the main thread,
    reads the task result, applies the patch and updates the UI.
    """

    def __init__(self, tree, node, scene):
        self.tree = tree
        self.node = node
        self.scene = scene
        self.task = None
        self.messages = []
        self.retry_count = 0
        self.validation_retries = 0
        self.is_running = False
        self.api_url = ""
        self.model_name = ""
        self.max_retries = 2

    # -- public API ---------------------------------------------------------

    def start(self):
        """Run the static audit; if errors are found, launch the LLM fix."""
        errors = audit_graph(self.tree)
        if not errors:
            self._finalize("Debugger: graph OK — no issues found")
            return

        # If auto-fix is disabled, just report the audit errors.
        if self.node is not None and not self.node.auto_fix:
            detail = "\n".join(f"- {e}" for e in errors)
            self._finalize(
                f"Debugger: {len(errors)} errors found:\n{detail}",
                error=True,
            )
            return

        self.api_url, self.model_name = resolve_llm_endpoint(self.node)
        self.max_retries = (
            self.node.max_retries if self.node is not None else 2
        )
        prompt = build_fix_prompt(self.tree, errors)
        self.messages = [
            {
                "role": "system",
                "content": (
                    "You are a graph debugger. Reply with ONLY valid JSON "
                    "— no markdown, no explanations."
                ),
            },
            {"role": "user", "content": prompt},
        ]
        self.is_running = True
        if self.node is not None:
            node_status.set_status(
                self.node, node_status.NodeStatus.RUNNING)
        self._launch_task()
        self._set_status(
            f"Debugger: {len(errors)} errors found, fixing... (0.0с)")
        self._tag_redraw()
        bpy.app.timers.register(self._tick, first_interval=0.1)

    # -- timer loop ---------------------------------------------------------

    def _launch_task(self):
        self.task = AsyncLLMTask(
            lambda: _llm_request(
                self.messages, self.api_url, self.model_name)
        )
        self.task.start()

    def _tick(self):
        """``bpy.app.timers`` callback. Returns the next interval or None."""
        if not self.is_running:
            return None
        try:
            if self.task is None or not self.task.done:
                elapsed = self.task.elapsed if self.task else 0.0
                self._set_status(f"Debugger: fixing... ({elapsed:.1f}с)")
                self._tag_redraw()
                return 0.1
            self._process_result()
        except Exception:  # noqa: BLE001
            print(
                f"[Qwen4 Debugger] Runner error:\n{traceback.format_exc()}")
            self._finalize(
                "Debugger: internal error (see console)", error=True)
            return None
        return 0.1 if self.is_running else None

    def _process_result(self):
        """Parse the LLM reply and apply the graph patch."""
        if self.task.error is not None:
            err = self.task.error
            if isinstance(err, urllib.error.URLError):
                self._finalize(
                    f"Debugger: cannot connect ({err.reason})", error=True)
            else:
                self._finalize(f"Debugger: LLM failed ({err})", error=True)
            return

        raw = self.task.code or ""
        try:
            applied = apply_graph_patch(self.tree, raw)
        except ValueError as e:
            if self.retry_count < self.max_retries:
                self.retry_count += 1
                self.messages.append(
                    {"role": "assistant", "content": raw})
                self.messages.append({
                    "role": "user",
                    "content": (
                        f"Your response was not valid JSON: {e}. "
                        "Fix it and return ONLY valid JSON."
                    ),
                })
                self._set_status("Debugger: invalid JSON, retrying...")
                self._launch_task()
                return
            self._finalize(f"Debugger: invalid JSON ({e})", error=True)
            return

        if applied:
            msg = (
                f"Debugger: applied {len(applied)} fix(es): "
                f"{', '.join(applied)}"
            )
            self._finalize(msg)
            if self.node is not None and self.node.run_after_fix:
                bpy.ops.qwen4.run_graph()
        else:
            self._finalize(
                "Debugger: no fixes applied (model returned empty patch)")

    # -- status / UI helpers -------------------------------------------------

    def _finalize(self, message, error=False):
        global _active_runner
        self.is_running = False
        _active_runner = None
        if self.node is not None:
            if error:
                node_status.set_status(
                    self.node, node_status.NodeStatus.ERROR)
                node_status.set_error(self.node, message)
            else:
                node_status.set_status(
                    self.node, node_status.NodeStatus.DONE)
        self._set_status(message)
        self._tag_redraw()
        print(f"[Qwen4 Debugger] {message}")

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


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------

class Qwen4NodeGraphDebugger(Qwen4Node):
    """Graph Test & Auto-Fix — static audit + LLM JSON-patch of the graph."""

    bl_idname = "Qwen4NodeGraphDebugger"
    bl_label = "Graph Test & Auto-Fix"
    bl_width_default = 300
    bl_icon = 'FILE_REFRESH'

    auto_fix: bpy.props.BoolProperty(name="Авто-фикс", default=True)
    max_retries: bpy.props.IntProperty(
        name="Макс. повторов", default=2, min=0, max=5)
    run_after_fix: bpy.props.BoolProperty(
        name="Запустить после фикса", default=False)

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 300
        self.use_custom_color = True
        self.color = (0.42, 0.20, 0.20)

    def draw_node_body(self, context, layout):
        layout.prop(self, "auto_fix", text="Авто-фикс")
        layout.prop(self, "max_retries", text="Макс. повторов")
        layout.prop(self, "run_after_fix", text="Запустить после фикса")
        layout.separator()
        row = layout.row()
        row.scale_y = 1.4
        row.operator(
            "qwen4.test_and_fix_graph",
            text="Тест и авто-фикс",
            icon='FILE_REFRESH',
        )

    def execute(self):
        pass


# ---------------------------------------------------------------------------
# Operator
# ---------------------------------------------------------------------------

class Qwen4_OT_test_and_fix_graph(bpy.types.Operator):
    """Audit the graph and apply LLM-suggested fixes (non-blocking)."""

    bl_idname = "qwen4.test_and_fix_graph"
    bl_label = "Test and Auto-Fix Graph"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    def execute(self, context):
        global _active_runner

        tree = self._find_tree(context)
        if tree is None:
            self.report({'ERROR'}, "No Qwen4NodeTree found")
            return {'CANCELLED'}

        if _active_runner is not None:
            self.report({'WARNING'}, "Debugger is already running")
            return {'CANCELLED'}

        # Find the debugger node (optional — for status reporting).
        dbg_node = None
        for n in tree.nodes:
            if n.bl_idname == "Qwen4NodeGraphDebugger":
                dbg_node = n
                break

        _active_runner = _DebuggerRunner(tree, dbg_node, context.scene)
        _active_runner.start()

        self.report({'INFO'}, "Debugger started (non-blocking)")
        return {'FINISHED'}

    def _find_tree(self, context):
        scene = context.scene
        if scene and hasattr(scene, 'qwen4_props'):
            t = bpy.data.node_groups.get(scene.qwen4_props.tree_name)
            if t and t.bl_idname == "Qwen4NodeTree":
                return t
        sd = getattr(context, 'space_data', None)
        t = getattr(sd, 'node_tree', None) if sd else None
        if t and t.bl_idname == "Qwen4NodeTree":
            return t
        for t in bpy.data.node_groups:
            if t.bl_idname == "Qwen4NodeTree":
                return t
        return None


CLASSES = (
    Qwen4NodeGraphDebugger,
    Qwen4_OT_test_and_fix_graph,
)