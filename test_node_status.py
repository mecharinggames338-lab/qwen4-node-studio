"""Regression test for per-node status + live in-node previews.

Verifies the wiring added across ``node_graph/``:

  1. ``Qwen4Node.draws_own_image_preview`` defaults to ``False`` and
     ``Qwen4NodeImagePreview`` opts in (``True``), so the generic
     ``node_status`` thumbnail and the node's own inline image never stack.
  2. Every ``_set_output`` helper (``nodes_ai`` / ``nodes_builders`` /
     ``nodes_extended``) mirrors its value into the node's live preview via
     ``node_status.capture_output``. ``nodes_v3`` / ``nodes_v4`` / ``nodes_v6``
     re-export the patched helper, so all ~81 call sites are covered.
  3. ``capture_output`` ignores non-string / empty values instead of
     clobbering an already-stored preview.
  4. ``Qwen4NodeImagePreview._ensure_preview`` delegates to
     ``node_status.decode_image_to_icon``, so it gets its own
     ``Qwen4_Preview_<node>`` datablock instead of the old shared one.
  5. ``node_status.decode_image_to_icon`` is *per-node*: two nodes drawn in
     the same frame get distinct ``Qwen4_Preview_<node>`` datablocks, so the
     second node's ``reload()`` cannot invalidate the first one's icon.
  6. ``node_status.clear_node_state`` resets both text and image previews.
  7. ``node_status._decode_b64`` / ``_looks_like_image`` sniff Base64 payloads
     (data-URI prefix, embedded whitespace, magic bytes) correctly.

NOTE: ``ImagePreview.icon_id`` is always ``0`` under ``--background`` because
there is no UI icon system to allocate a slot (confirmed with an independent
pure-bpy probe: the image still loads at its real size). The image checks
below therefore assert on the decoded datablock rather than the icon id.

Run:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" \
      --background --python test_node_status.py
"""
import base64
import glob
import os
import tempfile

import bpy

MOD = "bl_ext.user_default.qwen4_node_studio"

FAILS = []


def _import_ng():
    """Import node_graph, enabling the addon first if needed."""
    try:
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph
    except ImportError:
        try:
            bpy.ops.preferences.addon_enable(module=MOD)
        except Exception:  # noqa: BLE001, S110
            pass
        from bl_ext.user_default.qwen4_node_studio import node_graph
        return node_graph


def check(label, cond):
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        FAILS.append(label)


def _safe_name(name):
    """Mirror node_status.decode_image_to_icon's datablock-name sanitising."""
    return "".join(c if c.isalnum() else "_" for c in name)[:48]


def _make_png_b64():
    """Write a tiny 64x64 PNG to temp and return its base64 payload."""
    path = os.path.join(tempfile.gettempdir(), "qwen4_test_src.png")
    gen = bpy.data.images.new("Qwen4TestGen", 64, 64, alpha=True)
    gen.filepath_raw = path
    gen.file_format = 'PNG'
    gen.save()
    bpy.data.images.remove(gen)
    with open(path, "rb") as fh:
        payload = base64.b64encode(fh.read()).decode("ascii")
    os.remove(path)
    return payload


def main():
    ng = _import_ng()
    nodes_ai = ng.nodes_ai
    nodes_builders = ng.nodes_builders
    nodes_extended = ng.nodes_extended
    nodes_v3 = ng.nodes_v3
    nodes_v4 = ng.nodes_v4
    nodes_v6 = ng.nodes_v6
    node_status = ng.node_status
    Qwen4Node = ng.node_base.Qwen4Node

    # --- 1. draws_own_image_preview flag ---------------------------------
    check("Qwen4Node.draws_own_image_preview is False",
          Qwen4Node.draws_own_image_preview is False)
    check("Qwen4NodeImagePreview.draws_own_image_preview is True",
          nodes_ai.Qwen4NodeImagePreview.draws_own_image_preview is True)

    # --- 2. capture_output wired into all three _set_output helpers ------
    for mod_name, mod in (("nodes_ai", nodes_ai),
                          ("nodes_builders", nodes_builders),
                          ("nodes_extended", nodes_extended)):
        with open(mod.__file__, encoding="utf-8") as fh:
            src = fh.read()
        check(f"{mod_name}._set_output calls capture_output",
              "capture_output(node, name, value)" in src)

    # --- 3. v3/v4/v6 re-export the patched helper ------------------------
    for mod_name, mod in (("nodes_v3", nodes_v3),
                          ("nodes_v4", nodes_v4),
                          ("nodes_v6", nodes_v6)):
        check(f"{mod_name}._set_output is nodes_extended._set_output",
              mod._set_output is nodes_extended._set_output)

    # --- 4. functional: text preview -------------------------------------
    tree = bpy.data.node_groups.new("Qwen4StatusTest", "Qwen4NodeTree")
    try:
        prompt = tree.nodes.new("Qwen4NodePrompt")

        nodes_ai._set_output(prompt, "Prompt", "hello world")
        check("text preview stored via nodes_ai._set_output",
              node_status.get_preview_text(prompt) == "hello world")

        nodes_extended._set_output(prompt, "Prompt", "extended value")
        check("text preview stored via nodes_extended._set_output",
              node_status.get_preview_text(prompt) == "extended value")

        nodes_builders._set_output(prompt, "Prompt", "builder value")
        check("text preview stored via nodes_builders._set_output",
              node_status.get_preview_text(prompt) == "builder value")

        # non-string / empty values must NOT clobber an existing preview
        nodes_extended._set_output(prompt, "Target", None)
        check("None value leaves preview intact",
              node_status.get_preview_text(prompt) == "builder value")
        nodes_extended._set_output(prompt, "Prompt", "")
        check("empty value leaves preview intact",
              node_status.get_preview_text(prompt) == "builder value")

        # --- 5. functional: image preview -------------------------------
        png_b64 = _make_png_b64()
        nodes_extended._set_output(prompt, "Image", png_b64)
        check("image preview stored + downscaled",
              bool(node_status.get_preview_image(prompt)))

        # --- 6. Qwen4NodeImagePreview delegates to decode_image_to_icon --
        prev = tree.nodes.new("Qwen4NodeImagePreview")
        prev.inputs["Image"].default_value = png_b64
        prev._ensure_preview()
        safe = _safe_name(prev.name)
        preview_img = bpy.data.images.get(f"Qwen4_Preview_{safe}")
        check("ImagePreview builds a per-node datablock",
              preview_img is not None and tuple(preview_img.size) == (64, 64))
        check("ImagePreview temp PNG is kept on disk",
              os.path.exists(os.path.join(tempfile.gettempdir(),
                                          f"qwen4_node_preview_{safe}.png")))
        check("legacy shared Qwen4_Preview datablock is no longer created",
              bpy.data.images.get("Qwen4_Preview") is None)
        ptr_prev = preview_img.as_pointer() if preview_img is not None else 0
        prev._ensure_preview()
        preview_img = bpy.data.images.get(f"Qwen4_Preview_{safe}")
        check("_ensure_preview is repeatable (datablock reused)",
              preview_img is not None
              and preview_img.as_pointer() == ptr_prev
              and tuple(preview_img.size) == (64, 64))

        # --- 7. decode_image_to_icon is per-node ------------------------
        # Two nodes drawn in the same frame must not clobber each other:
        # each gets its own datablock + temp file, so the second node's
        # reload() cannot invalidate the first one's icon_id.
        # Purge leftovers from earlier runs so the on-disk assertion below
        # cannot pass vacuously.
        tmp = tempfile.gettempdir()
        for stale in glob.glob(os.path.join(tmp, "qwen4_node_preview_*.png")):
            os.remove(stale)
        node_status.decode_image_to_icon(png_b64, node_name="NodeA")
        node_status.decode_image_to_icon(png_b64, node_name="NodeB")
        img_a = bpy.data.images.get("Qwen4_Preview_NodeA")
        img_b = bpy.data.images.get("Qwen4_Preview_NodeB")
        check("decode_image_to_icon creates per-node datablocks",
              img_a is not None and img_b is not None
              and img_a.as_pointer() != img_b.as_pointer())
        check("both per-node datablocks decode to 64x64",
              img_a is not None and img_b is not None
              and tuple(img_a.size) == (64, 64)
              and tuple(img_b.size) == (64, 64))
        check("per-node temp PNGs are kept on disk",
              os.path.exists(os.path.join(tmp, "qwen4_node_preview_NodeA.png"))
              and os.path.exists(os.path.join(tmp,
                                              "qwen4_node_preview_NodeB.png")))
        check("decode_image_to_icon returns an int icon id",
              isinstance(node_status.decode_image_to_icon(png_b64,
                                                          node_name="NodeA"),
                         int))
        check("decode_image_to_icon rejects empty payload",
              node_status.decode_image_to_icon("", node_name="NodeA") == 0)
        check("decode_image_to_icon rejects malformed payload",
              node_status.decode_image_to_icon("not-base64!!",
                                               node_name="NodeBad") == 0)
        ptr_a = img_a.as_pointer() if img_a is not None else 0
        node_status.decode_image_to_icon(png_b64, node_name="NodeA")
        img_a2 = bpy.data.images.get("Qwen4_Preview_NodeA")
        check("decode_image_to_icon is repeatable (datablock reused)",
              img_a2 is not None and img_a2.as_pointer() == ptr_a)

        # --- 8. clear_node_state resets everything ----------------------
        node_status.clear_node_state(prompt)
        check("clear_node_state wipes text preview",
              node_status.get_preview_text(prompt) == "")
        check("clear_node_state wipes image preview",
              node_status.get_preview_image(prompt) == "")

        # --- 9. Base64 sniffing helpers ---------------------------------
        expected_raw = base64.b64decode(png_b64)
        check("_decode_b64 handles a data-URI payload",
              node_status._decode_b64(f"data:image/png;base64,{png_b64}")
              == expected_raw)
        check("_decode_b64 strips embedded whitespace",
              node_status._decode_b64(png_b64[:20] + "\n  " + png_b64[20:])
              == expected_raw)
        check("_decode_b64 returns None on a bad payload",
              node_status._decode_b64("!!!not-base64!!!") is None)
        check("_decode_b64 returns None on empty input",
              node_status._decode_b64("") is None)

        check("_looks_like_image accepts a PNG payload",
              node_status._looks_like_image(png_b64))
        check("_looks_like_image accepts a data:image URI",
              node_status._looks_like_image(
                  f"data:image/png;base64,{png_b64}"))
        jpeg_b64 = base64.b64encode(
            b"\xff\xd8\xff\xe0" + b"\x00" * 20).decode("ascii")
        check("_looks_like_image accepts JPEG magic",
              node_status._looks_like_image(jpeg_b64))
        check("_looks_like_image rejects plain text",
              not node_status._looks_like_image("plain text output"))
        check("_looks_like_image rejects non-strings",
              not node_status._looks_like_image(None)
              and not node_status._looks_like_image(123))
    finally:
        bpy.data.node_groups.remove(tree)


if __name__ == "__main__":
    main()
    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILURE(S)")
        for f in FAILS:
            print("  - " + f)
        raise SystemExit(1)
    print("RESULT: ALL CHECKS PASSED")