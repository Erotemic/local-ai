# ComfyUI service

General local ComfyUI service. The service is not tied to one model family.
MiniMax H3 video, MiniMax H3 Image, and Ideogram 4.6 are optional declared
bundles rather than part of the service identity. The recipe pins ComfyUI
v0.48.0 for native Ideogram 4.6 support.

## First use

```bash
./setup.sh
./start.sh
```

Setup initializes configuration, prints the storage plan, creates directories,
and builds the image. ComfyUI itself has no required weight bundle.

Default resolved state:

```text
/data/services/local-ai/comfyui/
├── models/                 ComfyUI-managed/local models
├── input/                  input files
├── output/                 generated media
├── user/                   user config/workflows
├── custom_nodes/           mutable node checkouts
└── cache/
    ├── huggingface/        disposable cache
    └── torch/              disposable cache

/data/services/hf-repos/             canonical shared model repositories, mounted RO
```

The UI defaults to `http://127.0.0.1:8188`.

## Optional model bundles

Available now:

```text
minimax-h3           (video)
minimax-h3-image     (text-to-image and reference editing)
ideogram-4.6         (INT8 text-to-image and precise editing, 24 GB GPU)
sprite-sdxl          (SDXL base, sprite-refine baseline)
sprite-sdxl-canny    (SDXL Canny ControlNet for sprite-refine)
```

Select the desired bundle while editing `.env`:

```dotenv
COMFYUI_MODEL_BUNDLES=minimax-h3-image
```

Then ordinary setup provisions the selected files into:

```text
/data/services/hf-repos/Comfy-Org/MiniMax-H3-Image/
```

You can also request it for one setup run:

```bash
./setup.sh --with-model minimax-h3-image
```

The existing mapping in `extra_model_paths.yaml` exposes that canonical tree to
native ComfyUI model loaders without copying it into private ComfyUI state.
For both, use `COMFYUI_MODEL_BUNDLES=minimax-h3,minimax-h3-image`. The image
bundle reuses the video bundle's Qwen3-VL text encoder when available, without
making the video bundle a dependency. Model-specific notes live in
`docs/minimax-h3.md` and `docs/minimax-h3-image.md`.

For Ideogram 4.6, first accept the gated model license and authenticate to
Hugging Face, then run `./setup.sh --with-model ideogram-4.6`. See the
[Ideogram 4.6 guide](docs/ideogram-4.6.md) for the 3090 configuration,
workflows and verification.

Low-level maintenance commands, after setup has initialized configuration:

```bash
./scripts/check_minimax_h3_models.sh
./scripts/download_minimax_h3_comfy.sh
./scripts/check_minimax_h3_image_comfy.sh
./scripts/download_minimax_h3_image_comfy.sh
```

For offline sprite-sheet and SVG refinement, see the
[sprite-refine service](../sprite-refine/README.md). It uses these optional
SDXL bundles or the existing H3 Image bundle through the ComfyUI HTTP API.

## GPU selection

`PRIMARY_GPU=auto` selects the NVIDIA GPU with the widest active PCIe link. Set
an explicit GPU index in `.env` if desired.

Inspect topology with:

```bash
./scripts/gpu_topology.sh
```

## Start contract

`./start.sh` does not create configuration, download model bundles, or build the
image. It starts already-provisioned state with `docker compose up --no-build`.

## Network exposure

The root `LOCAL_AI_BIND_ADDRESS` defaults to `127.0.0.1`. Broader exposure is
explicit. The previous setup's host IPC and unconfined seccomp settings are not
defaults here.
