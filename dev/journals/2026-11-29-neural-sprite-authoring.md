# 2026-11-29 — Neural sprite authoring: refinement, redesign, and rig recovery

## Purpose and state at the end of the session

This is a research journal, not a declaration that neural sprites are ready
for production. It records a day of experiments in `local-ai` with Ambition's
procedural sprite renderer, including the failures, the first useful result,
commands to reconstruct it, and the next research directions. Keep this file
as a historical record; append new dated results rather than retroactively
turning hypotheses into facts. See also the existing engineering journal
[`gpt56.md`](gpt56.md) and the service's
[`README.md`](../../services/sprite-refine/README.md).

**Main conclusion:** reference-guided MiniMax H3 Image editing on individual
poses showed a visible improvement on Fia. Low-denoise SDXL whole-sheet
refinement did not. Viewpoint changes remain a serious failure mode. The
procedural rig is valuable both as a rendering substrate and as supervision
for a future inverse rig-fitting system. We now want two distinct workflows:
geometry-constrained appearance refinement, and free-form design/pose
exploration followed by recovery of new geometry. Neither should replace the
other. Missing-frame synthesis and texture baking are future work.

### Provenance and environment

- Date: 2026-11-29. Initial local-ai source snapshot `2946e3d67724`;
  initial Ambition source snapshot `c903d99e8c2e`. The successful local Fia
  job's sidecar actually records Ambition
  `287921a132f0c205c23669136c5c0a024caf1311`; don't assume the later local
  render is identical to the original archive. The source files may have
  local modifications not reflected in these commit IDs.
- Local development machine: `toothbrush`, two RTX 3090s (24 GiB each).
  The second GPU is a throughput opportunity, not proof that both GPUs can
  accelerate a single job or act as one 48 GiB device.
- Existing ComfyUI service owns models and GPU inference; new `sprite-refine`
  service is a lightweight HTTP client/orchestrator on loopback port 8189.
  The initial service was delivered as
  `local-ai-sprite-refine-overlay-2946e3d.zip`. Its README identifies the
  native ComfyUI v0.45.0 node schema. Exact local model/encoder names for the
  successful run are recorded below.
- Initial tests used actual Ambition renders, not invented stand-in artwork.
  The later GPU jobs were run on the maintainer's workstation. Assistant-side
  integration tests used mock ComfyUI inference, not a GPU.
- Keep generated images, job ZIPs, model weights, and host-specific state
  outside Git (see `AGENTS.md`). Store the journal and reusable source
  scripts in Git. Suggested local workspace: `~/.cache/sprite-refine/`;
  archive important successful jobs to durable local storage, not just a cache.

## 1. Motivation and model selection

Ambition already has procedural SVG/part-based sprites with known bones,
landmarks, pivots, depth order, motion clips, attachment points, and gameplay
collision data. Arbitrary diffusion-generated art loses those correspondences
and creates laborious re-annotation work. The original proposal was to treat
AI as an offline appearance backend rather than an animation or physics
authority. Render style, detail, shading, and clothing into existing poses;
retain the original runtime articulation and collision semantics.

Initial lead: [ComfyUI-H3Anim](https://github.com/Ercelcan/Comfyui-H3Anim).
Its documented reference/image-to-video and sprite-sheet export workflows
were interesting, but did not expose every authored pose as a hard framewise
constraint. It was not the implementation we tested. Potential alternative
research leads discussed:

- [MiniMax H3 Fun ControlNet Union 2.0](https://huggingface.co/alibaba-pai/MiniMax-H3-Fun-Controlnet-Union-2.0)
  and [ComfyUI workflow](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/video_minimax_h3_fun_controlnet_union.json):
  structural conditioning of a sequence, with edges, silhouettes, pose, etc.
- [Wan VACE](https://github.com/ali-vilab/VACE): reference/structure-conditioned
  video editing; 1.3B and 14B variants were discussed as alternatives.
- SDXL + Canny ControlNet as a simple baseline; IP-Adapter as an untested
  reference-conditioning alternative.
- [EbSynth](https://github.com/jamriska/ebsynth): example-based propagation,
  potentially combined with exact authored motion correspondence.
- LTX IC-LoRA and a custom geometry-conditioned renderer as longer-term leads.

None of the video models, EbSynth, or the proposed custom model were tested
in this session. H3 Image is distinct from H3 video/H3Anim. Check the current
upstream model and output-use licenses before production use, especially H3's
commercial-use restrictions; successful local inference is not a commercial
license. The links are leads from the discussion, not freshly verified license
advice.

## 2. Initial service and data contract

`services/sprite-refine/` was added on top of local-ai's existing ComfyUI
service. No second GPU runtime or custom ComfyUI nodes were needed. Backends:

| Backend | Role |
| --- | --- |
| `identity` | Lossless smoke test, no model |
| `sdxl-img2img` | Image-to-image baseline |
| `sdxl-canny` | Edge-conditioned baseline |
| `h3-image` | Native reference-guided image editing |

Input: RGBA PNG or locally rasterized trusted SVG plus an optional JSON
geometry sidecar (`sprite-refine.fixture.v1`). The fixture sidecar contains
cell rectangles in sheet space; landmarks are relative to the cell, +x right,
+y down. Timing, authored pose and other metadata are retained when supplied.
It is experimental geometry, **not** production hit/hurt boxes or atlas data.

Pipeline: retain original source and JSON bytes; flatten to neutral gray;
scale and pad to backend dimensions; infer; invert the known scale/pad;
restore original alpha byte-for-byte; by default retain source RGB on
fractional-alpha pixels to avoid matte halos. Retain raw output before alpha
locking. No learned registration or anatomical warp occurs in this pipeline.
The landmark overlay displays **authored** landmarks, not independently
redetected joints. Exact alpha is a silhouette invariant, not a guarantee of
joint alignment or appearance quality.

Job ZIPs include `source.png`, `geometry.json`, `prepared.png`, `reference.png`
(if supplied), `raw.png` (full model-space output), `raw_registered.png`
(inverse canvas transform only), `refined.png` (source alpha locked),
`request.json`, `workflow.json`, `comfy-prompt.json`, `comfy-history.json`,
`metrics.json`, `status.json`, `review.png` and an animation preview when
appropriate. Preserve complete ZIPs, not only the final PNGs.

### Provisioning (if not already running)

```bash
LOCAL_AI="$HOME/code/local-ai"
AMBITION="$HOME/code/ambition"
ROOT="$HOME/.cache/sprite-refine"
cd "$LOCAL_AI/services/comfyui"
./setup.sh --with-model sprite-sdxl --with-model sprite-sdxl-canny
./setup.sh --with-model minimax-h3-image
./start.sh
# Run the next service from another terminal if start.sh stays attached.
cd "$LOCAL_AI/services/sprite-refine"
./setup.sh
./start.sh
# From a client terminal:
curl -fsS http://127.0.0.1:8189/health
curl -fsS http://127.0.0.1:8189/v1/backend-health
```

Keep existing ComfyUI model selections when provisioning additional models;
consult service README/setup help for current options. The SDXL bundles were
estimated at 9.4 GB combined. Restart ComfyUI only when idle if new model
paths need to be picked up. The service uses local-ai's lifecycle convention;
setup provisions; start does not implicitly download/build.

Initial service validation reported 41 passing tests, identity exact RGBA and
geometry preservation on both goblin fixtures, and mocked ComfyUI graph/API
coverage for the three neural backends. This did not establish live model
quality or live GPU compatibility; subsequent local jobs supplied that evidence
for the tested backends. No claim that the full latest repo suite was rerun.

## 3. Goblin: whole-sheet and canonical-part baseline (negative result)

The fixture exporter uses Ambition's native goblin renderer, pose/layout, and
part painter. The run sheet has 8 frames, 1024 x 512; the canonical component
sheet has 12 parts, 1024 x 768. The component sheet retains native pivots and
crop offsets. Generate from the current Ambition renderer environment:

```bash
GOBLIN="$ROOT/goblin"
cd "$AMBITION/tools/ambition_sprite2d_renderer"
uv run python "$LOCAL_AI/services/sprite-refine/scripts/make_ambition_fixture.py" \
    --ambition "$AMBITION" --out "$GOBLIN" --parts
cd "$LOCAL_AI/services/sprite-refine"
uv run scripts/refine.py "$GOBLIN/goblin-run.png" \
    --geometry "$GOBLIN/goblin-run.json" --backend identity \
    --out "$GOBLIN/run-identity.zip"
uv run scripts/refine.py "$GOBLIN/goblin-run.png" \
    --geometry "$GOBLIN/goblin-run.json" --backend sdxl-canny \
    --seed 11 --denoise 0.30 --control-strength 0.85 \
    --out "$GOBLIN/run-sdxl-canny.zip"
uv run scripts/refine.py "$GOBLIN/goblin-parts.png" \
    --geometry "$GOBLIN/goblin-parts.json" --backend sdxl-canny \
    --work-size 1536 --denoise 0.30 \
    --out "$GOBLIN/parts-sdxl-canny.zip"
```

The maintainer submitted raw, registered and alpha-locked results. Both were
mostly smoothing, slight shading changes and small eye/linework changes;
not a convincing art upgrade. Some original linework was cleaner. Exact
comparison of the submitted locked RGBA outputs to the original fixtures
(recomputed from the images):

| Metric | Run | Parts |
| --- | ---: | ---: |
| Exact alpha equality | true | true |
| Mean absolute RGB change, opaque pixels, 0–255 | 16.8274 | 13.1497 |
| Source canvas occupied by nonzero alpha | 15.3477% | 3.1438% |

Original job manifests were not supplied for these images, so the commands
above are the proposed baseline, **not** proof of the exact settings actually
used. The RGB difference metric describes magnitude of change, not quality.
The sparse sheet wastes inference capacity; the parts in particular occupy
only about 3% of the canvas. Low denoise and strong edge conditioning plausibly
further limit the model, but those causes were not independently isolated.
Dense temporary packing, higher-resolution parts, and conditioning with an
actual style reference are preferable to simply enlarging empty sheets.

A stronger SDXL baseline was proposed (not a separately verified goblin run):

```bash
uv run scripts/refine.py "$GOBLIN/goblin-run.png" \
    --geometry "$GOBLIN/goblin-run.json" --backend sdxl-canny \
    --work-size 1536 --denoise 0.65 --control-strength 0.55 --steps 40 \
    --out "$GOBLIN/run-aggressive.zip"
```

### Related Ambition rig issue (separate upstream fix)

Goblin shoulder drift was traced to projected torso-local sockets moving with
quantized chest yaw while the chest art did not visibly turn with them. The
maintainer clarified that freezing yaw would conceal the problem. A separate
Ambition overlay `ambition-goblin-shoulder-yaw-overlay-c903d99.zip` introduced
continuous 2.5D chest projection, fixed anatomical sockets under hierarchical
FK, shoulder/torso blending, and a two-handed hammer IK reach adjustment.
Reported 103 focused tests passed, including shoulder containment for 12 looks;
full fighter suite and atlas-size impact not verified. Do not treat old goblin
fixtures as representing that updated rig. This is not a local-ai code change.
It illustrates why source geometry quality matters for both neural workflows.

## 4. Fia: stronger test fixtures and first whole-sheet results

Fia tests layered clothing, expressive head/hair, multiple views, articulated
coat tails, and more challenging humanoid attack motion. Her normal, touched,
and void forms share rig structure. The transformation into `fia_void` is
**touched -> void**, not normal -> touched; the latter is a separate row of
`fia_touched`. The void palette is black and white. The authored transformation
uses a hybrid rig and separate layers for rear ribbons, character, shroud and
front ribbons. There are 18 frames at 75 ms each; preserve the original
compositing rather than asking the model to recreate the effects.

The standalone [`make_fia_fixture.py`](../../services/sprite-refine/scripts/make_fia_fixture.py)
uses Fia's actual internal renderer APIs, solves bones, and crops each clip
with one shared tight crop (no rescaling; landmarks translated accordingly).
It exports an eight-frame `attack_side` clip, the 18-frame void transform,
and canonical normal/void reference images. The exporter was delivered
separately and executed locally by the maintainer; assistant-side complete
rendering timed out with CairoSVG fallback. Use the renderer's native
resvg environment. A future renderer API change may require adapting it.

```bash
WORK="$ROOT/fia"
mkdir -p "$WORK"
cd "$AMBITION/tools/ambition_sprite2d_renderer"
uv run python "$LOCAL_AI/services/sprite-refine/scripts/make_fia_fixture.py" \
    --ambition "$AMBITION" --out "$WORK"
cd "$LOCAL_AI/services/sprite-refine"
```

Outputs: `fia-attack-side.{png,json}`, `fia-void-transform.{png,json}`,
`fia-reference.png`, `fia-void-reference.png`. The later local attack fixture
used 175 x 232 cells from a 384 x 512 native frame, crop `[115,271,290,503]`.
The successful frame was zero-based index 1 (`attack_side:1`), 60 ms,
`front_3q`, 22 solved bone origins. Re-exporting from a new revision may
change those dimensions and values; do not mix mismatched source/sidecars.

Fia whole-sheet SDXL test:

```bash
uv run scripts/refine.py "$WORK/fia-attack-side.png" \
    --geometry "$WORK/fia-attack-side.json" --backend sdxl-canny \
    --work-size 2048 --denoise 0.65 --control-strength 0.55 --steps 40 \
    --out "$WORK/attack-sdxl.zip"
```

The submitted comparison showed degraded facial identity, red headwrap turning
brown, loss of wrench/pockets/seams, softer lines, and variable facial details.
Both maintainer and assistant preferred the procedural source. No matching job
manifest was supplied to verify all settings. Stop spending GPU time on whole
sheets until a model proves it can improve one pose.

H3 void-transform whole-sheet experiment:

```bash
uv run scripts/refine.py "$WORK/fia-void-transform.png" \
    --geometry "$WORK/fia-void-transform.json" --backend h3-image \
    --work-size 2048 \
    --prompt 'Redraw this animation sheet as professionally illustrated 2D fighting game artwork. Improve anatomy, clothing folds, facial detail, lighting and linework. Preserve every pose, character identity, frame position, and transformation stage. The supernatural void effects must remain black and white.' \
    --out "$WORK/transform-h3.zip"
```

Observed raw sheet (2048 x 1664): improved volume, folds and shading in the
first few colored frames, but an older/tired-looking Fia and weaker identity;
most black-and-white ribbons remained similar. Not an accepted asset. No
manifest for the transform job was supplied. Better architecture: refine or
redesign the three character appearances, then reuse the existing procedural
ribbons, shroud and timing. That avoids regenerating already correct effects.

## 5. Breakthrough: reference-conditioned single-frame H3

The maintainer supplied a polished concept reference with multiple heads,
expressions and turnaround views. Its local path:

```
assets/concept_art/characters-main/Fia/Fia Character Design Refinement Sheet.png
```

(relative to Ambition). The large left full-body illustration is the first
appearance reference. The supplied sheet measured 1448 x 1086. The following
was the original successful crop recipe and frame-extraction recipe (the job
ZIP has the actual reference bytes, so prefer those for exact replication).

```bash
REF="$AMBITION/assets/concept_art/characters-main/Fia/Fia Character Design Refinement Sheet.png"
uv run --with pillow python - "$REF" "$WORK" <<'PY'
from PIL import Image
from pathlib import Path
import json, sys
ref = Image.open(sys.argv[1]); work = Path(sys.argv[2])
w, h = ref.size
ref.crop((0, int(h * .17), int(w * .242), h)).save(work / 'concept-reference.png')
sheet = Image.open(work / 'fia-attack-side.png')
meta = json.loads((work / 'fia-attack-side.json').read_text())
cell = meta['cells'][1]
x, y, w, h = cell['rect_xywh']
sheet.crop((x, y, x+w, y+h)).save(work / 'attack-single.png')
meta['cells'] = [dict(cell, index=0, rect_xywh=[0, 0, w, h])]
meta['canvas_size'] = [w, h]
meta['frame_count'] = 1
(work / 'attack-single.json').write_text(json.dumps(meta, indent=2))
PY
uv run scripts/refine.py "$WORK/attack-single.png" \
    --geometry "$WORK/attack-single.json" \
    --reference "$WORK/concept-reference.png" \
    --backend h3-image --work-size 1536 --seed 11 \
    --prompt "Redraw the character in Picture 1 at the illustration quality of Picture 2. Match the reference character's facial construction, freckles, red headband, brown ponytail, expressive eyes, confident ink outlines, warm cel shading, mechanic clothing, and material detail. Preserve the exact pose, joint locations, proportions, viewing angle, and framing of Picture 1. Keep the plain gray background. Do not copy the reference pose or background." \
    --out "$WORK/attack-reference-single.zip"
```

The reference-guided output was judged substantially better than the original:
cleaner and more confident ink lines, more defined facial structure, more hair
and clothing detail, retained red headband and identity. The locked version
looked nearly as good as the raw registered version. This is the first
positive qualitative result. It does not prove landmark accuracy, animation
coherence, or generalization to other characters.

### Verified provenance of the positive run

The maintainer subsequently uploaded a complete job bundle as `out.zip`.
It contained the exact successful settings, reference and 22-landmark source.
Archive this bundle under `attack-reference-single.zip` (or preserve the
already existing original job if byte-equivalent). Observed SHA-256 of the
uploaded `out.zip`:

```
f6c5d6ff9a2e3968f0a49d5192ee8ab2450cbe45e20f74046d8a64258207b80f
```

If the bundle is lost, reconstructing via the above commands is an experiment,
not a guarantee of identical results. Model, runtime and renderer versions
must agree. Actual `request.json`, `workflow.json` and `metrics.json` record:

| Field | Observed value |
| --- | --- |
| Job ID | `9b30f4824e3749eaba2f160863819679` |
| Seed | 11 |
| Requested work-size | 1536 |
| Source | 175 x 232 |
| Model-space canvas | 1216 x 1536 |
| Scaled source / pad offset | 1159 x 1536 / (28, 0) |
| Actual reference | 350 x 902 |
| UNet | `minimax_h3_image_pruned_int8_convrot.safetensors` |
| Encoder | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` |
| VAE | `minimax_h3_image_vae_fp16.safetensors` |
| Conditioning | `MiniMaxH3ImageConditioning`, two input images |
| Actual sampler | Euler, simple scheduler, 6 steps, CFG 1.0, denoise 1.0 |
| Reported service elapsed seconds | 180.969 |
| Foreground RGB MAE, 0–255 | 15.093935 |
| Size / alpha / geometry bytes exact | true / true / true |
| Alpha mismatch pixels | 0 |
| Landmark accuracy / temporal consistency | not measured / not measured |

`request.json` includes generic settings `steps=24`, `denoise=0.3`,
`control_strength=0.85`, and `edge_preserve=true`, but the actual H3 graph
uses six steps, full denoising and no Canny ControlNet. Do not interpret those
generic request values as H3's sampling configuration. The graph prepends
`Edit <Picture 1>.` and appends `Use <Picture 2> for appearance only, not pose or layout.`
The source/reference/geometry hashes in the actual bundle are:

```
source    0146d773a9c5f3e2a93ce70065fd49505eadc6db55003baf4fb920d44eb5650e
reference edfcf0bd2b081611751916ed9ba849168045d5b06e73e918ed99fce710d86f31
geometry  3080a7afd413c634a9012ab48c3b593709a2ba8f97914947991e0d29cb506f4e
```

Recover the exact inputs of a retained anchor instead of recropping:

```bash
ANCHOR="$WORK/attack-reference-single.zip"
unzip -p "$ANCHOR" source.png > "$WORK/attack-single.png"
unzip -p "$ANCHOR" geometry.json > "$WORK/attack-single.json"
unzip -p "$ANCHOR" reference.png > "$WORK/concept-reference.png"
unzip -p "$ANCHOR" request.json
unzip -p "$ANCHOR" workflow.json
unzip -p "$ANCHOR" metrics.json
```

### Concurrent job problem

A second job submitted while the void transform was running received HTTP 409:
`One job is already running; retry after it finishes`. This is a service-level
single-job guard, not proof that the first job is making progress. Inspect
ComfyUI queue/worker logs, service logs, and `nvidia-smi` before retrying.
Don't loop on every exception indefinitely: only retry confirmed busy 409s.
The later batch and redesign scripts do this with bounded waits. Proposed
future queue + status/cancellation + one backend worker per GPU, with
explicit GPU assignment and resource leasing; no dual-GPU or queue changes
were implemented in this session. Measure independent-job throughput first;
per-job latency may not improve. Use the existing service-specific GPU policy.

## 6. Per-frame refinement: partially successful, viewpoint failure

[`refine_frames.py`](../../services/sprite-refine/scripts/refine_frames.py)
reuses the full anchor settings, reference bytes and successful matching frame;
extracts and submits other cells one at a time; preserves exact source alpha,
geometry and frame placement. It validates cached jobs and stores the plan in
`experiment.json`. It retries busy HTTP 409 only, with bounded timeout, and
can resume missing frames. It uses a fixed seed to control one variable;
fixed seed is not an identity or temporal coherence guarantee.

```bash
cd "$LOCAL_AI/services/sprite-refine"
uv run scripts/refine_frames.py "$WORK/fia-attack-side.png" \
    --geometry "$WORK/fia-attack-side.json" \
    --anchor "$ANCHOR" --frames 1,3,5,7 \
    --out "$WORK/attack-per-frame"
xdg-open "$WORK/attack-per-frame/comparison.png"
# Complete the fixed-reference baseline when desired (not a confirmed success):
uv run scripts/refine_frames.py "$WORK/fia-attack-side.png" \
    --geometry "$WORK/fia-attack-side.json" \
    --anchor "$ANCHOR" --out "$WORK/attack-per-frame"
```

Outputs: `comparison.png`, `refined-sheet.png`, `raw-registered-sheet.png`,
unchanged `geometry.json`, `experiment.json`, `progress.json`, `jobs/000.zip`
through `jobs/007.zip` as generated, and `animation-preview.gif` only when
all frames are complete. Unprocessed cells are blank, not implicit source
art. Mocked tests of anchor reuse, 409 retry, resume and assembly passed;
local GPU comparison for the selected four frames was then supplied:

- 01 (windup/front three-quarter), 03 (extended strike/profile), 07
  (recovery): reasonable quality and acceptable to the maintainer, albeit
  with minor differences in contours and design details.
- 05 (rear three-quarter follow-through): raw image is attractive but turns
  the head toward the viewer, revealing a face absent in the original. The
  alpha-locked version clips the changed hair/head and is visibly bad. This
  is a mismatch between authored orientation and generated appearance, not
  an intrinsic failure of alpha locking. A face-heavy front reference likely
  contributed, but that causal explanation is not proven.
- Four stills are not an animated consistency test. The full eight-frame
  refined animation was not confirmed in this session.

### View-dependent references and targeted retry

Use the side, front, and rear body views in the concept sheet as references
selected by the exported `cells[i].view` (head orientation can also matter).
An early suggested crop was off; the maintainer reported the retry seemed to
work well enough nevertheless. The following revised normalized crops were
visually checked against the supplied 1448 x 1086 concept sheet during journal
preparation. They isolate the five small full-body views, not the large hero
illustration. They may need adjustment if the sheet changes. The resulting
references are low resolution, and this exact corrected crop has not been
run through H3 yet.

```bash
uv run --with pillow python - "$REF" "$WORK" <<'PY'
from PIL import Image
from pathlib import Path
import sys
ref = Image.open(sys.argv[1]); work = Path(sys.argv[2])
w, h = ref.size
boxes = {
    'front':    (.251, .674, .314, .940),
    'front_3q': (.315, .674, .376, .940),
    'side':     (.377, .674, .434, .940),
    'back_3q':  (.435, .674, .491, .940),
    'back':     (.492, .674, .550, .940),
}
for view, (l,t,r,b) in boxes.items():
    ref.crop((round(l*w),round(t*h),round(r*w),round(b*h))).save(work / f'reference-{view}.png')
PY
uv run --with pillow python - "$WORK" <<'PY'
from PIL import Image
from pathlib import Path
import json, sys
work = Path(sys.argv[1]); sheet = Image.open(work/'fia-attack-side.png')
meta = json.loads((work/'fia-attack-side.json').read_text())
cell = meta['cells'][5]
x,y,w,h = cell['rect_xywh']
sheet.crop((x,y,x+w,y+h)).save(work/'attack-frame-05.png')
meta.update(canvas_size=[w,h],frame_count=1,cells=[dict(cell,index=0,rect_xywh=[0,0,w,h])])
(work/'attack-frame-05.json').write_text(json.dumps(meta,indent=2))
PY
uv run scripts/refine.py "$WORK/attack-frame-05.png" \
    --geometry "$WORK/attack-frame-05.json" \
    --reference "$WORK/reference-back_3q.png" \
    --backend h3-image --work-size 1536 --seed 11 \
    --prompt 'Redraw Picture 1 at the illustration quality of Picture 2. Preserve the exact authored pose, back three-quarter viewing angle, silhouette, framing, joint locations and proportions. Keep the head turned away; do not reveal a face or turn toward the viewer. Match the hair, red headband, mechanic clothing, ink outlines and warm cel shading. Keep the flat gray background.' \
    --out "$WORK/attack-frame-05-back3q-corrected.zip"
```

Try `reference-back.png` if the rear three-quarter reference still exposes too
much face. **Cache warning:** the original chat suggested copying a new job
into `jobs/frame-05.zip`. That was wrong. The actual name is `jobs/005.zip`,
and the current batch intentionally rejects jobs whose settings or reference
bytes differ from the anchor. Do not overwrite it; keep the rear-view result
as a separate candidate. Implement per-frame reference/prompt profiles and
explicit approved overrides with their own provenance before assembling mixed
jobs. No such integration was implemented yet.

## 7. New direction: holistic redesign and missing-frame exploration

The maintainer explicitly requested permission for the model to move parts,
change proportions and improve the overall artwork, then re-detect the new
pose. This is a distinct mode with different acceptance criteria:

| Mode | Geometry authority | Goal |
| --- | --- | --- |
| Constrained refinement | Existing authored rig | Improve appearance without changing pose |
| Holistic redesign | Generated candidate, then reviewed recovered rig | Discover better design/proportions |
| Repose / animation completion | Generated candidate poses, then fitted rig | Improve motions or fill missing frames |
| Texture baking | Existing or revised rig, learned appearance | Reusable parts, deterministic playback |

For redesign, exact alpha/IoU is a diagnostic of change, **not** a quality
objective. Permit changed silhouettes, hands, proportions, pose and view
within requested art direction. Preserve identity and readability. New
collision/attachment geometry must be authored or fitted and reviewed, never
silently copied from the old image or generated automatically from alpha.

[`explore_sprite_design.py`](../../services/sprite-refine/scripts/explore_sprite_design.py)
was delivered as a separate experimental client. It reuses H3 Image and its
reference slots; no server changes. The tool pads the input (default 1.45x),
submits an explicitly looser prompt, and saves the original inputs and
experiment plan. It then **ignores** the service's locked output and recovers
new transparency and landmark proposals from the full-resolution `raw.png`.

- `redesign`: retain character identity, general action and direction; permit
  body proportions, contours, and joint positions to change.
- `repose`: new requested action/view; original pose is only a starting point.
- `recover`: run offline on an existing single-frame ZIP, no GPU inference.

```bash
uv run scripts/explore_sprite_design.py generate \
    --anchor "$ANCHOR" --mode redesign --work-size 2048 --seed 11 \
    --direction 'Improve the entire character holistically. Make the anatomy, silhouette, clothing, hands, facial expression and fighting stance more natural and appealing. Adjust proportions and joint positions wherever beneficial.' \
    --out "$WORK/redesign-01"
uv run scripts/explore_sprite_design.py generate \
    --anchor "$ANCHOR" --mode repose --work-size 2048 --seed 11 \
    --direction 'A dynamic airborne spinning kick, with strong torso rotation, expressive hands, convincing foreshortening, and a flowing mechanic coat. Make the action immediately readable as a fighting game sprite.' \
    --out "$WORK/repose-kick"
xdg-open "$WORK/redesign-01/recovery/review.png"
```

These are proposed live generation runs, not results yet observed in the
session. Use new output dirs for different generation settings (the script
refuses an existing `job.zip`). `--source` and `--geometry` may override the
anchor source together; `--reference` may override the reference. The default
anchor source is the original procedural pose, **not** its polished output.

Output: `job.zip`, `experiment.json`, `original-source.png`,
`original-geometry.json`, plus `recovery/` containing `raw-full.png`,
`candidate-full.png` (new RGBA, full model canvas), `candidate-alpha.png`,
`candidate-native-scale.png` (keeps padding, not a tight source crop),
`landmark-proposals.json`, `landmark-proposals.png`, `recovery-metrics.json`,
and `review.png`. Use the recovered candidate, not `refined.png`, for redesign.

### Baseline geometry recovery on an actual H3 job

Before generating radically different poses, run the recovery on the positive
anchor. This isolates recovery from design changes:

```bash
uv run scripts/explore_sprite_design.py recover "$ANCHOR" \
    --out "$WORK/recovery-baseline"
xdg-open "$WORK/recovery-baseline/review.png"
```

The assistant ran this on the uploaded `out.zip`. Recovery estimates the
flat background from border pixels, keys foreground by color difference,
keeps components with sufficient strong evidence, fills only tiny enclosed
holes and removes the approximate matte color from fractional-alpha pixels.
It does not restore original alpha. Landmark movement is estimated by
forward/backward OpenCV DIS optical flow (tracking canvas capped at 768
pixels on the long side); low texture, occlusion, or inconsistent flow flag
uncertain proposals. The original authored points are transformed into model
space first. Native-scale coordinates are included as another coordinate
system. Green means review, not acceptance; orange means low confidence;
pink means source point. The method is not semantic pose detection.

Actual `recovery-metrics.json`:

| Metric | Value |
| --- | ---: |
| Background median RGB | (127,127,127) |
| Border noise p99 | 3 |
| Matte thresholds low/high | 6 / 22 |
| Silhouette IoU with original in model space | 0.9670111643 |
| New foreground outside old mask | 12,776 pixels |
| Old foreground lost | 2,737 pixels |
| Candidate touches canvas border | false |
| Landmark proposals | 22 |
| Low-confidence proposals | 5 |

These are actual recovery measurements on the **constrained** positive H3
job before alpha locking, not evidence of success on a new kick or major
redesign. The assistant also reported a synthetic translation check with
18 higher-confidence tracked landmarks and median displacement error 0.07
model-space pixels; this validates simple correspondence only, not a new
pose. No synthetic test artifact is retained in this journal. Matte keying
can mistake gray clothing/shadows for background; inspect alpha and allow
`--matte-low`/`--matte-high` overrides. Optical flow is unreliable across
large changes of viewpoint, topology, occlusion, or pose.

### Independent detection (next test, not yet validated)

An optional [rtmlib](https://github.com/Tau-J/rtmlib) Wholebody detector
(RTM-style human pose estimation, ONNX Runtime, balanced, CPU) predicts body,
face and hand keypoints independently from the generated image. The first
use downloads models. Try on the same anchor and then a major pose change:

```bash
uv run --with rtmlib --with onnxruntime scripts/explore_sprite_design.py recover \
    "$ANCHOR" --detect-pose --out "$WORK/recovery-baseline-detector"
uv run --with rtmlib --with onnxruntime scripts/explore_sprite_design.py recover \
    "$WORK/repose-kick/job.zip" --detect-pose --out "$WORK/repose-kick/recovery"
```

Use `humanoid-detection.json` and `humanoid-detection.png` for review. The
implementation was not tested with actual detector weights. It does not map
human left/right keypoints to Ambition near/far joints, and cannot directly
recover accessories, coat hems, nonhuman anatomy or collision geometry.
Cross-check with authored correspondence when valid and manually review low
confidence or occluded points. For goblins and other nonhumanoids, a generic
human detector is not a general solution.

## 8. Planned research and acceptance criteria

Prioritize cheap tests with the current successful anchor. Do not assume a
more complex model is better until it wins a controlled comparison.

1. **View-aware generation.** Store a character reference profile keyed by
   form, body view and head view, with references and hashes, per-pose prompts,
   and explicit allowed geometry drift. Select using authored view metadata,
   not an inferred view if it is already available. Use targeted regeneration
   and preserve winning jobs, not a single global prompt for every pose.
2. **Holistic redesign.** Run several seeds on one Fia pose, then a substantially
   different pose. Judge art first. Compare raw/recovered alpha, silhouette
   change, independent pose detection, and manual landmarks. If detection
   fails, try segmentation and interactive annotation; do not reduce the
   ambition of redesign merely to make optical flow pass.
3. **Per-part rendering and correspondence.** Export semantic part IDs,
   visible masks and unoccluded part rasters, part-local UVs/transforms,
   depth order, pivots, bone hierarchy, source/target correspondence and
   motion vectors from Ambition. Use exact known geometry to warp a successful
   keyframe into neighboring poses without inference. Compare against
   independently generated keyframes. These passes are proposed, not yet
   exported by the existing fixture scripts.
4. **Neural texture baking.** Inverse-project approved artwork into canonical
   part space. Use only visible pixels and appropriate view/expression;
   account for occlusion, joints, nonrigid clothing and view-dependent shading.
   Fuse multiple observations, retaining confidence and seam masks. Generate
   missing surfaces or inpaint seams only when necessary. Reassemble through
   the actual runtime part renderer and compare against reference poses.
   Keep articulated parts as the default, with whole-sprite/part flipbooks
   where appropriate. Avoid flattening everything into video sprites.
5. **Inverse rig fitting.** Combine semantic segmentation and independent
   landmarks with the authored rig's hierarchy, bone-length priors, pose/IK,
   depth/visibility and part boundaries. Solve for pose first; for holistic
   redesign optimize body dimensions/chargen and local geometry as separate
   variables. Use several views jointly to resolve ambiguity; avoid fitting
   each frame's anatomy independently. Keep new collision/weapon contact
   geometry and attachments explicit and reviewable. For nonhumanoids explore
   part-conditioned matching or a custom detector trained on exact procedural
   labels. This is the route back into the procedural generator, not just a
   way to attach hitboxes to AI pictures.
6. **Fill missing frames.** Use two approved neighboring keyframes, desired
   normalized time, and a provisional authored intermediate pose as inputs.
   Compare deterministic FK/IK interpolation plus texture warp to generative
   interpolation and video conditioning (Wan VACE or H3 video). Recover/fix
   landmarks and fit the whole motion jointly, with stable segment lengths,
   contact points and temporal continuity; keep original clip timing unless
   explicitly redesigning the motion. A generative midpoint API and animation
   fitter do not exist yet. Do not confuse per-frame image inference with
   temporal interpolation.
7. **Void and effects.** Bake/refine each form (normal, touched, void) as
   reusable art; maintain monochrome void motif. Keep the authored effects,
   region-change timing, z-order and shroud separate. For a redesigned rig,
   re-evaluate the fitted effect silhouette rather than reusing old bounds.
8. **Throughput and experiment management.** Add real job queue/status,
   cancellation, per-model worker capabilities, model/encoder hashes and
   resource leasing. Two independently pinned ComfyUI workers on the two
   3090s could accelerate frame/seed sweeps. Benchmark GPU utilization, VRAM,
   elapsed time and quality per method; don't assert aggregate VRAM or single
   job speedup. Retain reusable outputs and atomic resumable manifests.

Suggested measurement suite: before/after art preference, silhouette IoU and
boundary displacement, independently verified landmark errors normalized by
body height, part-label agreement, motion-compensated flicker, foot/contact
error, loop discontinuity and attachment alignment. For constrained mode,
proposed targets were >=95% silhouette IoU before any forced lock, <=1% body
height landmark error, 100% frame correspondence and zero unintended changes
to collision metadata. These are aspirational, not measured acceptance
thresholds. For free-form redesign use review and rig-fit validity rather
than forcing original silhouettes/joints. Never interpret alpha equality
or RGB difference alone as artistic success.

## 9. What to preserve so the experiment can be resumed

- Git: service implementation, the three helper scripts, this journal, and
  future experiment manifests stripped of host secrets/state. The initial
  goblin exporter belongs in `services/sprite-refine/scripts/` as well.
- Durable external archive: original Ambition fixtures with JSON and commit
  IDs; exact concept/reference crops; the successful `attack-reference-single.zip`
  (uploaded as `out.zip`); original per-frame job bundles and 05 retry;
  any future redesign job ZIPs and candidate geometry/masks. Back up the
  `fia-recovery-baseline.zip` output or regenerate from the anchor.
- Earlier delivery artifacts (names for recognition, not required downloads):
  `ambition-goblin-sprite-refine-fixtures-c903d99.zip`,
  `ambition-goblin-identity-smoke-results.zip`, and the separate Ambition
  shoulder overlay. None of these generated media archives belong in Git.
- Exact helper versions accompanying this entry (SHA-256):

```
464abcb387525ce8e6fc3367529f5d7ff613f34cdb780e5d308c9584e4af4c5f  make_fia_fixture.py
863f5e051f9b1833f3b5ff9ee1d5d8132c3850b18936e036ba32a1dad7c1a47d  refine_frames.py
71167970b4a44e28e8b900acda6788bb93f8f91adf5d7fc015b1238f97611d29  explore_sprite_design.py
```

The recovery-baseline archive delivered in the session had SHA-256
`02864951f7078ab2c9d2653ceaf7718d7cc82a623e10a9b929e5c1967352cb04`.
The exact reference sheet and images are intentionally not embedded here;
the concept art remains in Ambition and the raw jobs belong in the external
workspace. Preserve the successful anchor before deleting caches. Use current
script versions if they have since been improved, but retain hashes and
settings for any replication claim.

### End-of-session status

| Item | Status |
| --- | --- |
| Service, fixtures, exact-alpha pipeline | Implemented; identity and mock integration tested |
| SDXL whole-sheet baseline | Local outputs reviewed; not a meaningful improvement |
| H3 reference-guided single pose | Actual successful local job, visually preferred |
| H3 fixed-reference four poses | Three acceptable, rear view mismatch |
| Rear-view reference retry | Maintainer reported promising despite wrong crop; no separate job bundle inspected |
| Free-form redesign/repose generation client | Implemented; live unconstrained results not yet reviewed |
| Independent alpha recovery / optical flow | Tested on actual successful H3 job, proposals unapproved |
| Semantic pose detector | Optional implementation, live weights untested |
| Dense packing, texture baking, rig fitting, missing-frame synthesis | Proposed |
| Queue and dual GPU workers | Proposed |

**Next concrete run:** preserve the anchor, generate `redesign-01` and
`repose-kick`, inspect the full-resolution new alpha and independent pose
detection, and compare against authored geometry where meaningful. In
parallel, finish view-specific references and an explicit override mechanism
for the existing per-frame workflow. Only after these experiments decide
which designs are worth baking into reusable parts or fitting back into
chargen. Don't discard the procedural artwork simply because the model can
produce a good still image.
