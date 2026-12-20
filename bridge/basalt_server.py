# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Basalt local server control.

Manages the local Basalt inference server (``basalt.exe serve``) directly from
Blender:

* :func:`start_server`  — launch ``basalt.exe serve ...`` in a hidden background
  process (``CREATE_NO_WINDOW``) so the console never flashes.
* :func:`stop_server`   — terminate the process gracefully, freeing VRAM for
  downstream tools (e.g. UE5.8).
* :func:`check_server`  — one non-blocking HTTP probe of the ``/v1/models``
  endpoint with a short timeout.
* :func:`poll_server`   — ``bpy.app.timers`` callback that refreshes the online
  status every few seconds and redraws the Qwen4 panel.

The online flag is stored in the module global :data:`_server_online` and read
by the workspace panel.
"""

import os
import subprocess
import urllib.request

import bpy

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASELALT_EXE = r"C:\basalt\bin\basalt.exe"
BASELALT_CONFIG = r"C:\basalt\basalt_config.json"
MODELS_URL = "http://127.0.0.1:8080/v1/models"
CHECK_TIMEOUT = 0.3          # seconds — keep the probe non-blocking
POLL_INTERVAL = 3.0          # seconds between availability checks

# CREATE_NO_WINDOW: suppress the console window on Windows.
_CREATE_NO_WINDOW = 0x08000000

# ---------------------------------------------------------------------------
# Module state
# ---------------------------------------------------------------------------

_server_process = None       # subprocess.Popen | None
_server_online = False       # last known availability of the models endpoint
_timer_registered = False    # guard against duplicate timer registration


def is_online():
    """Return the last known availability of the Basalt server."""
    return _server_online


def is_process_running():
    """True if we launched a Basalt process that is still alive."""
    return _server_process is not None and _server_process.poll() is None


# ---------------------------------------------------------------------------
# Availability probe (runs on the main thread via bpy.app.timers)
# ---------------------------------------------------------------------------

def check_server():
    """Probe the models endpoint. Returns True if the server responds."""
    global _server_online
    try:
        with urllib.request.urlopen(MODELS_URL, timeout=CHECK_TIMEOUT) as resp:
            resp.read()
            _server_online = (resp.status == 200)
    except Exception:  # noqa: BLE001
        # URLError / timeout / connection refused → offline.
        _server_online = False
    return _server_online


def _redraw_panels():
    """Ask every open Qwen4 panel to redraw so the status label updates."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {'VIEW_3D', 'PROPERTIES'}:
                area.tag_redraw()


def _poll_callback():
    """Timer callback: refresh status and reschedule. Never raises."""
    check_server()
    _redraw_panels()
    return POLL_INTERVAL


def start_polling():
    """Start the periodic availability check (idempotent)."""
    global _timer_registered
    if _timer_registered:
        return
    try:
        bpy.app.timers.register(_poll_callback, first_interval=POLL_INTERVAL)
        _timer_registered = True
    except Exception as exc:  # noqa: BLE001
        print(f"[Qwen4 Basalt] Failed to register poll timer: {exc}")


def stop_polling():
    """Stop the periodic availability check (idempotent)."""
    global _timer_registered
    if not _timer_registered:
        return
    try:
        bpy.app.timers.unregister(_poll_callback)
    except Exception:  # noqa: BLE001, S110
        pass
    _timer_registered = False


# ---------------------------------------------------------------------------
# Process control
# ---------------------------------------------------------------------------

def start_server():
    """Launch the Basalt server in a hidden background process.

    Returns ``(True, message)`` on success, ``(False, message)`` otherwise.
    """
    global _server_process

    if is_process_running():
        return True, "Basalt server already running"

    if not os.path.exists(BASELALT_EXE):
        return False, f"Basalt executable not found: {BASELALT_EXE}"

    cmd = [
        BASELALT_EXE, "serve",
        "--config", BASELALT_CONFIG,
        "--vision", "dynamic",
        "--media-cache",
    ]

    kwargs = {'close_fds': True}
    if os.name == 'nt':
        kwargs['creationflags'] = _CREATE_NO_WINDOW

    try:
        _server_process = subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        _server_process = None
        return False, f"Failed to start Basalt: {exc}"

    print(f"[Qwen4 Basalt] Started server (pid {_server_process.pid})")
    # Kick an immediate probe so the panel reflects the new state quickly.
    start_polling()
    return True, "Basalt server starting..."


def stop_server():
    """Terminate the Basalt process gracefully, freeing VRAM.

    Returns ``(True, message)`` if a process was stopped, ``(False, msg)`` if
    nothing was running.
    """
    global _server_process

    if _server_process is None:
        return False, "No Basalt process to stop"

    proc = _server_process
    _server_process = None

    try:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        print("[Qwen4 Basalt] Server stopped (VRAM released)")
        return True, "Basalt server stopped"
    except Exception as exc:  # noqa: BLE001
        print(f"[Qwen4 Basalt] Error stopping server: {exc}")
        return False, f"Error stopping server: {exc}"


def shutdown():
    """Full teardown used on add-on unregister: stop polling + process."""
    stop_polling()
    stop_server()