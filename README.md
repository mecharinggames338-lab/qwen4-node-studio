<div align="center">

# Qwen4 Comfy &amp; Node Studio

**v6.0** — *Native ComfyUI-Style Visual Node Graph &amp; Multimodal AI Production Suite for Blender 5.1*

[![Blender](https://img.shields.io/badge/Blender-5.1%2B-F5792A?style=flat-square)](https://www.blender.org/)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-GPL--3.0-blue?style=flat-square)](https://www.gnu.org/licenses/gpl-3.0.html)
[![Author](https://img.shields.io/badge/Author-mecharing-E4405F?style=flat-square)](https://github.com/mecharing)

A **native, ComfyUI-style visual node graph &amp; multimodal AI production suite** that runs entirely inside **Blender 5.1** — no external ComfyUI server, no separate Python environment, no VRAM-wasting middleman.

</div>

---

## ✨ Key Features

### 🧩 Native Node Graph — no external server
A real `bpy.types.NodeTree`-based graph (`Qwen4NodeTree`) runs **inside Blender 5.1**. Custom typed sockets, live links, and a topological executor work entirely in-process — you never leave Blender and never launch ComfyUI.

### ⚡ Non-blocking async execution
LLM calls run through `AsyncLLMTask` + `bpy.app.timers`, so the **UI never freezes**. Live progress streams into the 3D Viewport status bar while the main thread stays fully responsive.

### 🤖 AI Architect v2.0 — Graph Generator
Describe your goal in plain text and the **Graph Generator** auto-builds a complex, multi-stage node graph. Auto-layout arranges nodes into columns and groups pipeline stages into `NodeFrame` frames. **Extend mode** grafts a new subgraph onto an existing canvas node.

### 👁️ 360° Multimodal Vision Loop
- **Multi-View 4x Vision** captures the target from 4 angles (Front, Back, Left, Iso 3/4) into a stitched 2×2 grid (1024×1024).
- **Image Preview** renders Base64 PNG captures inline as node thumbnails.
- **Visual Critic** + **Iterative 360° Refiner** close the loop — the LLM critiques the render, emits corrected `bpy` code, and iterates until PASS.

### 🎮 Full 3D &amp; GameDev pipeline (46 nodes)
Geometry Nodes 5.1 (`ng.interface.new_socket`), procedural PBR shaders, auto-rigging, and audio-reactive animation (Blender 5.1 slots / channelbags). Cloth &amp; particle simulation, texture-atlas baking on Cycles GPU (OptiX), `UCX_` collision generation, `Color ID` masks, and batch **FBX/GLB** export for **Unreal Engine 5.8** and **Substance Painter**.

### 🔌 Live bridge &amp; local LLM manager
A **live bridge** (port **8081**) syncs the graph with **VS Code / Cline** in real time, and a built-in **local LLM server manager** (port **8080**) starts/stops the server to free VRAM instantly.

---

## 📦 Node Reference (46 nodes)

All nodes live in the `Qwen4` node tree and are grouped into three categories. Socket types: `str` (text / Base64 image / code), `obj` (object reference).

### 🟦 Input &amp; Context

| Node | Inputs | Outputs | Purpose |
|------|--------|---------|---------|
| `Qwen4NodePrompt` | — | `Prompt` (str) | Text prompt input. Prop: `prompt_text`. |
| `Qwen4NodeSceneContext` | — | `Context` (str) | Collects scene context (objects, selection). Prop: `include_selected`. |
| `Qwen4NodeViewportVision` | — | `Image` (str) | Captures the 3D viewport as a Base64 PNG. Prop: `resolution_pct`. |
| `Qwen4NodeReferenceImage` | — | `Image` (str) | Loads a reference image from disk, downscales to ≤1024px, emits Base64 PNG. Prop: `image_path`. |
| `Qwen4NodeMultiViewVision` | `Target` (obj) | `Image` (str) | Captures the target from 4 angles (Front/Back/Left/Iso 3/4), stitches a 2×2 grid (1024×1024) as Base64 PNG. |
| `Qwen4NodeSelectObject` | — | `Object` (obj) | Provides a target object to the graph. Prop: `target_object`. |
| `Qwen4NodePromptCombiner` | `Main Prompt`, `Style / Rules` (str) | `Combined` (str) | Merges the main prompt with a style preset/rules. Props: `style_preset`, `style_text`. |
| `Qwen4NodeImagePreview` | `Image` (str) | `Image` (str) | Decodes a Base64 PNG into an image datablock and renders it inline as a node thumbnail. |
| `Qwen4NodeBatchQueue` | — | `Prompt` (str), `Target` (obj) | Non-blocking batch: one generation task per line of a Text datablock. Props: `text_block`, `spacing_x`. |
| `Qwen4NodeGlobalHub` | — | `ProjectName`, `ExportDir`, `Seed` (str) | Broadcasts shared project parameters (name, export dir, seed) to multiple branches. |

### 🟪 AI Generators

| Node | Inputs | Outputs | Purpose |
|------|--------|---------|---------|
| `Qwen4NodeLLM` | `Prompt`, `Context`, `Image` (str) | `Code` (str) | Core LLM generator. Props: `mode`, `temperature`, `api_url`, `model_name`. |
| `Qwen4NodeExecCode` | `Code` (str) | `Result`, `Log` (str) | Executes generated `bpy` code in the scene. Props: `max_retries`, `save_to_text`. |
| `Qwen4NodeGeoNodes` | `Prompt`, `Context` (str), `Target` (obj) | `Code` (str) | Generates Geometry Nodes 5.1 code via LLM (`ng.interface.new_socket`). |
| `Qwen4NodeShaderPBR` | `Prompt` (str), `Target` (obj) | `Code` (str) | Generates a procedural PBR shader via LLM. |
| `Qwen4NodeAutoRig` | `Prompt` (str), `Target` (obj) | `Code` (str) | Auto-rigging (armature + weights) via LLM. |
| `Qwen4NodeVisionCritic` | `Prompt`, `Code`, `Image` (str) | `Code` (str) | Vision-guided critique: the LLM reviews the render and emits corrected code. |
| `Qwen4NodeVariantLoop` | `Prompt`, `Context` (str) | `LastObject` (obj) | Generates multiple unique object variants in a loop. Props: `variant_count`, `spacing_x`. |
| `Qwen4NodeAnimator` | `Prompt` (str), `Target` (obj) | `Code` (str) | LLM-generated keyframe animation (CYCLES F-Curve looping). |
| `Qwen4NodeIterativeRefiner` | `Prompt` (str), `Target` (obj) | `Target` (obj) | Vision-guided 360° refiner: capture → critique → fix, repeated until PASS. Prop: `iterations`. |
| `Qwen4NodeStudioLightCam` | `Prompt` (str), `Target` (obj) | `Code` (str) | Builds a 3-point light rig, world background, and a DOF camera via LLM. |
| `Qwen4NodeChatRefiner` | `Code` (str) | `Code` (str) | Non-blocking surgical point-edit of existing code via LLM. Prop: `followup_prompt`. |
| `Qwen4NodeTerrainBuilder` | `Prompt` (str) | `Code` (str) | Procedural terrain + height/slope biome shader via LLM. |
| `Qwen4NodeCurveArchitect` | `Prompt` (str), `Target` (obj) | `Code` (str) | Generates curve splines and pipes routed around the target via LLM. |

---

### 🟩 Mesh &amp; Pipeline

| Node | Inputs | Outputs | Purpose |
|------|--------|---------|---------|
| `Qwen4NodeGameDevPrep` | `Object` (obj) | `Result` (str) | GameDev prep: smart UV, normals, `Color ID` masks, `UCX_` collision. |
| `Qwen4NodeMeshPolish` | `Target` (obj) | `Target` (obj) | Polish: bevel, weighted normals, pivot-to-bottom. |
| `Qwen4NodeBatchExport` | `Target` (obj) | — | Batch export to FBX/GLB (Unreal Engine 5.8 / Substance Painter). |
| `Qwen4NodeAutoLOD` | `Target` (obj) | `Target` (obj) | Retopo (tris→quads) + decimated `_LOD1`/`_LOD2` copies. |
| `Qwen4NodeTextureBaker` | `Target` (obj) | `Target` (obj) | Bakes Normal/AO maps with Cycles GPU (32 samples) to PNG. |
| `Qwen4NodePhysicsSim` | `Target` (obj) | `Target` (obj) | Cloth / rigid-body / collision sim baked into the mesh. |
| `Qwen4NodeRenderOutput` | `Target` (obj) | `Image` (str) | Cycles GPU render (OpenImageDenoise) + optional bloom, emits Base64 PNG. |
| `Qwen4NodeVFXParticles` | `Target` (obj) | `Target` (obj) | Particle systems: sparks / steam / falling, with Newton physics. |
| `Qwen4NodeSurfaceScatter` | `Surface`, `Instance` (obj) | `Surface` (obj) | Geometry Nodes Poisson scatter with random scale / Z-rotation. |
| `Qwen4NodeVideoRender` | `Target` (obj) | `PreviewImage` (str) | Renders the animation to FFMPEG MPEG4/H264 (`qwen4_anim.mp4`). |
| `Qwen4NodePBRFolderLoader` | `Target` (obj) | `Target` (obj) | Scans a folder for PBR maps and builds a full Principled BSDF tree. |
| `Qwen4NodeBooleanKitbash` | `Base`, `Cutter` (obj) | `Base` (obj) | Boolean difference / union / intersect, optionally baked. |
| `Qwen4NodeClonerArray` | `Target` (obj) | `Target` (obj) | Linear or radial array of linked copies. |
| `Qwen4NodeCameraSwitcher` | `Target` (obj) | `Target` (obj) | Multi-camera rig with TRACK_TO + timeline-marker cuts. |
| `Qwen4NodeGreebleDetailer` | `Target` (obj) | `Target` (obj) | Geometry Nodes sci-fi greeble (subdivide + random extrude). |
| `Qwen4NodeSymmetryMirror` | `Target` (obj) | `Target` (obj) | Mirror modifier with bisect cut and normal recalculation. |
| `Qwen4NodeVoxelRemesh` | `Target` (obj) | `Target` (obj) | Voxel remesh + optional smooth modifier. |
| `Qwen4NodeMultiMatBaker` | `Target` (obj) | `Target` (obj) | AtlasUV + combined diffuse bake of all materials into one PNG. |
| `Qwen4NodeSceneOrganizer` | `Target` (obj) | `Target` (obj) | Moves asset + `UCX_` collision into a collection, parents to an Empty. |
| `Qwen4NodeAssetMarker` | `Target` (obj) | `Target` (obj) | Marks object + materials as Blender assets (Asset Browser). |
| `Qwen4NodeWorldEnv` | — | `Code` (str) | Configures the world: physical sky / studio dark / cyber neon. |
| `Qwen4NodeAudioReactor` | `Target` (obj) | `Target` (obj) | Bakes an audio amplitude envelope into transform F-Curves. |
| `Qwen4NodePoseController` | `Target` (obj) | `Target` (obj) | Armature pose tool: reset / flip X / save as Pose Asset. |

---

## 🗂️ Project Structure

```text
qwen4_node_studio/
├── __init__.py               # Add-on entry point: register/unregister, bl_info, delayed bridge start
├── blender_manifest.toml     # Blender 5.1 extension manifest (id, version, permissions)
├── utils.py                  # safe_register_class / safe_unregister_class helpers
├── node_graph/               # The visual node-graph engine
│   ├── sockets.py            # Custom typed sockets (str / obj / image / code)
│   ├── tree.py               # Qwen4NodeTree (bpy.types.NodeTree) + serialization
│   ├── nodes_ai.py           # Input & vision nodes (Prompt, SceneContext, ViewportVision,
│   │                         #   ReferenceImage, MultiViewVision, LLM, ImagePreview)
│   ├── nodes_builders.py     # ExecCode, GameDevPrep
│   ├── nodes_extended.py     # Core mesh/pipeline + AI builder nodes (21 nodes)
│   ├── nodes_v3.py           # PBRFolderLoader, ChatRefiner, TerrainBuilder, BooleanKitbash,
│   │                         #   ClonerArray, CameraSwitcher
│   ├── nodes_v4.py           # CurveArchitect, GreebleDetailer, SymmetryMirror, VoxelRemesh,
│   │                         #   MultiMatBaker, SceneOrganizer
│   ├── nodes_v6.py           # GlobalHub, WorldEnv, AudioReactor, PoseController
│   ├── executor.py           # Topological sort + async graph execution
│   ├── llm_client.py         # AsyncLLMTask, resolve_llm_endpoint (OpenAI-compatible)
│   └── node_architect.py     # AI Architect "Graph Generator" + 46-node catalogue + few-shot
├── bridge/                   # External-tool integration
│   ├── live_sync.py          # HTTP bridge server (port 8081) for VS Code / Cline
│   └── basalt_server.py      # Local LLM server manager (port 8080), VRAM release
└── ui/
    └── workspace_manager.py  # Sidebar panel, operators, Ctrl+Enter keymap, status bar
```

---

## 🚀 Installation &amp; Quick Start

### 1. Install the add-on
Copy the `qwen4_node_studio` folder into your Blender extensions directory:

```text
%APPDATA%\Blender Foundation\Blender\5.1\extensions\user_default\qwen4_node_studio
```

Then in Blender: **Edit → Preferences → Add-ons**, enable **Qwen4 Comfy &amp; Node Studio**
(or install it from the **Extensions** panel).

### 2. Connect an OpenAI-compatible LLM server
The add-on talks to any OpenAI-compatible chat-completions endpoint. By default it expects:

```text
http://127.0.0.1:8080/v1/chat/completions
```

The endpoint is resolved in this order:
1. **Per-node override** — set `api_url` / `model_name` on the `Qwen4NodeLLM` node.
2. **Scene property** — `Qwen4` sidebar → scene `qwen4_props`.
3. **Module default** — `127.0.0.1:8080`.

> 💡 Use the built-in **Basalt server manager** (sidebar → *Server*) to start/stop a local
> LLM server on port **8080** and free VRAM instantly, or point the add-on at an external
> server (LM Studio, vLLM, llama.cpp, etc.).

### 3. Open the Qwen4 panel
**3D Viewport → `N` (sidebar) → `Qwen4` tab.**

### 4. Build your first graph
- Click **Создать базовый граф (Шаблон)** for a starter template, or
- Click **Собрать граф (AI)** and describe your goal — the **AI Architect** builds and
  auto-lays-out a multi-stage graph grouped into `NodeFrame`s, or
- Pick a **Пресеты графов** preset (e.g. mesh generation, GameDev pipeline).

### 5. Run it
Press **`Ctrl + Enter`** in the Node Editor, or click **Run Graph** in the sidebar.
Progress appears live in the 3D Viewport status bar; the UI never freezes.

### Live bridge (optional)
The add-on runs a bridge server on port **8081** so **VS Code / Cline** can read and write
the live graph. It starts automatically with the add-on.

---

## 👤 Author

**Created by [mecharing](https://github.com/mecharing)**

If you find this project useful, consider giving it a ⭐ on GitHub.

---

## 🇷🇺 Кратко на русском

**Qwen4 Comfy &amp; Node Studio** — нативный визуальный граф нод в стиле ComfyUI для Blender 5.1,
встроенный прямо в Blender (без внешнего сервера ComfyUI).

- **Нативный граф нод** (`bpy.types.NodeTree`) — без внешних зависимостей.
- **Неблокирующее асинхронное выполнение** (`AsyncLLMTask` + `bpy.app.timers`) — интерфейс не зависает.
- **AI Architect v2.0** — авто-генерация многоступенчатых графов по текстовому описанию с авто-раскладкой по колонкам и группировкой этапов в рамки `NodeFrame`.
- **360° мультимодальное зрение** — съёмка объекта с 4 ракурсов в сетку 2×2 (`Multi-View 4x Vision`), живое превью картинок прямо внутри нод (`Image Preview`) и итеративное самоисправление 3D-геометрии (`Visual Critic` / `Iterative 360° Refiner`).
- **Полный 3D &amp; GameDev пайплайн (46 нод)** — Geometry Nodes 5.1, процедурные PBR-шейдеры, авто-риггинг и аудиореактивная анимация (система слотов/channelbags Blender 5.1), симуляция ткани и частиц, запекание текстурных атласов на Cycles GPU (OptiX), генерация `UCX_`-коллизий, `Color ID`-маски и пакетный экспорт в FBX/GLB для **Unreal Engine 5.8** и **Substance Painter**.
- **Live-мост с VS Code / Cline** (порт 8081) и встроенный менеджер локального LLM-сервера (порт 8080) для мгновенного освобождения VRAM.

**Автор:** [mecharing](https://github.com/mecharing)