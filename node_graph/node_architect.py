# SPDX-License-Identifier: GPL-3.0-or-later
"""Qwen4 Comfy & Node Studio - AI Graph Architect."""

import json
import re
import urllib.error
import urllib.request

import bpy

_NODE_CATALOGUE = """\
NODE TYPES (40):
1. Qwen4NodePrompt - Out:[0]"Prompt"(str) Props:prompt_text(str)
2. Qwen4NodeSceneContext - Out:[0]"Context"(str) Props:include_selected(bool)
3. Qwen4NodeViewportVision - Out:[0]"Image"(str) Props:resolution_pct(int)
4. Qwen4NodeReferenceImage - Out:[0]"Image"(str) Props:image_path(str, FILE_PATH). Loads a reference image from disk, downscales it to <=1024px and emits a Base64 PNG for the LLM Generator or Geometry Nodes Builder.
5. Qwen4NodeMultiViewVision - In:[0]"Target"(obj) Out:[0]"Image"(str). Captures the target object from 4 angles (Front, Back, Left, Iso 3/4) via OpenGL viewport render, stitches into a 2x2 grid (1024x1024) and emits Base64 PNG. Creates and removes a temporary camera.
6. Qwen4NodeLLM - In:[0]"Prompt",[1]"Context",[2]"Image"(str) Out:[0]"Code"(str) Props:mode(enum),temperature(float),api_url(str),model_name(str)
7. Qwen4NodeExecCode - In:[0]"Code"(str) Out:[0]"Result",[1]"Log"(str) Props:max_retries(int),save_to_text(bool)
8. Qwen4NodeGameDevPrep - In:[0]"Object"(obj) Out:[0]"Result"(str) Props:do_smart_uv,do_normals,do_color_id,do_collision(bool),uv_island_margin(float)
9. Qwen4NodeSelectObject - Out:[0]"Object"(obj) Props:target_object(obj)
10. Qwen4NodePromptCombiner - In:[0]"Main Prompt",[1]"Style / Rules"(str) Out:[0]"Combined"(str)
11. Qwen4NodeGeoNodes - In:[0]"Prompt",[1]"Context"(str),[2]"Target"(obj) Out:[0]"Code"(str)
12. Qwen4NodeShaderPBR - In:[0]"Prompt"(str),[1]"Target"(obj) Out:[0]"Code"(str)
13. Qwen4NodeAutoRig - In:[0]"Prompt"(str),[1]"Target"(obj) Out:[0]"Code"(str)
14. Qwen4NodeVisionCritic - In:[0]"Prompt"(str),[1]"Code"(str),[2]"Image"(str) Out:[0]"Code"(str)
15. Qwen4NodeMeshPolish - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:add_bevel,weighted_normals,pivot_to_bottom(bool)
16. Qwen4NodeBatchExport - In:[0]"Target"(obj) Props:export_dir(str),export_format(enum:FBX,GLB),reset_location(bool)
17. Qwen4NodeAutoLOD - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:quadrangulate(bool),generate_lods(bool),lod1_ratio(float),lod2_ratio(float). Retopo (tris->quads) and creates decimated <Name>_LOD1 / <Name>_LOD2 copies in the same collection.
18. Qwen4NodeTextureBaker - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:bake_dir(str,DIR_PATH),resolution(enum:1024,2048,4096),bake_normal(bool),bake_ao(bool). Bakes Normal/AO maps with Cycles (GPU, 32 samples) into PNG files.
19. Qwen4NodeVariantLoop - In:[0]"Prompt"(str),[1]"Context"(str) Out:[0]"LastObject"(obj) Props:variant_count(int,min=2,max=6,default=3),spacing_x(float,default=2.5). Generates multiple unique object variants in a loop, each offset along X and named _Var01, _Var02, etc.
20. Qwen4NodeAnimator - In:[0]"Prompt"(str),[1]"Target"(obj) Out:[0]"Code"(str) Props:frame_start(int,default=1),frame_end(int,default=120),loop_anim(bool,default=True). Generates keyframe animations via LLM (keyframe_insert, pose.bones for armatures, CYCLES F-Curve modifier for looping).
21. Qwen4NodeImagePreview - In:[0]"Image"(str) Out:[0]"Image"(str). Decodes an incoming Base64 PNG into a Blender image datablock and renders it inline as a thumbnail in the node, so vision captures can be inspected visually.
22. Qwen4NodeIterativeRefiner - In:[0]"Prompt"(str),[1]"Target"(obj) Out:[0]"Target"(obj) Props:iterations(int,min=1,max=4,default=2). Vision-guided 360-degree refiner: captures the target from 4 angles, asks the LLM to critique and emit corrected bpy code, applies it, and repeats until PASS or the iteration budget is spent.
23. Qwen4NodeStudioLightCam - In:[0]"Prompt"(str),[1]"Target"(obj) Out:[0]"Code"(str) Props:api_url(str),model_name(str). Generates a Blender 5.1 bpy script via LLM that builds a 3-point Area-light rig (Key/Fill/Rim with colour temperature and wattage), configures the World background and creates a 'Qwen4_Camera' aimed at the target centre with focal length and Depth of Field.
24. Qwen4NodePhysicsSim - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:sim_type(enum:CLOTH,RIGID_ACTIVE,COLLISION),target_frame(int,min=1,max=250,default=40),apply_to_mesh(bool,default=True). Adds a cloth / rigid-body / collision modifier to the target, scrubs the timeline to target_frame and bakes the deformation into the mesh.
25. Qwen4NodeRenderOutput - In:[0]"Target"(obj) Out:[0]"Image"(str) Props:output_dir(str,DIR_PATH),samples(int,min=8,max=512,default=64),add_bloom(bool,default=True). Renders the frame with Cycles (GPU, OpenImageDenoise), optionally adds a FOG_GLOW Glare node for bloom, saves a PNG and emits it as Base64 for an Image Preview node.
26. Qwen4NodeVFXParticles - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:vfx_type(enum:SPARKS,STEAM,FALLING),particle_count(int,min=10,max=5000,default=200),frame_start(int,default=1),frame_end(int,default=60). Adds a particle system to the target with a smooth icosphere instance, NEWTON physics, per-preset spread speed, gravity (negative for steam) and lifetime.
27. Qwen4NodeSurfaceScatter - In:[0]"Surface"(obj),[1]"Instance"(obj) Out:[0]"Surface"(obj) Props:density(float,min=0.1,max=500,default=15),min_scale(float,default=0.7),max_scale(float,default=1.3),seed(int,default=42). Builds a Geometry Nodes modifier that distributes Poisson points on the surface, instances the object with random scale/Z-rotation and joins it back with the original surface.
28. Qwen4NodeVideoRender - In:[0]"Target"(obj) Out:[0]"PreviewImage"(str) Props:output_dir(str,DIR_PATH),engine(enum:BLENDER_EEVEE,CYCLES),samples(int,min=8,max=256,default=32). Renders the animation to FFMPEG MPEG4/H264 (qwen4_anim.mp4) and emits the current frame as a Base64 PNG preview for an Image Preview node.
29. Qwen4NodePBRFolderLoader - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:tex_dir(str,DIR_PATH),uv_scale(float,min=0.1,max=50,default=1),use_displacement(bool,default=False). Scans a folder for PBR maps (albedo/normal/rough/metal/ao/disp by filename), builds a full Principled BSDF + Texture Coordinate + Mapping + Normal Map tree (Non-Color for all maps except albedo) and assigns the material to the target.
30. Qwen4NodeChatRefiner - In:[0]"Code"(str) Out:[0]"Code"(str) Props:followup_prompt(str). Non-blocking: takes the incoming code (resolving QWEN4_TEXT:), asks the LLM for a surgical point-edit that preserves existing geometry, and stores the updated code. Passes the original through on error.
31. Qwen4NodeTerrainBuilder - In:[0]"Prompt"(str) Out:[0]"Code"(str) Props:api_url(str),model_name(str). Non-blocking: LLM generates a procedural terrain (dense grid / Geometry Nodes noise displacement) plus a height- and slope-based biome shader (grass/dirt/rock/snow via ShaderNodeNewGeometry).
32. Qwen4NodeBooleanKitbash - In:[0]"Base"(obj),[1]"Cutter"(obj) Out:[0]"Base"(obj) Props:operation(enum:DIFFERENCE,UNION,INTERSECT),apply_bool(bool,default=True). Adds a BOOLEAN modifier to Base using Cutter; when apply_bool, bakes the modifier and hides the cutter.
33. Qwen4NodeClonerArray - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:clone_mode(enum:LINEAR,RADIAL),count(int,min=2,max=64,default=6),offset_or_radius(float,default=2). Creates a linear row or radial circle of linked copies of the target.
34. Qwen4NodeCameraSwitcher - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:cam_count(int,min=2,max=4,default=3),switch_interval(int,min=10,max=120,default=30). Creates cam_count cameras around the target (wide/close/low/side) with TRACK_TO and binds them to timeline markers every switch_interval frames for automatic camera cuts on render.
35. Qwen4NodeCurveArchitect - In:[0]"Prompt"(str),[1]"Target"(obj) Out:[0]"Code"(str) Props:api_url(str),model_name(str). Non-blocking: LLM generates curve splines and pipes (bpy.data.curves.new(type='CURVE'), BEZIER splines, bevel_depth/bevel_resolution) routed around the Target object.
36. Qwen4NodeGreebleDetailer - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:subdiv_level(int,min=1,max=3,default=2),extrude_height(float,min=0.005,max=0.5,default=0.03),seed(int,default=7). Builds a Geometry Nodes modifier that subdivides faces, randomly selects polygons (Boolean Random Value) and extrudes them in two levels for layered sci-fi panel/vent greeble.
37. Qwen4NodeSymmetryMirror - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:axis(enum:X,Y,Z,default=X),bisect_cut(bool,default=True),apply_mod(bool,default=True). Adds a MIRROR modifier (use_clip); bisect_cut cuts the geometry on the mirror axis so half-meshes join cleanly; apply_mod bakes the modifier and recalculates normals.
38. Qwen4NodeVoxelRemesh - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:voxel_size(float,min=0.005,max=0.5,default=0.02),smooth_iterations(int,min=0,max=20,default=4). Runs a voxel remesh at the given size, then (when smooth_iterations > 0) applies a SMOOTH modifier and enables smooth shading.
39. Qwen4NodeMultiMatBaker - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:bake_dir(str,DIR_PATH),resolution(enum:1024,2048,4096,default=2048). Creates an AtlasUV layer (smart-projected + island-scaled), bakes the combined DIFFUSE colour map of all materials into one PNG atlas with Cycles (GPU) under bake_dir.
40. Qwen4NodeSceneOrganizer - In:[0]"Target"(obj) Out:[0]"Target"(obj) Props:collection_name(str,default="Qwen4_Asset_Group"),create_parent_empty(bool,default=True). Moves the target and any UCX_<name> collision mesh into a dedicated collection and optionally parents them to an Empty at the asset base so the prefab transforms as one unit.
"""

_SYSTEM_PROMPT = (
    "You are a Blender node-graph architect. "
    "Design a node graph using ONLY the node types listed below. "
    "\n\n" + _NODE_CATALOGUE + "\n\n"
    "Return ONLY valid JSON: {\"nodes\":[{\"id\":0,\"type\":\"...\",\"location\":[x,y],\"props\":{}}],\"links\":[{\"from_node\":0,\"from_socket\":\"...\",\"to_node\":1,\"to_socket\":\"...\"}]}\n"
    "Rules: unique int ids from 0, type=one of 40 bl_idnames, location=[x,y], props optional, links connect socket names by id. "
    "Use Qwen4NodeReferenceImage to feed a reference image into Qwen4NodeLLM or Qwen4NodeGeoNodes; use Qwen4NodeAutoLOD and Qwen4NodeTextureBaker in the mesh pipeline. "
    "Use Qwen4NodeMultiViewVision to capture 4 angles of an object for vision analysis; use Qwen4NodeVariantLoop to generate batch object variants; use Qwen4NodeAnimator for keyframe animation generation. "
    "Use Qwen4NodeImagePreview to visually inspect a Base64 image inside the graph; use Qwen4NodeIterativeRefiner to run a vision-guided 360-degree refine loop on a target object. "
    "Use Qwen4NodeStudioLightCam to set up 3-point lighting and a target camera; use Qwen4NodePhysicsSim to add cloth/rigid-body simulation; use Qwen4NodeRenderOutput to render a Cycles frame with bloom and feed it into Qwen4NodeImagePreview. "
    "Use Qwen4NodeVFXParticles to emit sparks/steam/snow; use Qwen4NodeSurfaceScatter to instance objects over a surface with Geometry Nodes; use Qwen4NodeVideoRender to render an MP4 animation and preview a frame. "
    "Use Qwen4NodePBRFolderLoader to auto-build a PBR material from a texture folder; use Qwen4NodeChatRefiner for surgical point-edits of existing code; use Qwen4NodeTerrainBuilder for procedural terrain + biome shaders. "
    "Use Qwen4NodeBooleanKitbash to cut/union/intersect objects; use Qwen4NodeClonerArray for linear/radial object arrays; use Qwen4NodeCameraSwitcher to set up multi-camera timeline cuts. "
    "Use Qwen4NodeCurveArchitect for LLM-generated curve splines and pipes; use Qwen4NodeGreebleDetailer for Geometry Nodes sci-fi panel greeble; use Qwen4NodeSymmetryMirror for mirror/bisect welding; use Qwen4NodeVoxelRemesh for voxel remesh + smoothing; use Qwen4NodeMultiMatBaker to bake all materials into one atlas; use Qwen4NodeSceneOrganizer to group a prefab into a collection. "
    "No Qwen4NodeGraphGenerator. No markdown. ONLY JSON.\n"
)


def _extract_json(text):
    m = re.search(r'```(?:json)?\s*\n(.*?)```', text, re.DOTALL)
    if m:
        return m.group(1).strip()
    s = text.find('{')
    if s == -1:
        return text
    d = 0
    for i in range(s, len(text)):
        if text[i] == '{': d += 1
        elif text[i] == '}':
            d -= 1
            if d == 0: return text[s:i+1]
    return text


def _build_graph(tree, gd, gen):
    nl = gd.get("nodes", [])
    ll = gd.get("links", [])
    if not nl: return 0, 0
    c = {}
    for nd in nl:
        nid, nt = nd.get("id"), nd.get("type", "")
        loc = nd.get("location", [0, 0])
        if not nt: continue
        try: node = tree.nodes.new(type=nt)
        except TypeError: continue
        node.location = (loc[0], loc[1]) if len(loc) >= 2 else (0, 0)
        for pn, pv in nd.get("props", {}).items():
            if hasattr(node, pn):
                try: setattr(node, pn, pv)
                except (TypeError, ValueError): pass
        c[nid] = node
    lc = 0
    for ld in ll:
        fn, fs = ld.get("from_node"), ld.get("from_socket", "")
        tn, ts = ld.get("to_node"), ld.get("to_socket", "")
        f, t = c.get(fn), c.get(tn)
        if f is None or t is None: continue
        o, i_ = f.outputs.get(fs), t.inputs.get(ts)
        if o is None or i_ is None: continue
        try: tree.links.new(o, i_); lc += 1
        except Exception as e: print(f"[Qwen4] Link error: {e}")  # noqa: BLE001
    return len(c), lc
class Qwen4NodeGraphGenerator(bpy.types.Node):
    """AI Architect - builds a node graph from text."""
    bl_idname = "Qwen4NodeGraphGenerator"
    bl_label = "Graph Generator (AI Architect)"
    bl_width_default = 340
    bl_icon = 'URL'

    graph_prompt: bpy.props.StringProperty(name="РћРїРёСЃР°РЅРёРµ РіСЂР°С„Р°", default="", subtype='NONE')
    clear_existing: bpy.props.BoolProperty(name="РћС‡РёСЃС‚РёС‚СЊ СЃС‚Р°СЂС‹Рµ РЅРѕРґС‹", default=True)
    auto_execute: bpy.props.BoolProperty(name="РЎСЂР°Р·Сѓ Р·Р°РїСѓСЃС‚РёС‚СЊ РіСЂР°С„", default=False)

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == "Qwen4NodeTree"

    def init(self, context):
        self.width = 340
        self.use_custom_color = True
        self.color = (0.32, 0.20, 0.42)

    def draw_buttons(self, context, layout):
        layout.prop(self, "graph_prompt", text="")
        layout.prop(self, "clear_existing", text="РћС‡РёСЃС‚РёС‚СЊ СЃС‚Р°СЂС‹Рµ РЅРѕРґС‹")
        layout.prop(self, "auto_execute", text="РЎСЂР°Р·Сѓ Р·Р°РїСѓСЃС‚РёС‚СЊ РіСЂР°С„")
        layout.separator()
        row = layout.row()
        row.scale_y = 1.4
        row.operator("qwen4.build_ai_graph", text="РЎРѕР±СЂР°С‚СЊ РіСЂР°С„ (AI)", icon='NODETREE')

    def execute(self):
        pass


class Qwen4_OT_build_ai_graph(bpy.types.Operator):
    """Build a node graph from the AI Architect description."""
    bl_idname = "qwen4.build_ai_graph"
    bl_label = "Build AI Graph"
    bl_options = {'REGISTER', 'UNDO'}  # noqa: RUF012

    def execute(self, context):
        tree = self._find_tree(context)
        if tree is None:
            self.report({'ERROR'}, "No Qwen4NodeTree found")
            return {'CANCELLED'}

        gen = None
        for n in tree.nodes:
            if n.bl_idname == "Qwen4NodeGraphGenerator":
                gen = n
                break
        if gen is None:
            self.report({'ERROR'}, "No Graph Generator node found")
            return {'CANCELLED'}

        prompt = gen.graph_prompt.strip()
        if not prompt:
            self.report({'WARNING'}, "Graph description is empty")
            return {'CANCELLED'}

        try:
            raw = self._request_llm(prompt)
        except urllib.error.URLError as e:
            self.report({'ERROR'}, f"Cannot connect: {e.reason}")
            return {'CANCELLED'}
        except Exception as e:  # noqa: BLE001
            self.report({'ERROR'}, f"LLM failed: {e}")
            return {'CANCELLED'}

        try:
            gd = json.loads(_extract_json(raw))
        except json.JSONDecodeError as e:
            self.report({'ERROR'}, f"Invalid JSON: {e}")
            return {'CANCELLED'}

        if gen.clear_existing:
            gen.location = (-1000, 0)
            for n in [x for x in tree.nodes if x.bl_idname != "Qwen4NodeGraphGenerator"]:
                tree.nodes.remove(n)

        nc, lc = _build_graph(tree, gd, gen)
        if nc == 0:
            self.report({'WARNING'}, "Empty graph")
            return {'CANCELLED'}

        if gen.auto_execute:
            bpy.ops.qwen4.run_graph()

        self.report({'INFO'}, f"Built: {nc} nodes, {lc} links")
        return {'FINISHED'}

    def _find_tree(self, context):
        scene = context.scene
        if scene and hasattr(scene, 'qwen4_props'):
            t = bpy.data.node_groups.get(scene.qwen4_props.tree_name)
            if t and t.bl_idname == "Qwen4NodeTree": return t
        sd = getattr(context, 'space_data', None)
        t = getattr(sd, 'node_tree', None) if sd else None
        if t and t.bl_idname == "Qwen4NodeTree": return t
        for t in bpy.data.node_groups:
            if t.bl_idname == "Qwen4NodeTree": return t
        return None

    def _request_llm(self, prompt):
        msgs = [{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
        body = json.dumps({"model": "qwen4", "messages": msgs, "temperature": 0.0}, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions", data=body, headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=300) as resp:
            result = json.loads(resp.read().decode('utf-8'))
        return result.get('choices', [{}])[0].get('message', {}).get('content', '') or ''


CLASSES = (
    Qwen4NodeGraphGenerator,
    Qwen4_OT_build_ai_graph,
)
