<div align="center">

# Qwen4 Comfy &amp; Node Studio

**v8.0** — *Native ComfyUI-Style Visual Node Graph &amp; Multimodal AI Production Suite for Blender 5.1*

[![Blender](https://img.shields.io/badge/Blender-5.0%2B-F5792A?style=flat-square)](https://www.blender.org/)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-GPLv3--or--later-blue?style=flat-square)](https://www.gnu.org/licenses/gpl-3.0.html)
[![Author](https://img.shields.io/badge/Author-mecharing-E4405F?style=flat-square)](https://github.com/mecharing)

A **native, ComfyUI-style visual node graph &amp; multimodal AI production suite** that runs entirely inside **Blender 5.1** — no external ComfyUI server, no separate Python environment, no VRAM-wasting middleman.

</div>

---

## 📖 Overview

**Qwen4 Comfy &amp; Node Studio** turns Blender's node editor into a ComfyUI-like production pipeline:

- **50 native nodes** across 10 categories — AI, Animation, Builders, Geometry, Materials, Optimization, Other, Rendering, Scene, Simulation.
- **AI Graph Architect** — describe a pipeline in plain text and get a fully wired, auto-laid-out node graph.
- **Multimodal AI** — the assistant sees your viewport (360° multi-view capture) and can read/write files, run shell commands and control Blender through a live bridge.
- **Zero external dependencies** — pure `bpy` + Python stdlib.

---

## 🏗️ Architecture

```
qwen4_node_studio/
├── __init__.py              # addon registration, bl_info, panels
├── bridge/
│   ├── basalt_server.py     # Basalt LLM server launcher (port 8080)
│   └── live_sync.py         # HTTP/JSON bridge for external tools (port 8081)
├── node_graph/
│   ├── node_base.py         # Qwen4Node base class (status, progress, caching)
│   ├── node_registry.py     # dynamic registry of all Qwen4NodeTree subclasses
│   ├── node_architect.py    # AI Graph Architect (dynamic catalogue + validation)
│   ├── graph_cache.py       # Smart Graph Caching (per-node content hashing)
│   ├── history.py           # Undo/Redo stack (snapshot-based)
│   ├── executor.py          # graph execution engine
│   ├── llm_client.py        # OpenAI-compatible chat client (async tasks)
│   ├── sockets.py           # socket type definitions
│   ├── node_status.py       # node status tracking
│   ├── nodes_ai.py          # AI nodes (LLM, Vision, Prompt, etc.)
│   ├── nodes_builders.py    # Builder nodes (ExecCode, GameDevPrep, etc.)
│   ├── nodes_extended.py    # Extended nodes (v3+)
│   ├── nodes_v3.py          # v3 nodes
│   ├── nodes_v4.py          # v4 nodes
│   ├── nodes_v6.py          # v6 nodes
│   └── tree.py              # Qwen4 node tree management
├── ui/
│   ├── __init__.py          # UI registration
│   ├── workspace_manager.py # workspace layout, operators, keymaps
│   └── node_search_palette.py  # ComfyUI-style search palette (modal)
└── tests/                   # regression tests (cache, keymaps, palette, status)
```

**Key design decisions**

- **Dynamic registry** — every node class self-registers via `Qwen4NodeTree` subclasses; the AI Architect, the search palette and the UI panels all read from the *live* registry, so new nodes appear everywhere automatically.
- **Non-blocking AI** — LLM requests run in background threads (`AsyncLLMTask`) and are polled with `bpy.app.timers`; the UI never freezes.
- **Blender 5.1 API only** — `ng.interface.new_socket()`, `bpy.context.temp_override()`, no removed properties.

---

## ⚡ Smart Graph Caching (per-node hashing)

Every node caches its output keyed by a **content hash of its own inputs and properties** (`node_graph/graph_cache.py`):

- Inputs are hashed individually (sockets, node properties, upstream node hashes) — a change *anywhere* upstream invalidates only the affected branch.
- Unchanged nodes are **not re-executed**: re-running a graph after a single parameter tweak costs milliseconds, not minutes.
- The cache is per-tree and survives undo/redo snapshots, so `Ctrl+Z` never triggers a full re-render.

---

## 🔍 Search Palette

A ComfyUI/Unreal-style quick-add menu (`ui/node_search_palette.py`):

- Opens via `bpy.ops.node.qwen4_search_palette` (bind to a keymap of your choice in Blender preferences).
- Live fuzzy filtering by name / description / category across all 50 nodes.
- **Link-drop mode**: drag a link from an output socket and drop it on empty space — the palette opens pre-filtered to *compatible socket types*.
- Keyboard-first: `↑`/`↓` navigate, `Enter`/`Tab` confirm, `Esc` cancel.

---

## ↩️ Undo / Redo

Custom snapshot-based history (`node_graph/history.py`) independent of Blender's own undo:

- Every graph mutation (add/remove node, link, property change, AI build) pushes a snapshot.
- `Ctrl+Z` / `Ctrl+Shift+Z` (or the toolbar buttons) step through the stack.
- Snapshots are cheap: node/link topology + properties only, no mesh data.

---

## 👁️ 360° Multimodal Vision Critic

The assistant doesn't just read text — it **looks at your scene**:

- **Multi-View 4x Vision** captures the target from 4 angles (Front, Back, Left, Iso 3/4) into a stitched 2×2 grid (1024×1024) and sends it to the model as image content.
- **Vision Critic loop**: render → capture → critique → fix. The AI compares the render against your prompt and iterates (up to R1+R2 rounds by default) until the result passes QC.
- **Image Preview nodes** render Base64 PNG captures inline as node thumbnails.

---

## 🔌 Live Bridge

Two bridge components work together:

- **`bridge/basalt_server.py`** — launches and monitors the local **Basalt LLM server** (`basalt.exe serve` on port **8080**). Probes `/v1/models` to detect when the server is online.
- **`bridge/live_sync.py`** — runs an HTTP/JSON server on port **8081** that lets external tools (scripts, web UIs, other agents) control the addon:
  - `GET /status` — query addon status and Blender version.
  - `POST /execute` — execute Python code in Blender's main thread.
  - `POST /export` — export a node tree to JSON.
---

## 🤖 AI Graph Architect (v2.1)

The flagship feature (`node_graph/node_architect.py`):

- **Dynamic catalogue** — the system prompt is generated at runtime from the *live registry* of all registered `Qwen4NodeTree` classes: every node's `bl_idname`, sockets (with types and defaults) and graph-relevant properties. Add a node class → the architect immediately knows how to use it. No manual lists.
- **JSON graph validation** — the generated graph is validated before building: `bl_idname` existence, socket reference integrity, forbidden self-reference.
- **Self-correction loop** — on a JSON parse error the model gets one retry; on validation failure the errors are sent back for up to **two correction attempts**.
- **Automatic layout** — every successful build is re-arranged topologically via `auto_layout_graph()` (columns by dependency depth, frames by pipeline stage).
- **Extend mode** — graft a new subgraph to the right of the existing canvas instead of replacing it.

---

## 📦 Node Reference (50 nodes)

### 🤖 AI (10 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeChatRefiner` | Chat Prompt Refiner | Non-blocking point-edit of an existing generated script. | `Code` (String) | `Code` (String) |
| `Qwen4NodeImagePreview` | Image Preview | Decodes an incoming Base64 PNG, shows it inline, and passes it through. | `Image` (String) | `Image` (String) |
| `Qwen4NodeIterativeRefiner` | Iterative 360° Refiner | Iterative 360° refinement: capture 4 views, ask Vision to find defects. | `Prompt` (String), `Target` (Object) | `Target` (Object) |
| `Qwen4NodeLLM` | LLM Generator | Sends prompt + context + image to the local Basalt LLM and returns code. | `Prompt` (String), `Context` (String), `Image` (String) | `Code` (String) |
| `Qwen4NodeMultiViewVision` | Multi-View 4x Vision | Capture the target object from 4 angles and stitch into a 2x2 grid. | `Target` (Object) | `Image` (String) |
| `Qwen4NodePrompt` | Prompt | Multi-line prompt text input. | — | `Prompt` (String) |
| `Qwen4NodeReferenceImage` | Reference Image | Load a reference image from disk and emit it as a Base64 PNG. | — | `Image` (String) |
| `Qwen4NodeSceneContext` | Scene Context | Collects selected objects and scene metadata into a JSON payload. | — | `Context` (String) |
| `Qwen4NodeViewportVision` | Viewport Vision | Captures the 3D viewport as a Base64-encoded PNG image. | — | `Image` (String) |
| `Qwen4NodeVisionCritic` | Visual Critic (Vision) | Visual feedback loop with vision model. | `Prompt` (String), `Code` (String), `Image` (String) | `Code` (String) |

### 🎬 Animation (4 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeAnimator` | AI Animation & Keyframes | Generate animation keyframes via LLM. | `Prompt` (String), `Target` (Object) | `Code` (String) |
| `Qwen4NodeAutoRig` | Auto-Rig & Skin | Automatic rigging and skinning. | `Prompt` (String), `Target` (Object) | `Code` (String) |
| `Qwen4NodePoseController` | Rig Pose & Mirror Tool | Reset, mirror or asset-save the pose of an armature target. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeVariantLoop` | Batch Variants (Loop) | Generate multiple unique object variants in a loop. | `Prompt` (String), `Context` (String) | `LastObject` (Object) |

### 🔧 Builders (2 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeExecCode` | Execute Code | Executes received Python code with auto-fix retry loop (max 3 attempts). | `Code` (String) | `Result` (String), `Log` (String) |
| `Qwen4NodeGameDevPrep` | GameDev Prep | Game-dev preparation: Smart UV, normals, Color ID, UCX_ collision. | `Object` (Object) | `Result` (String) |

### 📐 Geometry (13 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeBooleanKitbash` | Boolean & Kitbash | Apply a Boolean modifier to cut / union / intersect two objects. | `Base` (Object), `Cutter` (Object) | `Base` (Object) |
| `Qwen4NodeClonerArray` | Array & Radial Cloner | Create a linear or radial array of copies of the target object. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeCurveArchitect` | Curve & Pipe Architect | Non-blocking LLM node generating curve splines and pipes. | `Prompt` (String), `Target` (Object) | `Code` (String) |
| `Qwen4NodeGeoNodes` | Geometry Nodes Builder | Generate Geometry Nodes modifier with specialized prompt. | `Prompt` (String), `Context` (String), `Target` (Object) | `Code` (String) |
| `Qwen4NodeGreebleDetailer` | Sci-Fi Greeble & Panels | Add technical sci-fi panel greeble to a mesh via Geometry Nodes. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeMoGraphEffector` | MoGraph Field Effector | Scatter a grid of instances scaled and offset in Z by distance to an effector empty (waves / arrays). | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeMeshPolish` | Mesh Polish & Pivot | Mesh cleanup and pivot adjustment. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodePromptCombiner` | Prompt Combiner | Combine multiple prompts into one unified request. | `Main Prompt` (String), `Style / Rules` (String) | `Combined` (String) |
| `Qwen4NodeSelectObject` | Select Object | Pick any scene object via eyedropper. | — | `Object` (Object) |
| `Qwen4NodeSurfaceScatter` | Surface Scatter (GN) | Scatter instances of one object over another object's surface. | `Surface` (Object), `Instance` (Object) | `Surface` (Object) |
| `Qwen4NodeSymmetryMirror` | Symmetry & Mirror Weld | Mirror an object across an axis with optional bisect cut and weld. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeTerrainBuilder` | Terrain & Biome Builder | Non-blocking LLM node generating a procedural terrain + biome shader. | `Prompt` (String) | `Code` (String) |
| `Qwen4NodeVoxelRemesh` | Voxel Remesh & Smooth | Rebuild a mesh with an even voxel topology and optional smoothing. | `Target` (Object) | `Target` (Object) |

### 🎨 Materials (4 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeMultiMatBaker` | Multi-Mat to 1 Atlas Baker | Bake all of an object's materials into a single diffuse atlas. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodePBRFolderLoader` | PBR Texture Folder Loader | Auto-build a Principled BSDF material from a folder of PBR textures. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeShaderPBR` | Shader PBR Builder | Generate procedural PBR shader. | `Prompt` (String), `Target` (Object) | `Code` (String) |
| `Qwen4NodeTextureBaker` | Cycles Texture Baker | Bake Normal / AO maps for the target object with Cycles. | `Target` (Object) | `Target` (Object) |

### ⚡ Optimization (1 node)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeAutoLOD` | Auto-LOD & Retopo | Retopo (tris → quads) and automatic LOD generation. | `Target` (Object) | `Target` (Object) |

### 🔗 Other (2 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeGraphDebugger` | Graph Test & Auto-Fix | Static graph audit + LLM JSON-patch auto-fix (non-blocking). | — | — |
| `Qwen4NodeGraphGenerator` | Graph Generator (AI Architect) | AI Architect v2.1 - builds a node graph from text (non-blocking). | — | — |

### 🎥 Rendering (7 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeBatchExport` | Batch Export (FBX/GLB) | Batch export to FBX/GLB. | `Target` (Object) | — |
| `Qwen4NodeBatchQueue` | Batch Prompt Queue | Process a queue of generation tasks from a Text datablock. | — | `Prompt` (String), `Target` (Object) |
| `Qwen4NodeCameraSwitcher` | Multi-Cam Timeline Switcher | Create several cameras around the target and bind them to timeline markers. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeRenderOutput` | Cycles Render & Post-FX | Render the scene with Cycles (GPU + denoise) and emit a Base64 preview. | `Target` (Object) | `Image` (String) |
| `Qwen4NodeStudioLightCam` | AI Studio Light & Cam | Generate a 3-point lighting rig, World background and a target camera. | `Prompt` (String), `Target` (Object) | `Code` (String) |
| `Qwen4NodeVideoRender` | Animation Video Render | Render the animation to an MP4 and emit a Base64 frame preview. | `Target` (Object) | `PreviewImage` (String) |
| `Qwen4NodeWorldEnv` | Studio & Sky Environment | Configure the scene world: physical sky, dark studio or cyber neon. | `Trigger` (Virtual) | `Code` (String) |

### 🏗️ Scene (3 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeAssetMarker` | Mark as Blender Asset | Mark the target object (and its materials) as a Blender asset. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeGlobalHub` | Global Parameter Hub | Broadcast shared project parameters (name / export dir / seed). | `Trigger` (Virtual) | `ProjectName` (String), `ExportDir` (String), `Seed` (String) |
| `Qwen4NodeSceneOrganizer` | Collection & Prefab Group | Group an asset (and its UCX collision) into a dedicated collection. | `Target` (Object) | `Target` (Object) |

### 🌊 Simulation (4 nodes)

| Node ID | Label | Description | Inputs | Outputs |
|---------|-------|-------------|--------|---------|
| `Qwen4NodeAudioReactor` | Audio-Reactive Animator | Animate a target's transform from an audio file's amplitude envelope. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeMantaflowSim` | Mantaflow Fluid & Smoke | Build an auto-baked Mantaflow domain (dense smoke, fire & explosion, or liquid splash) with a volumetric material. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodePhysicsSim` | Physics & Cloth Sim | Apply a cloth / rigid-body / collision modifier and bake the result. | `Target` (Object) | `Target` (Object) |
| `Qwen4NodeVFXParticles` | Particle & VFX Emitter | Emit a stylised particle effect (sparks, steam or falling drops). | `Target` (Object) | `Target` (Object) |

> The authoritative list is always the live registry — `node_registry.get_registry()` — which the AI Architect and the search palette consume at runtime.
---

## ⌨️ Hotkeys

| Key | Action | Operator |
|-----|--------|----------|
| `Ctrl+Enter` | Run graph | `qwen4.run_graph` |
| `Ctrl+Z` | Undo | `qwen4.undo` |
| `Ctrl+Shift+Z` | Redo | `qwen4.redo` |
| `Ctrl+Y` | Redo (alternative) | `qwen4.redo` |

> **Note:** The search palette is opened via the **Add menu** (`Shift+A`) or **F3 search**, not a dedicated hotkey.

---

## 🚀 Installation (Blender 5.1)

### Option A — Extensions preferences (recommended)

1. `Edit → Preferences → Get Extensions`.
2. Click the **⌄** arrow next to *Check for Updates* → **Install from Disk…**
3. Select the `qwen4_node_studio` folder (or a zipped copy of it).
4. Enable **Qwen4 Comfy &amp; Node Studio**.

### Option B — Manual install

1. Copy the `qwen4_node_studio` folder to:
   ```
   %APPDATA%\Blender Foundation\Blender\5.1\extensions\user_default\qwen4_node_studio
   ```
2. Restart Blender (or run `bpy.ops.extensions.repo_refresh_all()`).
3. Enable the addon: `Edit → Preferences → Add-ons → Qwen4 Comfy &amp; Node Studio`.

### First run

1. Open the **3D Viewport** → sidebar (`N`) → **Qwen4** tab.
2. Click **Create Workspace** to set up the node editor layout.
3. Configure your LLM endpoint in the addon preferences (OpenAI-compatible API).
4. Double-click the canvas (or press `Tab`) and start building — or press `Ctrl+Alt+W` and let the AI Architect do it for you.

---

## 🖼️ Screenshots &amp; GIFs

> Screenshots coming soon. Place them under `docs/screenshots/` and reference them here.

| | |
|---|---|
| *Workspace overview* | *Search palette* |
| *AI Architect in action* | *360° Vision Critic loop* |

---

## 🧪 Development

```powershell
# Lint
.venv\Scripts\ruff.exe check .

# Tests
.venv\Scripts\python.exe -m pytest tests/

# Verify registration in Blender 5.1 (background)
"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe" --background --python-expr "import bpy; bpy.ops.extensions.repo_refresh_all(); bpy.ops.preferences.addon_enable(module='bl_ext.user_default.qwen4_node_studio'); print('VERIFY_OK')"
```

---

## 📄 License

GPL-3.0-or-later — see [LICENSE](LICENSE).

---

<div align="center">

**Author: [mecharing](https://github.com/mecharing)**

*Built with ❤️ for the Blender community*

</div>