# Ideogram 4.6 Dev on a 24 GB GPU

The `ideogram-4.6` optional bundle provisions the official ComfyUI INT8 ConvRot
repack of the diffusion transformer and Qwen3-VL 8B encoder, the Flux 2 VAE,
and the Magic Prompt LoRA. ComfyUI v0.48.0 includes the native implementation
and workflow templates; no external custom nodes or separate inference service
are required. See the [release notes](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.48.0).

## Provisioning

1. Sign into Hugging Face and accept the license on
   [Ideogram-4.6-dev-Comfy](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev-Comfy).
   This is a gated repository, distinct from the original Diffusers checkpoint.
2. Authenticate on the host as the user running setup. Do not put credentials
   in the repository or the container environment.

```bash
uvx --from huggingface_hub hf auth login
cd ~/code/local-ai/services/comfyui
./setup.sh --with-model ideogram-4.6
./start.sh
```

For repeated provisioning, append `ideogram-4.6` to the comma-separated
`COMFYUI_MODEL_BUNDLES` setting in the service `.env`, keeping any existing
bundles. The command-line selection is for one setup invocation only. Use
`./setup.sh --with-model ideogram-4.6 --plan` to inspect the plan (setup may
still initialize/migrate configuration). Add `--accept-defaults` to accept
staged settings noninteractively.

Setup advances old recipe defaults (v0.31.0 or v0.45.0) to v0.48.0, with a
new image tag. Explicit custom pins are preserved; if your custom revision
predates native Ideogram 4.6 support, edit `COMFYUI_REF` and `COMFYUI_IMAGE`
with `./setup.sh --edit-service --with-model ideogram-4.6`. Existing models,
workflows, images and custom nodes remain in the existing volumes. Custom
nodes may need updates for the new core version. Setup does not stop the
existing server; start recreates it if the image/configuration changed.

## Files and memory

Canonical directory under `HF_REPOS_ROOT` (by default `/data/services/hf-repos`):

```text
ideogram-ai/Ideogram-4.6-dev-Comfy/
  diffusion_models/ideogram_4.6_int8_convrot.safetensors
  text_encoders/qwen3vl_8b_int8_convrot.safetensors
  vae/flux2-vae.safetensors
  loras/qwen3vl_8b_ideogram_4.6_magic_prompt_lora_bf16.safetensors
```

Approximately 20.1 GB decimal total (9.59 + 9.35 + 0.336 + 0.840 GB).
The files remain in the read-only shared model mount, with native ComfyUI
loader paths registered for all four components. BF16 weights are not selected.
Allow additional disk space for Hugging Face download cache and the Docker build.

INT8 is the starting point for an RTX 3090 (Ampere); the published package
size is not a peak VRAM measurement. ComfyUI manages loading/offloading; the
GPU should have most of its 24 GB available. Keep the default GPU auto-selection
or set `PRIMARY_GPU` explicitly in `.env`. Start at 1024 x 1024, batch size 1,
and one reference image. Increase resolution/reference count after measuring
actual memory usage. Offloading may be slower on a narrow PCIe link. Check with
`nvidia-smi` and `./scripts/gpu_topology.sh`; release other GPU workloads if needed.
The original upstream NF4 package is a possible lower-memory alternative using
Ideogram's own runtime, not a drop-in replacement for these ComfyUI weights.

## Workflows and smoke test

Open `http://127.0.0.1:8188` (or your configured address and port), then open
Templates and search for `Ideogram 4.6`. ComfyUI v0.48.0 installs the matching
workflow template package. If needed, import the official JSON via these links:

- [Text to image](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_ideogram_4_6_text_to_image.json)
- [Image edit](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_ideogram_4_6_image_edit.json)

Check that all four loader dropdowns select the filenames listed above. Do not
use the automatic model downloader to duplicate them in the private model tree.
Use the native template's 12-step Euler sampler, BasicGuider (no CFG or negative
prompt), and Ideogram 4 Scheduler with mu=1.25, std=2.25, alpha=0.25.

1. Generate at 1024 x 1024, batch size 1, with a prompt such as `A watercolor
   painting of a blue teapot on a plain cream background`. Keep Magic Prompt on.
2. Open the editing template, upload the first output (instead of the example
   image), and prompt `Change the teapot from blue to green, keeping the shape
   and background unchanged`. Use the template's Snapback node for preservation.
3. Confirm both images save to the normal ComfyUI output directory and inspect
   whether the edit preserved the background. For exact wording, switch Magic
   Prompt off to pass your prompt directly. For multi-reference editing, feed
   the same ordered reference list into both the magic prompt and reference
   latent nodes; Snapback receives only the image being edited.

The Magic Prompt LoRA belongs only on the caption-rewriting branch, not the
base encoder used to condition the diffusion model. The official templates
already implement this. Do not confuse the local native nodes with paid API
nodes in the UI.

For an installed bundle, check the on-disk files without downloading:

```bash
uv run ../../scripts/local_ai.py model check ideogram-4.6 --service-dir .
```

After starting, check the UI and logs if nodes or loaders are missing:

```bash
curl --fail http://127.0.0.1:8188/system_stats
docker logs --tail 100 comfyui
```

Use the configured port if non-default. A file check and a responding server
are not proof of GPU inference; the two workflow runs above are the acceptance
test. The recipe has not been GPU-tested on a 3090 by the patch author.

## License

The weights use the [Ideogram 4.6 Non-Commercial Model Agreement](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev-Comfy).
Commercial use is permitted only within the agreement's revenue threshold
(under USD 1 million including affiliates); third-party hosting/API service
requires a separate agreement. Review the actual terms, including restrictions
on outputs, before using this model for commercial work. The ComfyUI service
remains local by default; no paid Ideogram API key is needed for these workflows.
