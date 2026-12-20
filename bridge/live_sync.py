# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — Live Sync Bridge.

HTTP server on port 8081 (daemon thread) that accepts requests from
external tools (Cline, scripts) and executes them on Blender's main
thread via bpy.app.timers.register().

Endpoints:
  POST /execute   — execute Python code, return result/traceback
  POST /export    — export a node tree to JSON
  GET  /status    — server health check
"""

import json
import queue
import threading
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

import bpy

# ---------------------------------------------------------------------------
# Request queue (thread-safe)
# ---------------------------------------------------------------------------

_request_queue = queue.Queue()
_response_events = {}
_response_data = {}
_lock = threading.Lock()


def _enqueue_request(method, path, body=None):
    """Add a request to the queue and return a request_id."""
    import uuid
    request_id = str(uuid.uuid4())
    event = threading.Event()
    with _lock:
        _response_events[request_id] = event
    _request_queue.put((request_id, method, path, body))
    return request_id


def _wait_for_response(request_id, timeout=30.0):
    """Wait for the main thread to process the request."""
    event = _response_events.get(request_id)
    if event is None:
        return {"error": "Request not found"}
    event.wait(timeout=timeout)
    with _lock:
        data = _response_data.pop(request_id, None)
        _response_events.pop(request_id, None)
    if data is None:
        return {"error": "Timeout waiting for response"}
    return data


def _process_queue():
    """Process all pending requests. Called from the main thread via timer."""
    processed = 0
    while not _request_queue.empty():
        try:
            request_id, method, path, body = _request_queue.get_nowait()
        except queue.Empty:
            break
        response = _handle_request(method, path, body)
        with _lock:
            _response_data[request_id] = response
            event = _response_events.get(request_id)
            if event:
                event.set()
        processed += 1
def _handle_request(method, path, body):
    """Route and handle a single request."""
    parsed = urlparse(path)
    route = parsed.path

    if route == "/status":
        return {"status": "ok", "blender": bpy.app.version_string}
    elif route == "/execute" and method == "POST":
        return _handle_execute(body)
    elif route == "/export" and method == "POST":
        return _handle_export(body)
    else:
        return {"error": f"Unknown route: {route}", "method": method}


def _handle_execute(body):
    """Execute Python code in Blender's main thread."""
    if body is None:
        return {"error": "No body provided"}
    try:
        data = json.loads(body) if isinstance(body, str) else body
    except (json.JSONDecodeError, TypeError):
        return {"error": "Invalid JSON body"}

    code = data.get("code", "")
    if not code:
        return {"error": "No 'code' field in body"}

    namespace = {"bpy": bpy, "__name__": "__qwen4_bridge__"}
    try:
        exec(code, namespace)  # noqa: S102
        result = namespace.get("__result__", None)
        return {"success": True, "result": str(result) if result is not None else "OK"}
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc()
        return {"success": False, "error": str(e), "traceback": tb}


def _handle_export(body):
    """Export a node tree to JSON."""
    if body is None:
        return {"error": "No body provided"}
    try:
        data = json.loads(body) if isinstance(body, str) else body
    except (json.JSONDecodeError, TypeError):
        return {"error": "Invalid JSON body"}

    tree_name = data.get("tree_name", "")
    if not tree_name:
        return {"error": "No 'tree_name' field in body"}

    tree = bpy.data.node_groups.get(tree_name)
    if tree is None:
        return {"error": f"Node tree '{tree_name}' not found"}

    export_data = {
        "name": tree.name,
        "type": tree.bl_idname,
        "nodes": [],
        "links": [],
    }

    for node in tree.nodes:
        if node.bl_idname == "NodeFrame":
            continue  # frames are visual grouping only
        node_info = {
            "name": node.name,
            "type": node.bl_idname,
            "location": list(node.location),
            "inputs": [],
            "outputs": [],
        }
        for inp in node.inputs:
            node_info["inputs"].append({
                "name": inp.name,
                "type": inp.bl_idname,
                "default_value": str(inp.default_value) if hasattr(inp, 'default_value') else None,
            })
        for out in node.outputs:
            node_info["outputs"].append({
                "name": out.name,
                "type": out.bl_idname,
            })
        export_data["nodes"].append(node_info)

    for link in tree.links:
        export_data["links"].append({
            "from_node": link.from_node.name,
            "from_socket": link.from_socket.name,
            "to_node": link.to_node.name,
            "to_socket": link.to_socket.name,
        })

    return {"success": True, "data": export_data}
# ---------------------------------------------------------------------------
# HTTP Handler (runs in daemon thread)
# ---------------------------------------------------------------------------

class _BridgeHandler(BaseHTTPRequestHandler):
    """Minimal HTTP handler that enqueues requests for the main thread."""

    def log_message(self, format, *args):
        pass  # Suppress default logging

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/status":
            response = json.dumps({"status": "ok", "blender": bpy.app.version_string})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response.encode('utf-8'))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else None

        request_id = _enqueue_request("POST", self.path, body)
        response = _wait_for_response(request_id, timeout=60.0)

        response_json = json.dumps(response, ensure_ascii=False, default=str)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(response_json.encode('utf-8'))


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------

_server = None
_server_thread = None
_timer_registered = False


def _timer_callback():
    """Called repeatedly by bpy.app.timers to process the request queue."""
    _process_queue()
    return 0.05  # Return interval in seconds (50ms)


def start_server(port=8081):
    """Start the bridge HTTP server in a daemon thread."""
    global _server, _server_thread, _timer_registered

    if _server is not None:
        print("[Qwen4 Bridge] Server already running")
        return True

    try:
        _server = HTTPServer(("127.0.0.1", port), _BridgeHandler)
        _server_thread = threading.Thread(target=_server.serve_forever, daemon=True)
        _server_thread.start()

        if not _timer_registered:
            bpy.app.timers.register(_timer_callback, first_interval=0.05)
            _timer_registered = True

        print(f"[Qwen4 Bridge] Server started on 127.0.0.1:{port}")
        return True

    except OSError as e:
        print(f"[Qwen4 Bridge] Failed to start server on port {port}: {e}")
        _server = None
        return False


def stop_server():
    """Stop the bridge HTTP server."""
    global _server, _server_thread, _timer_registered

    if _server is not None:
        _server.shutdown()
        _server = None
        _server_thread = None
        print("[Qwen4 Bridge] Server stopped")

    if _timer_registered:
        try:
            bpy.app.timers.unregister(_timer_callback)
        except Exception:  # noqa: BLE001, S110
            pass
        _timer_registered = False