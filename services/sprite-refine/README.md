# Sprite Refinement (experimental)

An offline appearance pass for existing RGBA sprite sheets, part sheets, or
trusted self-contained SVGs. It calls the **existing ComfyUI service** through
its HTTP API. It does not launch a second GPU runtime or install custom nodes.
No model weights, generated media, or job data belong in Git.

## First run

Use the existing ComfyUI service to provision the GPU backend. The two new
optional bundles are declared in its manifest; both together download about
9.4 GB. If you already have compatible weights, set the checkpoint/ControlNet
names in sprite-refine's `.env` instead and skip the redundant download.

```bash
cd ~/code/local-ai/services/comfyui
./setup.sh --with-model sprite-sdxl --with-model sprite-sdxl-canny
./start.sh

cd ../sprite-refine
./setup.sh
./start.sh
curl -fsS http://127.0.0.1:8189/health
curl -fsS http://127.0.0.1:8189/v1/backend-health
```

`./setup.sh` follows local-ai's lifecycle helper and prints the resolved state
path. No models are owned by sprite-refine itself; ComfyUI setup owns their
provisioning. For repeated setups select `sprite-sdxl,sprite-sdxl-canny` in
ComfyUI's `COMFYUI_MODEL_BUNDLES` (preserve any existing selections).
The new model mappings are read on ComfyUI startup. If it was already running
and does not see the new checkpoints, recreate the container using the
existing lifecycle helper:

```bash
cd ~/code/local-ai/services/comfyui
uv run ../../scripts/local_ai.py compose --service-dir . -- up -d --no-build --force-recreate comfyui
```

The sprite-refine API uses Linux Docker host networking to reach the existing
loopback listener, without mounting ComfyUI's private state. It listens at
`http://127.0.0.1:8189`, with interactive OpenAPI docs at `/docs`.
`SPRITE_REFINE_COMFY_URL` should match your configured ComfyUI address/port;
`SPRITE_REFINE_UID/GID` should own the configured jobs directory (defaults
1000/1000). The HTTP service has no authentication, so keep it loopback-only.
No GPU reservation is needed for this client service. The repository-wide
setup helper still checks the host's NVIDIA prerequisites.

## Real Ambition fixture

Generate a complete eight-frame goblin run cycle and twelve native goblin
component rasters with the renderer from your Ambition checkout. This does not
install or change any game assets. It uses the renderer's Python environment.

```bash
LOCAL_AI=$HOME/code/local-ai
AMBITION=$HOME/code/ambition
WORK=$HOME/.cache/sprite-refine/goblin
cd "$AMBITION/tools/ambition_sprite2d_renderer"
uv run python "$LOCAL_AI/services/sprite-refine/scripts/make_ambition_fixture.py" \
    --ambition "$AMBITION" --out "$WORK" --parts
cd "$LOCAL_AI/services/sprite-refine"
```

The helper emits `goblin-run.png` and `.json` (untrimmed frames, exact pose
layout, origin, frame timing and landmark coordinates), and `goblin-parts.png`
and `.json` (native painter parts with pivot/crop transforms). The fixtures are
review sheets, **not** the published gameplay atlas or collision RON. The
exporter uses internal renderer APIs in the supplied Ambition revision; if
those change, update this adapter rather than adding a game dependency to the
service. Other supported clips include idle, walk, jump, dash and slash. Slash
also exports the generator's authored attack descriptor if present.

Run the identity smoke test first; it does not call ComfyUI:

```bash
uv run scripts/refine.py "$WORK/goblin-run.png" \
    --geometry "$WORK/goblin-run.json" --backend identity \
    --out "$WORK/run-identity.zip"
```

Then run the same source through the first neural baseline:

```bash
uv run scripts/refine.py "$WORK/goblin-run.png" \
    --geometry "$WORK/goblin-run.json" --backend sdxl-canny \
    --seed 11 --denoise 0.30 --control-strength 0.85 \
    --out "$WORK/run-sdxl-canny.zip"

unzip -o "$WORK/run-sdxl-canny.zip" -d "$WORK/run-sdxl-canny"
xdg-open "$WORK/run-sdxl-canny/review.png"
xdg-open "$WORK/run-sdxl-canny/animation-preview.gif"
```

To isolate the value of structural conditioning, use `--backend sdxl-img2img`
with the same seed, prompt, resolution, and denoise. Try denoise `.20`, `.30`,
`.40` in separate jobs; higher denoise permits more drift. For the part sheet:

```bash
uv run scripts/refine.py "$WORK/goblin-parts.png" \
    --geometry "$WORK/goblin-parts.json" --backend sdxl-canny \
    --work-size 1536 --denoise 0.30 --control-strength 0.85 \
    --out "$WORK/parts-sdxl-canny.zip"
```

The CLI also accepts a trusted self-contained SVG as its positional source.
It rasterizes locally using `resvg-py` (the same rasterizer Ambition uses);
the server takes only PNG. The SVG must have explicit pixel dimensions and a
transparent background. Sidecar coordinates must match that rasterization;
SVG vector path editing or landmark recovery is **not** implemented.

## MiniMax H3 Image comparison

If not already installed, run the existing ComfyUI setup with
`--with-model minimax-h3-image` and restart it. The service uses the existing
native model and encoder names. Review the model's license for your intended
use; this is a local experiment, not a production-license recommendation.

```bash
uv run scripts/refine.py "$WORK/goblin-run.png" \
    --geometry "$WORK/goblin-run.json" --backend h3-image \
    --work-size 2048 --out "$WORK/run-h3.zip"
```

H3 uses the native `MiniMaxH3ImageConditioning` node with the VAE attached,
six steps, CFG 1 and reference slots. An optional `--reference polished.png`
adds a second appearance-only reference. H3 has no low-denoise or edge
ControlNet in this graph; its `--denoise`, `--steps` and `--control-strength`
options do not apply. Explicit model-space width/height are preserved, then
mapped back to the source; the conservative 2048-long-side run is below the
recommended image area on a wide sheet. Try `--work-size 3072` for approximately
4.7 MP on the 2:1 run fixture, if VRAM/RAM permit. The H3 graph is based on the
pinned ComfyUI v0.45.0 node schema and the official image editing workflow,
but has not been tested with real weights in this checkout.

Sources:
- [ComfyUI H3 Image editing template](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_minimax_h3_image_edit.json)
- [ComfyUI v0.45.0 H3 nodes](https://github.com/Comfy-Org/ComfyUI/blob/v0.45.0/comfy_extras/nodes_minimax_h3.py)
- [SDXL base](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0)
- [SDXL Canny ControlNet](https://huggingface.co/diffusers/controlnet-canny-sdxl-1.0)

## Output contract

One job has one unchanged source coordinate system. The pipeline:

1. Retain original PNG and JSON bytes (if supplied), record their SHA-256s.
2. Flatten on neutral gray, apply a single aspect-preserving scale and pad
   to a multiple of 64 for the backend. Do not crop or center cells independently.
3. Submit the whole sheet using a native API graph. Save the prompt ID, exact
   graph and ComfyUI history. Fail on unexpected output dimensions instead of
   silently stretching or trying to match generated anatomy.
4. Invert the known scale/padding. Restore source alpha **byte-for-byte**.
   By default, retain original RGB at every fractional-alpha pixel to avoid
   matte-colored anti-alias halos; use `--allow-edge-color-changes` only if
   you accept possible halos. Opaque pixel RGB comes from the candidate.
5. Save raw and locked artwork separately, and produce a review panel. For
   the fixture manifest, overlay the original landmarks and generate an
   animated side-by-side preview using the authored frame order and timings
   (GIF duration quantization is only a preview limitation).

The service retains jobs under `${SPRITE_REFINE_DATA_ROOT}/jobs/<job_id>/`
(default `/data/services/local-ai/sprite-refine/jobs/`). The API accepts
multipart `POST /v1/refine` (`source`, optional `geometry`, optional
`reference`, JSON `settings` form field); a synchronous successful request
returns a job id, metrics and bundle URL. `GET /v1/jobs/{job_id}/bundle`
returns the zip. Failed jobs with a status file can be retrieved by their id
for debugging. One job at a time; a second submission receives HTTP 409. If
ComfyUI is unreachable or rejects the graph, the service fails rather than
substituting a no-op. An upstream timeout does **not** interrupt the shared
ComfyUI queue; inspect the recorded prompt ID before retrying. The server
cannot restore a running job after a process restart. User-managed cleanup
of both the service jobs and ComfyUI's `sprite-refine/` input/output subtrees
is required; neither is a canonical game asset store.

Key files:

| Artifact | Meaning |
|---|---|
| `source.png`, `geometry.json` | Original input and optional immutable metadata |
| `request.json` | Parameters, input hashes, model-space transform |
| `prepared.png` | Model input with neutral matte |
| `workflow.json`, `comfy-prompt.json`, `comfy-history.json` | Exact API graph and execution diagnostics (neural backends) |
| `raw.png`, `raw_registered.png` | Model output before silhouette constraint |
| `refined.png` | Geometry-locked RGBA candidate at original dimensions |
| `review.png` | Source/raw/locked/landmark comparison |
| `animation-preview.gif` | Side-by-side animation for supported fixture manifests |
| `metrics.json` | Alpha exactness, metadata equality, RGB change, raw background leakage proxy |

The alpha invariant does **not** prove pose/landmark accuracy. If the model
moves the face, joints, weapon, or interior outline, clipping to the source
alpha merely hides the exterior difference. The raw background score is a
neutral-color proxy, not segmented silhouette IoU. Landmark overlay uses the
authored coordinates, not inferred landmarks. Compare the candidate against
that overlay and against animated playback before approving it. Never rebuild
collision data from the refined image; keep the existing published metadata.

## Next experiment: real temporal and part-space conditioning

This first implementation deliberately starts with whole-sheet image editing,
not frame-by-frame independent generation. It tests the geometric contract and
whether the image models can produce a coherent shared style; it is **not**
true video conditioning and does not guarantee frame-to-frame identity.

Next, add a sequence backend (Wan VACE or H3 Fun ControlNet, after verifying
weights/license and API) that consumes every ordered frame's structural map,
optionally a style reference. Preserve exact frame count, crop/pad transforms,
source timing, and immutable per-frame geometry; model-native temporal padding
must be explicit and stripped before reassembly. Compare raw motion-compensated
flicker and manually annotated output landmarks against the sheet baseline.
For runtime parts, refine canonical art, project it into the original part
coordinates, and render through the **original** part flipbook rather than
extracting new parts or joints from the generated sheet. Validate joint seams,
weapon grip, left/right identities, and directional variants on held-out clips.

## CPU-only development tests

```bash
cd ~/code/local-ai
uv run --with-requirements services/sprite-refine/requirements.txt \
    python -m unittest discover -s tests -p test_sprite_refine.py -v
```

These test the real HTTP endpoint and a mocked ComfyUI upload/prompt/history/view
exchange for every neural graph. They do not establish GPU compatibility or
artistic quality. Test both real fixture identity jobs before neural inference.
