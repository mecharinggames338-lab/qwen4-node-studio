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