# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio - Shared LLM client + code-transfer helpers.

Single source of truth for talking to the local Basalt (OpenAI-compatible)
server and for transferring long Python code between nodes.

Blender's NodeSocketString.default_value truncates at ~1023 chars, so code
is transferred via a Text datablock referenced as ``QWEN4_TEXT:<name>``.
"""

import ast
import json
import threading
import time
import urllib.request

import bpy

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CODE_TEXT_DATABLOCK = "Qwen4 LLM Code Transfer"
CODE_REF_PREFIX = "QWEN4_TEXT:"
ERROR_LOG_DATABLOCK = "Qwen4_Last_Error.log"

DEFAULT_API_URL = "http://127.0.0.1:8080/v1/chat/completions"
DEFAULT_MODEL = "qwen4"
DEFAULT_TIMEOUT = 300


# ---------------------------------------------------------------------------
# Endpoint resolution (single global API address)
# ---------------------------------------------------------------------------

def resolve_llm_endpoint(node=None):
    """Resolve the ``(api_url, model_name)`` pair for *node*.

    Priority (highest first):

    1. **Per-node override** — the node's own ``api_url`` / ``model_name``
       differs from the module default (the user edited it in the node UI).
    2. **Scene settings** — ``bpy.context.scene.qwen4_props.llm_url`` /
       ``llm_model`` (the global Qwen4 panel in the 3D Viewport / N-panel).
    3. **Module defaults** — ``DEFAULT_API_URL`` / ``DEFAULT_MODEL``
       (``http://127.0.0.1:8080/v1/chat/completions`` / ``"qwen4"``).

    Returns a tuple of plain strings. Must be called on the main thread
    (it reads ``bpy`` data); snapshot the result before handing it to an
    :class:`AsyncLLMTask` background callable.
    """
    api_url = DEFAULT_API_URL
    model_name = DEFAULT_MODEL

    scene_url = ""
    scene_model = ""
    try:
        props = bpy.context.scene.qwen4_props
        scene_url = props.llm_url or ""
        scene_model = props.llm_model or ""
    except (AttributeError, TypeError):
        pass

    node_url = getattr(node, "api_url", "") or ""
    node_model = getattr(node, "model_name", "") or ""

    # A node value counts as an explicit override only when it differs from
    # the module default (i.e. the user actually changed it in the UI).
    if node_url and node_url != DEFAULT_API_URL:
        api_url = node_url
    elif scene_url:
        api_url = scene_url

    if node_model and node_model != DEFAULT_MODEL:
        model_name = node_model
    elif scene_model:
        model_name = scene_model

    return api_url, model_name


# ---------------------------------------------------------------------------
# Async LLM task (background-thread wrapper)
# ---------------------------------------------------------------------------

class AsyncLLMTask:
    """A single LLM generation wrapped for background-thread execution.

    The wrapped callable performs pure network I/O (``urllib``) and touches NO
    ``bpy`` data, so it is safe to run off Blender's main thread. Results are
    read back on the main thread after :meth:`start` completes.

    Two execution modes:
      * :meth:`start`    — run in a daemon thread (non-blocking, for the UI).
      * :meth:`run_sync` — run inline (blocking, for background / sync use).

    The generation parameters (model, temperature, prompts, auto-continuation)
    are decided entirely by the caller's ``func``; this class only schedules
    *how* it runs and never alters *what* is sent to the model.
    """

    def __init__(self, func):
        self._func = func
        self._thread = None
        self._code = None
        self._error = None
        self._done = threading.Event()
        self._start_time = time.time()

    def start(self):
        """Launch the generation in a daemon background thread."""
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def run_sync(self):
        """Run the generation synchronously (blocking)."""
        self._worker()

    def _worker(self):
        try:
            self._code = self._func()
        except Exception as exc:  # noqa: BLE001
            self._error = exc
        finally:
            self._done.set()

    @property
    def done(self):
        """True once the generation finished (success or error)."""
        return self._done.is_set()

    @property
    def elapsed(self):
        """Seconds since the task was created."""
        return time.time() - self._start_time

    @property
    def code(self):
        """Generated code (None if the task errored)."""
        return self._code

    @property
    def error(self):
        """Exception raised during generation (None on success)."""
        return self._error


def run_async_generator_sync(gen):
    """Drive a generator that yields :class:`AsyncLLMTask` objects.

    Each yielded task is executed synchronously (blocking) and the completed
    instance is sent back into the generator. Used by ``node.execute()`` so the
    exact same node logic works in synchronous (background / non-UI) contexts.
    """
    completed = None
    started = False
    while True:
        try:
            if started:
                task = gen.send(completed)
            else:
                task = next(gen)
                started = True
        except StopIteration:
            break
        task.run_sync()
        completed = task


# ---------------------------------------------------------------------------
# Code transfer (workaround for the 1023-char socket limit)
# ---------------------------------------------------------------------------

def store_code_for_transfer(code: str) -> str:
    """Store code in the shared Text datablock, return a short reference.

    Overwrites ``Qwen4 LLM Code Transfer`` and returns ``QWEN4_TEXT:<name>``
    so downstream nodes can resolve the full code without socket truncation.
    """
    text_block = bpy.data.texts.get(CODE_TEXT_DATABLOCK)
    if text_block is None:
        text_block = bpy.data.texts.new(CODE_TEXT_DATABLOCK)
    text_block.clear()
    text_block.write(code)
    return f"{CODE_REF_PREFIX}{CODE_TEXT_DATABLOCK}"


def resolve_code_reference(value: str) -> str:
    """If *value* is a ``QWEN4_TEXT:`` reference, return the stored code."""
    if value and value.startswith(CODE_REF_PREFIX):
        text_name = value[len(CODE_REF_PREFIX):]
        text_block = bpy.data.texts.get(text_name)
        if text_block is not None:
            return text_block.as_string()
    return value


def write_error_log(traceback_text: str) -> None:
    """Write a full traceback into the ``Qwen4_Last_Error.log`` datablock."""
    text_block = bpy.data.texts.get(ERROR_LOG_DATABLOCK)
    if text_block is None:
        text_block = bpy.data.texts.new(ERROR_LOG_DATABLOCK)
    text_block.clear()
    text_block.write(traceback_text)


def last_error_line(traceback_text: str) -> str:
    """Return the final (most meaningful) line of a traceback string."""
    if not traceback_text or not traceback_text.strip():
        return "unknown error"
    return traceback_text.strip().splitlines()[-1].strip()


# ---------------------------------------------------------------------------
# Response parsing helpers
# ---------------------------------------------------------------------------

def extract_code_block(code: str) -> str:
    """Extract Python code from an LLM response (handles markdown fences)."""
    lines = code.split('\n')
    block_lines = []
    in_block = False
    found_block = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('```'):
            found_block = True
            in_block = not in_block
            continue
        if in_block:
            block_lines.append(line)
    if found_block and block_lines:
        return '\n'.join(block_lines)
    return code


def is_complete_python(code: str) -> bool:
    """True if the response contains complete, parseable Python code.

    Detects truncated LLM responses via three signals: an unclosed markdown
    fence, an odd number of fence markers, or code that fails ``ast.parse``.
    """
    stripped = code.rstrip()
    if stripped.startswith('```') and not stripped.endswith('```'):
        return False
    fence_count = sum(1 for line in code.split('\n')
                      if line.strip().startswith('```'))
    if fence_count % 2 != 0:
        return False
    extracted = extract_code_block(code)
    if not extracted.strip():
        return False
    try:
        ast.parse(extracted)
    except SyntaxError:
        return False
    return True


# ---------------------------------------------------------------------------
# LLM request
# ---------------------------------------------------------------------------

def request_llm(messages, api_url=DEFAULT_API_URL, model_name=DEFAULT_MODEL,
                temperature=0.0, timeout=DEFAULT_TIMEOUT):
    """Send a chat-completions request. Returns (content, finish_reason)."""
    request_body = {
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
    }
    data = json.dumps(request_body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        api_url,
        data=data,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        result = json.loads(response.read().decode('utf-8'))

    choice = result.get('choices', [{}])[0]
    content = choice.get('message', {}).get('content', '') or ''
    finish_reason = choice.get('finish_reason', '') or ''
    return content, finish_reason


def generate_code(system_prompt, user_content, api_url=DEFAULT_API_URL,
                  model_name=DEFAULT_MODEL, temperature=0.0,
                  max_continuations=3):
    """Call the LLM and return generated code, auto-continuing if truncated.

    *user_content* may be a plain string or a list of content parts (for
    multimodal prompts). Raises ``urllib.error.URLError`` / other exceptions
    on failure so callers can handle connection problems.
    """
    if isinstance(user_content, str):
        user_parts = [{"type": "text", "text": user_content}]
    else:
        user_parts = user_content

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_parts},
    ]

    code, finish_reason = request_llm(
        messages, api_url, model_name, temperature)
    print(f"[Qwen4 LLM] Received response: {len(code)} characters, "
          f"finish_reason={finish_reason}")

    continuations = 0
    while continuations < max_continuations and (
            finish_reason == "length" or not is_complete_python(code)):
        continuations += 1
        print(f"[Qwen4 LLM] Response truncated - auto-continuing "
              f"({continuations}/{max_continuations})...")
        messages.append({"role": "assistant", "content": code})
        messages.append({
            "role": "user",
            "content": [{
                "type": "text",
                "text": "Your previous response was cut off mid-way. "
                        "Continue exactly from where it stopped. "
                        "Output ONLY the remaining code - do not repeat "
                        "what you already wrote.",
            }],
        })
        more_code, finish_reason = request_llm(
            messages, api_url, model_name, temperature)
        code += more_code
        print(f"[Qwen4 LLM] Continuation: +{len(more_code)} characters, "
              f"finish_reason={finish_reason}")

    return code