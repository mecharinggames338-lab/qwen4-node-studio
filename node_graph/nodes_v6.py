# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — v6.0 Audio & Environment Suite nodes.

Nodes:
  Qwen4NodeGlobalHub      — broadcast shared project params (name/dir/seed)
  Qwen4NodeWorldEnv       — physical-sky / dark-studio / cyber-neon world
  Qwen4NodeAudioReactor   — audio-reactive transform animation + sequencer
  Qwen4NodePoseController — armature rest-pose reset / mirror / asset save

Blender 5.1 API notes discovered by probing the live build:
  * ``Action.fcurves`` no longer exists — actions are *slotted/layered*.
    F-Curves live at ``action.layers[i].strips[j].channelbags[k].fcurves``
    and are matched to an object via ``animation_data.action_slot_handle``.
  * The sequencer strip collection is ``scene.sequence_editor.strips``
    (``new_sound``/``new_image``/...), not the old ``.sequences``.
  * ``ShaderNodeTexSky.sky_type`` lost ``NISHITA``; the physical-sky models
    are now ``SINGLE_SCATTERING`` / ``MULTIPLE_SCATTERING``.
  * ``bpy.ops.graph.sound_to_samples`` ("Bakes a sound wave to samples on
    selected channels") requires a Graph-Editor context, so its ``poll()``
    fails when the graph is run from the N-panel / in background. We attempt
    it first and fall back to a manual amplitude bake (real RMS envelope for
    WAV files, synthetic envelope otherwise) so the node always animates.
"""

import array
import math
import os
import wave

import bpy

from .node_base import Qwen4Node
from .nodes_extended import _get_socket_value, _set_output
from .sockets import SOCKET_TYPES

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_object(node, name):
    """Read an object input socket, falling back to the active object.

    Blender allows a string socket to be linked into an object socket, so the
    incoming value is not guaranteed to be an :class:`bpy.types.Object`.
    Validate the type and fall back to ``bpy.context.active_object``.
    """
    value = _get_socket_value(node.inputs.get(name))
    if isinstance(value, bpy.types.Object):
        return value
    return bpy.context.active_object


def _make_active(obj):
    """Make *obj* the view-layer active object (needed for mode switches)."""
    bpy.context.view_layer.objects.active = obj


def _override_context(obj):
    """Return a temp_override context dict targeting *obj*."""
    return bpy.context.temp_override(
        object=obj, active_object=obj,
        selected_objects=[obj], selected_editable_objects=[obj],
    )


def _ensure_action(obj):
    """Ensure *obj* has animation data and an action; return the action."""
    if obj.animation_data is None:
        obj.animation_data_create()
    if obj.animation_data.action is None:
        action = bpy.data.actions.new(name=f"{obj.name}_Qwen4Audio")
        obj.animation_data.action = action
    return obj.animation_data.action


def _get_object_fcurves(obj):
    """Return the F-Curves belonging to *obj*'s action (Blender 5.1 slotted).

    Handles both the layered/slotted action API (``layers -> strips ->
    channelbags -> fcurves``, matched by ``action_slot_handle``) and the
    legacy ``action.fcurves`` collection.
    """
    anim = obj.animation_data
    if anim is None or anim.action is None:
        return []
    action = anim.action
    result = []
    if getattr(action, 'is_action_layered', False):
        for layer in action.layers:
            for strip in layer.strips:
                for channelbag in strip.channelbags:
                    result.extend(channelbag.fcurves)
    elif hasattr(action, 'fcurves'):
        result.extend(action.fcurves)
    return result


def _find_fcurve(obj, data_path, array_index):
    """Return the F-Curve for *data_path*/*array_index*, or None."""
    for fc in _get_object_fcurves(obj):
        if fc.data_path == data_path and fc.array_index == array_index:
            return fc
    return None


def _channel_targets(drive_channel):
    """Map a drive_channel enum value to (data_path, array_index) pairs."""
    if drive_channel == 'SCALE':
        return [("scale", 0), ("scale", 1), ("scale", 2)]
    if drive_channel == 'LOC_Z':
        return [("location", 2)]
    if drive_channel == 'ROT_Z':
        return [("rotation_euler", 2)]
    return [("location", 2)]


def _get_channel(obj, data_path, array_index):
    """Read the current scalar value of a transform channel component."""
    if data_path == "location":
        return obj.location[array_index]
    if data_path == "rotation_euler":
        return obj.rotation_euler[array_index]
    if data_path == "scale":
        return obj.scale[array_index]
    return 0.0


def _set_channel(obj, data_path, array_index, value):
    """Write a scalar value into a transform channel component."""
    if data_path == "location":
        obj.location[array_index] = value
    elif data_path == "rotation_euler":
        obj.rotation_euler[array_index] = value
    elif data_path == "scale":
        obj.scale[array_index] = value


def _read_wav_envelope(filepath, num_keys):
    """Compute a normalised RMS amplitude envelope from a 16-bit WAV file.

    Returns a list of *num_keys* floats in ``[0, 1]``, or None when the file
    is not a readable 16-bit PCM WAV. Used as the real-amplitude fallback for
    the sound bake when ``graph.sound_to_samples`` is unavailable.
    """
    try:
        with wave.open(filepath, 'r') as wf:
            n_frames = wf.getnframes()
            n_channels = wf.getnchannels()
            samp_width = wf.getsampwidth()
            raw = wf.readframes(n_frames)
    except Exception:  # noqa: BLE001
        return None
    if samp_width != 2 or n_frames == 0 or n_channels < 1:
        return None
    samples = array.array('h')
    try:
        samples.frombytes(raw[:n_frames * n_channels * 2])
    except Exception:  # noqa: BLE001
        return None
    if n_channels > 1:
        mono = []
        for i in range(0, len(samples) - n_channels + 1, n_channels):
            chunk = samples[i:i + n_channels]
            mono.append(sum(chunk) / len(chunk))
        samples = array.array('h', mono)
    if not samples:
        return None
    env = []
    window = max(1, len(samples) // max(1, num_keys))
    for k in range(num_keys):
        start = k * window
        end = min(len(samples), start + window)
        if start >= len(samples):
            env.append(0.0)
            continue
        chunk = samples[start:end]
        rms = math.sqrt(sum(s * s for s in chunk) / len(chunk))
        env.append(min(1.0, rms / 32768.0))
    return env


def _synthetic_envelope(num_keys):
    """Generate a synthetic audio-like envelope (layered sines) in [0, 1]."""
    env = []
    for i in range(num_keys):
        t = i / max(1, num_keys - 1)
        value = (
            0.5 * math.sin(2.0 * math.pi * 2.0 * t)
            + 0.3 * math.sin(2.0 * math.pi * 5.0 * t + 1.3)
            + 0.2 * math.sin(2.0 * math.pi * 11.0 * t + 2.1)
        )
        env.append(min(1.0, max(0.0, 0.5 + 0.5 * value)))
    return env


# ---------------------------------------------------------------------------
# Qwen4NodeGlobalHub — Input & Context
# ---------------------------------------------------------------------------


class Qwen4NodeGlobalHub(Qwen4Node):
    """Broadcast shared project parameters (name / export dir / seed)."""

    bl_idname = "Qwen4NodeGlobalHub"
    bl_label = "Global Parameter Hub"
    bl_icon = 'SETTINGS'
    bl_width_default = 300

    project_name: bpy.props.StringProperty(
        name="Project Name",
        description="Shared project name broadcast to downstream nodes",
        default="Qwen4_Asset",
        subtype='NONE',
    )
    export_dir: bpy.props.StringProperty(
        name="Export Directory",
        description="Shared export directory broadcast to downstream nodes",
        default="//exports",
        subtype='DIR_PATH',
    )
    global_seed: bpy.props.IntProperty(
        name="Global Seed",
        description="Shared random seed broadcast to downstream nodes",
        default=42,
        min=0,
        soft_min=0,
    )

    def init(self, context):
        self.inputs.new("NodeSocketVirtual", "Trigger")
        self.outputs.new(SOCKET_TYPES["string"], "ProjectName")
        self.outputs.new(SOCKET_TYPES["string"], "ExportDir")
        self.outputs.new(SOCKET_TYPES["string"], "Seed")

    def draw_node_body(self, context, layout):
        layout.prop(self, "project_name")
        layout.prop(self, "export_dir")
        layout.prop(self, "global_seed")

    def execute(self):
        # Auto-create the export directory so the DIR_PATH field stays valid.
        # Non-fatal: an unwritable / invalid path must not break the broadcast.
        try:
            os.makedirs(bpy.path.abspath(self.export_dir), exist_ok=True)
        except OSError:
            pass
        _set_output(self, "ProjectName", self.project_name)
        _set_output(self, "ExportDir", self.export_dir)
        _set_output(self, "Seed", str(self.global_seed))


# ---------------------------------------------------------------------------
# Qwen4NodeWorldEnv — AI Generators
# ---------------------------------------------------------------------------


def _ensure_world(scene):
    """Return the scene world, creating it if absent."""
    if scene.world is None:
        scene.world = bpy.data.worlds.new("Qwen4World")
    return scene.world


def _ensure_world_nodes(world):
    """Return the world node tree.

    Blender 5.1 worlds always expose a node tree by default, so the legacy
    ``world.use_nodes`` toggle (deprecated, removed in 6.0) is no longer set.
    """
    return world.node_tree


def _clear_world_nodes(nt):
    """Remove every node from a world node tree."""
    for node in list(nt.nodes):
        nt.nodes.remove(node)


def _add_background(nt, color, strength):
    """Add a Background shader linked to the world output; return it."""
    bg = nt.nodes.new('ShaderNodeBackground')
    bg.inputs['Color'].default_value = color
    bg.inputs['Strength'].default_value = strength
    out = nt.nodes.get('World Output')
    if out is None:
        out = nt.nodes.new('ShaderNodeOutputWorld')
    nt.links.new(bg.outputs['Background'], out.inputs['Surface'])
    return bg


def _build_physical_sky(nt, sun_elevation, strength):
    """Build a physical-sky world (Nishita / single-scattering)."""
    sky = nt.nodes.new('ShaderNodeTexSky')
    # Blender 5.1 removed the NISHITA model; fall back gracefully.
    sky_enum = sky.bl_rna.properties['sky_type']
    sky_type = 'NISHITA' if 'NISHITA' in sky_enum.enum_items \
        else 'SINGLE_SCATTERING'
    try:
        sky.sky_type = sky_type
    except (TypeError, ValueError):
        sky.sky_type = 'SINGLE_SCATTERING'
    # Sun elevation in degrees -> radians (Blender expects radians).
    sky.sun_elevation = math.radians(sun_elevation)
    sky.sun_rotation = math.radians(180.0)
    _add_background(nt, (0.05, 0.08, 0.15, 1.0), strength)


def _build_gradient_world(nt, top_color, bottom_color, strength):
    """Build a vertical gradient world (dark studio / cyber neon)."""
    coord = nt.nodes.new('ShaderNodeTexCoord')
    ramp = nt.nodes.new('ShaderNodeValToRGB')
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = bottom_color
    ramp.color_ramp.elements[1].position = 1.0
    ramp.color_ramp.elements[1].color = top_color
    nt.links.new(coord.outputs['Generated'], ramp.inputs['Fac'])
    bg = _add_background(nt, (0.0, 0.0, 0.0, 1.0), strength)
    nt.links.new(ramp.outputs['Color'], bg.inputs['Color'])


class Qwen4NodeWorldEnv(Qwen4Node):
    """Configure the scene world: physical sky, dark studio or cyber neon."""

    bl_idname = "Qwen4NodeWorldEnv"
    bl_label = "Studio & Sky Environment"
    bl_icon = 'WORLD'
    bl_width_default = 320

    env_mode: bpy.props.EnumProperty(
        name="Environment Mode",
        description="World lighting style to build",
        items=[
            ('PHYSICAL_SKY', "Physical Sky (Sun)",
             "Nishita / single-scattering physical sky with a sun", "", 0),
            ('STUDIO_DARK', "Dark Studio + Rim Glow",
             "Dark vertical gradient with a subtle rim glow", "", 1),
            ('CYBER_NEON', "Cyber Neon Gradient",
             "Vivid cyberpunk neon gradient", "", 2),
        ],
        default='PHYSICAL_SKY',
    )
    sun_elevation: bpy.props.FloatProperty(
        name="Sun Elevation",
        description="Sun elevation angle in degrees (physical sky only)",
        default=25.0,
        min=-10.0,
        max=90.0,
        subtype='ANGLE',
    )
    strength: bpy.props.FloatProperty(
        name="Strength",
        description="Background / sky strength multiplier",
        default=1.0,
        min=0.1,
        soft_min=0.1,
    )

    def init(self, context):
        self.inputs.new("NodeSocketVirtual", "Trigger")
        self.outputs.new(SOCKET_TYPES["code"], "Code")

    def draw_node_body(self, context, layout):
        layout.prop(self, "env_mode")
        if self.env_mode == 'PHYSICAL_SKY':
            layout.prop(self, "sun_elevation")
        layout.prop(self, "strength")

    def execute(self):
        scene = bpy.context.scene
        world = _ensure_world(scene)
        nt = _ensure_world_nodes(world)
        _clear_world_nodes(nt)

        if self.env_mode == 'PHYSICAL_SKY':
            _build_physical_sky(nt, self.sun_elevation, self.strength)
        elif self.env_mode == 'STUDIO_DARK':
            _build_gradient_world(
                nt,
                top_color=(0.02, 0.02, 0.03, 1.0),
                bottom_color=(0.08, 0.08, 0.12, 1.0),
                strength=self.strength,
            )
        else:  # CYBER_NEON
            _build_gradient_world(
                nt,
                top_color=(0.9, 0.1, 0.6, 1.0),
                bottom_color=(0.05, 0.6, 0.9, 1.0),
                strength=self.strength,
            )

        _set_output(self, "Code", f"# World env: {self.env_mode}")


# ---------------------------------------------------------------------------
# Qwen4NodeAudioReactor — Mesh & Pipeline
# ---------------------------------------------------------------------------


def _try_sound_to_samples(obj, filepath, low, high):
    """Attempt Blender's native sound bake; return True on success.

    ``bpy.ops.graph.sound_to_samples`` bakes a sound wave to samples on the
    selected channels. Its poll() can pass even outside the Graph Editor, but
    the bake is not guaranteed to produce F-Curves there, so this is
    best-effort and the manual amplitude bake below is always applied.
    """
    try:
        with _override_context(obj):
            result = bpy.ops.graph.sound_to_samples(
                filepath=filepath, low=low, high=high)
        return result == {'FINISHED'}
    except Exception:  # noqa: BLE001
        return False


def _add_sequencer_sound(scene, filepath, name):
    """Add a sound strip to the sequencer for audio preview (best-effort)."""
    try:
        se = scene.sequence_editor
        if se is None:
            return False
        se.strips.new_sound(
            name=name, filepath=filepath, channel=1, frame_start=1)
        return True
    except Exception:  # noqa: BLE001
        return False


class Qwen4NodeAudioReactor(Qwen4Node):
    """Animate a target's transform from an audio file's amplitude envelope."""

    bl_idname = "Qwen4NodeAudioReactor"
    bl_label = "Audio-Reactive Animator"
    bl_icon = 'SOUND'
    bl_width_default = 300

    audio_path: bpy.props.StringProperty(
        name="Audio File",
        description="Path to the audio file (WAV) to react to",
        default="",
        subtype='FILE_PATH',
    )
    drive_channel: bpy.props.EnumProperty(
        name="Drive Channel",
        description="Transform channel driven by the audio amplitude",
        items=[
            ('SCALE', "Scale Pulse", "Pulse the object scale", "", 0),
            ('LOC_Z', "Bounce Z", "Bounce the object along Z", "", 1),
            ('ROT_Z', "Spin Z", "Spin the object around Z", "", 2),
        ],
        default='SCALE',
    )
    low_freq: bpy.props.FloatProperty(
        name="Low Frequency",
        description="Low frequency band for the sound bake",
        default=20.0,
        min=0.0,
    )
    high_freq: bpy.props.FloatProperty(
        name="High Frequency",
        description="High frequency band for the sound bake",
        default=160.0,
        min=0.0,
    )
    amplitude: bpy.props.FloatProperty(
        name="Amplitude",
        description="Animation amplitude multiplier",
        default=0.5,
        min=0.0,
    )

    def init(self, context):
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "audio_path")
        layout.prop(self, "drive_channel")
        layout.prop(self, "low_freq")
        layout.prop(self, "high_freq")
        layout.prop(self, "amplitude")

    def execute(self):
        obj = _resolve_object(self, "Target")
        if obj is None:
            _set_output(self, "Target", None)
            return

        _ensure_action(obj)
        _make_active(obj)

        filepath = self.audio_path
        scene = bpy.context.scene
        frame_start = scene.frame_start
        frame_end = scene.frame_end
        num_keys = max(2, frame_end - frame_start + 1)

        # 1) Best-effort native sound bake (needs Graph-Editor context).
        if filepath and os.path.isfile(filepath):
            _try_sound_to_samples(
                obj, filepath, self.low_freq, self.high_freq)

        # 2) Manual amplitude bake (real WAV RMS or synthetic) — always run
        #    so the target animates reliably even when the native bake is a
        #    no-op (e.g. background / N-panel runs).
        env = None
        if filepath and os.path.isfile(filepath):
            env = _read_wav_envelope(filepath, num_keys)
        if env is None:
            env = _synthetic_envelope(num_keys)
        self._bake_envelope(obj, env, frame_start, num_keys)

        # 3) Add the audio strip to the sequencer for preview with sound.
        if filepath and os.path.isfile(filepath):
            _add_sequencer_sound(
                scene, filepath, f"{obj.name}_Qwen4Audio")

        _set_output(self, "Target", obj)


    def _bake_envelope(self, obj, env, frame_start, num_keys):
        """Bake a normalised amplitude envelope into the target's F-Curves."""
        targets = _channel_targets(self.drive_channel)
        base = {t: _get_channel(obj, t[0], t[1]) for t in targets}
        for i in range(num_keys):
            frame = frame_start + i
            amp = env[i] * self.amplitude
            for (data_path, array_index) in targets:
                _set_channel(
                    obj, data_path, array_index, base[(data_path, array_index)] + amp)
                obj.keyframe_insert(
                    data_path=data_path, index=array_index, frame=frame)

# ---------------------------------------------------------------------------
# Qwen4NodePoseController — Mesh & Pipeline
# ---------------------------------------------------------------------------


def _reset_rest_pose(arm_obj):
    """Reset every pose bone to its rest (identity) transform."""
    for pbone in arm_obj.pose.bones:
        pbone.location = (0.0, 0.0, 0.0)
        pbone.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pbone.rotation_euler = (0.0, 0.0, 0.0)
        pbone.scale = (1.0, 1.0, 1.0)


def _mirror_pose_x(arm_obj):
    """Mirror the current pose across the X axis (copy + paste flipped)."""
    _make_active(arm_obj)
    with _override_context(arm_obj):
        bpy.ops.object.mode_set(mode='POSE')
        bpy.ops.pose.select_all(action='SELECT')
        bpy.ops.pose.copy()
        bpy.ops.pose.paste(flipped=True)
        bpy.ops.object.mode_set(mode='OBJECT')


def _save_pose_asset(arm_obj, pose_name):
    """Save the current pose as a Pose Asset on the armature."""
    _make_active(arm_obj)
    with _override_context(arm_obj):
        bpy.ops.object.mode_set(mode='POSE')
        bpy.ops.pose.select_all(action='SELECT')
        bpy.ops.pose.asset_mark()
        if arm_obj.pose.asset_data is not None:
            arm_obj.pose.asset_data.tags.new(pose_name)
        bpy.ops.object.mode_set(mode='OBJECT')


class Qwen4NodePoseController(Qwen4Node):
    """Reset, mirror or asset-save the pose of an armature target."""

    bl_idname = "Qwen4NodePoseController"
    bl_label = "Rig Pose & Mirror Tool"
    bl_icon = 'POSE_HLT'
    bl_width_default = 300

    pose_action: bpy.props.EnumProperty(
        name="Pose Action",
        description="Pose operation to perform on the armature",
        items=[
            ('RESET', "Reset Rest Pose",
             "Reset all pose bones to their rest transform", "", 0),
            ('FLIP_X', "Mirror Pose X",
             "Mirror the current pose across the X axis", "", 1),
            ('SAVE_ASSET', "Save Pose to Asset",
             "Mark the current pose as a reusable Pose Asset", "", 2),
        ],
        default='RESET',
    )
    pose_name: bpy.props.StringProperty(
        name="Pose Name",
        description="Name used when saving the pose as an asset",
        default="Qwen4_Pose",
        subtype='NONE',
    )

    def init(self, context):
        self.inputs.new(SOCKET_TYPES["object"], "Target")
        self.outputs.new(SOCKET_TYPES["object"], "Target")

    def draw_node_body(self, context, layout):
        layout.prop(self, "pose_action")
        if self.pose_action == 'SAVE_ASSET':
            layout.prop(self, "pose_name")

    def execute(self):
        obj = _resolve_object(self, "Target")
        if obj is None or obj.type != 'ARMATURE':
            _set_output(self, "Target", obj)
            return
        if obj.pose is None:
            # A boneless armature has no pose data; nothing to operate on.
            _set_output(self, "Target", obj)
            return

        if self.pose_action == 'RESET':
            _reset_rest_pose(obj)
        elif self.pose_action == 'FLIP_X':
            _mirror_pose_x(obj)
        else:  # SAVE_ASSET
            _save_pose_asset(obj, self.pose_name)

        _set_output(self, "Target", obj)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

CLASSES = (
    Qwen4NodeGlobalHub,
    Qwen4NodeWorldEnv,
    Qwen4NodeAudioReactor,
    Qwen4NodePoseController,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)