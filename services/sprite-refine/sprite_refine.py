"""Geometry-preserving sheet refinement: ComfyUI graphs and artifact handling.

This is not a game geometry generator. Coordinates are unchanged; exact source
alpha is restored after refinement. That does not validate internal anatomy.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path
import time
from typing import Any
import uuid
import zipfile

import httpx
import numpy as np
from PIL import Image, ImageDraw, UnidentifiedImageError

BACKENDS = ("identity", "sdxl-img2img", "sdxl-canny", "h3-image")
BACKGROUND = (128, 128, 128)
MAX_BYTES = 40 * 1024**2
MAX_PIXELS = 16_777_216
DEFAULT_PROMPT = (
    "Polish the existing 2D game sprite artwork with refined hand-painted forms, "
    "clean intentional linework, restrained material shading, crisp readable facial features, "
    "and consistent color and lighting across all cells. Preserve character identity, "
    "pose, proportions, silhouette, equipment, joint positions, every cell's placement "
    "and the exact arrangement. Do not add, remove, move, merge or rearrange sprites. "
    "Keep the plain neutral gray background. No labels, text, borders, shadows on the ground or scenery."
)
NEGATIVE = "new pose, changed anatomy, changed layout, extra limbs, missing limbs, text, labels, grid lines, scenery, cast shadow, watermark, photorealism"


class RefinementError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    backend: str = "sdxl-canny"
    prompt: str = DEFAULT_PROMPT
    seed: int = 11
    denoise: float = 0.30
    control_strength: float = 0.85
    steps: int = 24
    # Longest model-space side; 0 selects backend default.
    work_size: int = 0
    # At fractional alpha, retain original edge color to avoid matte halos.
    edge_preserve: bool = True

    def validate(self) -> None:
        if self.backend not in BACKENDS:
            raise ValueError(f"Unknown backend: {self.backend}")
        if not isinstance(self.prompt, str) or not self.prompt.strip() or len(self.prompt) > 16000:
            raise ValueError("prompt must have 1..16000 characters")
        if type(self.seed) is not int or not 0 <= self.seed < 2**63:
            raise ValueError("seed must be an integer in [0, 2**63)")
        if not 0.0 <= self.denoise <= 1.0 or not 0.0 <= self.control_strength <= 2.0:
            raise ValueError("denoise must be 0..1 and control_strength 0..2")
        if type(self.steps) is not int or not 1 <= self.steps <= 100:
            raise ValueError("steps must be 1..100")
        if type(self.work_size) is not int or self.work_size not in (0,) and not 256 <= self.work_size <= 4096:
            raise ValueError("work_size must be 0 or 256..4096")
        if type(self.edge_preserve) is not bool:
            raise ValueError("edge_preserve must be boolean")


@dataclass(frozen=True)
class Canvas:
    source_size: tuple[int, int]
    scaled_size: tuple[int, int]
    work_size: tuple[int, int]
    offset: tuple[int, int]


def load_png(data: bytes, *, require_alpha: bool = True) -> Image.Image:
    if len(data) > MAX_BYTES:
        raise ValueError("PNG exceeds upload limit")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format != "PNG" or getattr(im, "n_frames", 1) != 1:
                raise ValueError("Expected one static PNG image")
            if im.width * im.height > MAX_PIXELS:
                raise ValueError("Image exceeds pixel limit")
            if require_alpha and "A" not in im.getbands() and "transparency" not in im.info:
                raise ValueError("Source PNG must include alpha transparency")
            result = im.convert("RGBA")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid PNG") from exc
    if require_alpha and result.getchannel("A").getbbox() is None:
        raise ValueError("Source is entirely transparent")
    return result


def png_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def flatten(im: Image.Image, background: tuple[int, int, int] = BACKGROUND) -> Image.Image:
    bg = Image.new("RGBA", im.size, (*background, 255))
    return Image.alpha_composite(bg, im.convert("RGBA")).convert("RGB")


def prepare(im: Image.Image, settings: Settings) -> tuple[Image.Image, Canvas]:
    # No individual cell packing, centering or cropping. One common transform.
    longest = settings.work_size or (2048 if settings.backend == "h3-image" else 1024)
    scale = longest / max(im.size)
    size = tuple(max(1, round(d * scale)) for d in im.size)
    work_size = tuple(max(64, math.ceil(d / 64) * 64) for d in size)
    offset = tuple((w - s) // 2 for w, s in zip(work_size, size))
    prepared = Image.new("RGB", work_size, BACKGROUND)
    prepared.paste(flatten(im).resize(size, Image.Resampling.LANCZOS), offset)
    return prepared, Canvas(im.size, size, work_size, offset)


def restore(source: Image.Image, raw: Image.Image, canvas: Canvas, edge_preserve: bool) -> tuple[Image.Image, Image.Image]:
    if raw.size != canvas.work_size:
        raise RefinementError(f"Backend returned {raw.size}, expected {canvas.work_size}; refusing implicit registration")
    x, y = canvas.offset
    w, h = canvas.scaled_size
    registered = raw.convert("RGB").crop((x, y, x + w, y + h)).resize(source.size, Image.Resampling.LANCZOS)
    # The model sees a matte; preserve source RGB at fractional-alpha edges
    # rather than baking gray into transparent pixels. Never change alpha.
    src = np.asarray(source)
    rgb = np.array(registered)
    alpha = src[..., 3]
    if edge_preserve:
        rgb[alpha < 255] = src[..., :3][alpha < 255]
    else:
        rgb[alpha == 0] = src[..., :3][alpha == 0]
    out = Image.fromarray(np.dstack((rgb, alpha)), "RGBA")
    return out, registered


def metrics(source: Image.Image, output: Image.Image, registered: Image.Image) -> dict[str, Any]:
    a, b = np.asarray(source), np.asarray(output)
    foreground = a[..., 3] >= 128
    outside = a[..., 3] == 0
    # These are diagnostics of the raw RGB output, NOT a silhouette IoU or
    # landmark accuracy estimate. Gray artwork can evade background scoring.
    diff = np.abs(np.asarray(registered).astype(np.int16) - np.asarray(BACKGROUND, dtype=np.int16))
    changed = np.abs(a[..., :3].astype(np.int16) - b[..., :3].astype(np.int16))
    return {
        "size_preserved": source.size == output.size,
        "alpha_exact": bool(np.array_equal(a[..., 3], b[..., 3])),
        "alpha_mismatch_pixels": int(np.count_nonzero(a[..., 3] != b[..., 3])),
        "foreground_rgb_mae_0_255": float(changed[foreground].mean()) if foreground.any() else None,
        "raw_background_non_gray_fraction_threshold_24": float((diff.max(axis=-1)[outside] > 24).mean()) if outside.any() else None,
        "landmark_accuracy": "not measured; independently inspect raw and locked output",
        "temporal_consistency": "not measured; whole sheet conditioning is not temporal conditioning",
    }


def validate_geometry(data: bytes, source_size: tuple[int, int]) -> dict[str, Any]:
    """Opaque JSON sidecar, optional known schema. Never rewrite it."""
    try:
        manifest = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("geometry must be a JSON object") from exc
    if not isinstance(manifest, dict):
        raise ValueError("geometry must be a JSON object")
    if "canvas_size" in manifest and manifest["canvas_size"] != list(source_size):
        raise ValueError("geometry canvas_size does not match source PNG")
    if manifest.get("schema") == "sprite-refine.fixture.v1":
        cells = manifest.get("cells")
        if not isinstance(cells, list) or not cells:
            raise ValueError("fixture cells must be a nonempty list")
        for cell in cells:
            if not isinstance(cell, dict):
                raise ValueError("fixture cell must be an object")
            rect = cell.get("rect_xywh")
            if not isinstance(rect, list) or len(rect) != 4 or any(type(v) is not int for v in rect):
                raise ValueError("fixture cell requires integer rect_xywh")
            x, y, w, h = rect
            if min(x, y) < 0 or min(w, h) < 1 or x + w > source_size[0] or y + h > source_size[1]:
                raise ValueError("fixture cell outside canvas")
            landmarks = cell.get("landmarks", {})
            if not isinstance(landmarks, dict) or any(
                not isinstance(pt, list) or len(pt) != 2 or any(
                    type(v) not in (float, int) or not math.isfinite(v) for v in pt
                ) for pt in landmarks.values()
            ):
                raise ValueError("fixture landmarks must be finite coordinate pairs")
            if manifest.get("kind") == "animation" and (
                type(cell.get("duration_ms")) is not int or not 10 <= cell["duration_ms"] <= 60000
            ):
                raise ValueError("animation duration_ms must be an integer in 10..60000")
    return manifest


def review(source: Image.Image, raw_registered: Image.Image, output: Image.Image, manifest: dict | None) -> Image.Image:
    # Compare at a common scale; geometry overlay on locked output is a
    # diagnostic, never an estimate of where generated landmarks really are.
    ims = [flatten(source), raw_registered.convert("RGB"), flatten(output)]
    if manifest and manifest.get("schema") == "sprite-refine.fixture.v1":
        overlay = ims[-1].copy()
        draw = ImageDraw.Draw(overlay)
        for cell in manifest.get("cells", []):
            x, y, w, h = cell["rect_xywh"]
            for pt in cell.get("landmarks", {}).values():
                if isinstance(pt, list) and len(pt) == 2:
                    px, py = x + pt[0], y + pt[1]
                    draw.ellipse((px-2, py-2, px+2, py+2), fill=(255, 70, 180), outline=(0, 0, 0))
            draw.rectangle((x, y, x+w-1, y+h-1), outline=(90, 110, 130))
        ims.append(overlay)
    labels = ["SOURCE", "RAW REGISTERED (before alpha lock)", "ALPHA LOCKED", "AUTHORED LANDMARKS (not inferred)"]
    scale = min(1.0, 1400 / source.width, 900 / source.height)
    w, h = [max(1, round(d*scale)) for d in source.size]
    cols = 2
    panel = Image.new("RGB", (cols*w, math.ceil(len(ims)/cols)*(h+24)), (38, 41, 46))
    draw = ImageDraw.Draw(panel)
    for i, im in enumerate(ims):
        x, y = (i % cols)*w, (i//cols)*(h+24)
        panel.paste(im.resize((w,h), Image.Resampling.LANCZOS), (x,y+24))
        draw.text((x+6,y+6), labels[i], fill="white")
    return panel


def animation_preview(path: Path, source: Image.Image, output: Image.Image, manifest: dict | None) -> None:
    if not manifest or manifest.get("schema") != "sprite-refine.fixture.v1" or manifest.get("kind") != "animation":
        return
    frames, durations = [], []
    for cell in manifest["cells"]:
        x, y, w, h = cell["rect_xywh"]
        if w > 1024 or h > 1024 or len(manifest["cells"]) > 120:
            return  # review convenience, not a production animation exporter
        frame = Image.new("RGB", (2*w, h+24), (38,41,46))
        for i, image in enumerate((source, output)):
            frame.paste(flatten(image.crop((x,y,x+w,y+h))), (i*w,24))
        d = ImageDraw.Draw(frame)
        d.text((6,6), "SOURCE", fill="white")
        d.text((w+6,6), "REFINED", fill="white")
        frames.append(frame)
        durations.append(cell["duration_ms"])
    if frames and all(f.size == frames[0].size for f in frames):
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0, disposal=2)


def node(class_type: str, **inputs: Any) -> dict[str, Any]:
    return {"class_type": class_type, "inputs": inputs}


def graph(settings: Settings, input_name: str, canvas: Canvas, reference_name: str | None = None) -> dict[str, Any]:
    """Native Comfy API-format graph, no custom nodes or arbitrary client graph."""
    if settings.backend == "identity":
        raise ValueError("identity has no Comfy graph")
    g = {"1": node("LoadImage", image=input_name)}
    if settings.backend == "h3-image":
        g.update({
            "2": node("UNETLoader", unet_name=os.getenv("SPRITE_REFINE_H3_MODEL", "minimax_h3_image_pruned_int8_convrot.safetensors"), weight_dtype="default"),
            "3": node("CLIPLoader", clip_name=os.getenv("SPRITE_REFINE_H3_CLIP", "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"), type="minimax", device="default"),
            "4": node("VAELoader", vae_name=os.getenv("SPRITE_REFINE_H3_VAE", "minimax_h3_image_vae_fp16.safetensors")),
        })
        prompt = "Edit <Picture 1>. " + settings.prompt
        images = {"images.image_1": ["1", 0]}
        if reference_name:
            g["10"] = node("LoadImage", image=reference_name)
            images["images.image_2"] = ["10", 0]
            prompt += " Use <Picture 2> for appearance only, not pose or layout."
        g["5"] = node("MiniMaxH3ImageConditioning", clip=["3",0], vae=["4",0], prompt=prompt, width=canvas.work_size[0], height=canvas.work_size[1], **images)
        g["6"] = node("ConditioningZeroOut", conditioning=["5",0])
        g["7"] = node("KSampler", model=["2",0], positive=["5",0], negative=["6",0], latent_image=["5",1], seed=settings.seed, steps=6, cfg=1.0, sampler_name="euler", scheduler="simple", denoise=1.0)
        g["8"] = node("VAEDecode", samples=["7",0], vae=["4",0])
    else:
        if reference_name:
            raise ValueError("reference image supported only by h3-image")
        g.update({
            "2": node("CheckpointLoaderSimple", ckpt_name=os.getenv("SPRITE_REFINE_SDXL_CHECKPOINT", "sd_xl_base_1.0.safetensors")),
            "3": node("CLIPTextEncode", clip=["2",1], text=settings.prompt),
            "4": node("CLIPTextEncode", clip=["2",1], text=NEGATIVE),
            "5": node("VAEEncode", pixels=["1",0], vae=["2",2]),
        })
        positive, negative = ["3",0], ["4",0]
        if settings.backend == "sdxl-canny":
            g["10"] = node("Canny", image=["1",0], low_threshold=0.15, high_threshold=0.35)
            g["11"] = node("ControlNetLoader", control_net_name=os.getenv("SPRITE_REFINE_CANNY_MODEL", "diffusion_pytorch_model.fp16.safetensors"))
            g["12"] = node("ControlNetApplyAdvanced", positive=positive, negative=negative, control_net=["11",0], image=["10",0], strength=settings.control_strength, start_percent=0.0, end_percent=1.0, vae=["2",2])
            positive, negative = ["12",0], ["12",1]
        g["7"] = node("KSampler", model=["2",0], positive=positive, negative=negative, latent_image=["5",0], seed=settings.seed, steps=settings.steps, cfg=5.0, sampler_name="dpmpp_2m", scheduler="karras", denoise=settings.denoise)
        g["8"] = node("VAEDecode", samples=["7",0], vae=["2",2])
    g["9"] = node("SaveImage", images=["8",0], filename_prefix="sprite-refine/result")
    return g


class ComfyClient:
    def __init__(self, url: str, timeout: float, transport=None):
        self.transport = transport
        self.url = url.rstrip("/")
        self.timeout = timeout

    def upload(self, client: httpx.Client, im: Image.Image, name: str) -> str:
        response = client.post(self.url + "/upload/image", files={"image": (name, png_bytes(im), "image/png")}, data={"type": "input", "subfolder": "sprite-refine", "overwrite": "false"})
        response.raise_for_status()
        record = response.json()
        return "/".join(x for x in (record.get("subfolder", ""), record["name"]) if x)

    def check_graph(self, client: httpx.Client, workflow: dict) -> None:
        # Use the actual running server's node registry: version differences
        # fail clearly rather than queueing a malformed graph.
        registry = client.get(self.url + "/object_info")
        registry.raise_for_status()
        infos = registry.json()
        for n in workflow.values():
            kind = n["class_type"]
            if kind not in infos:
                raise RefinementError(f"ComfyUI is missing node {kind}; check the installed version")
            inp = infos[kind].get("input", {})
            choices = {**inp.get("required", {}), **inp.get("optional", {})}
            for key, value in n["inputs"].items():
                if key in {"ckpt_name", "unet_name", "clip_name", "vae_name", "control_net_name"}:
                    spec = choices.get(key, [])
                    if spec and isinstance(spec[0], list) and value not in spec[0]:
                        raise RefinementError(f"Missing model {value!r} in {kind}; provision its ComfyUI bundle and restart")

    def render(self, prepared: Image.Image, settings: Settings, canvas: Canvas, job: Path, reference: Image.Image | None = None) -> Image.Image:
        deadline = time.monotonic() + self.timeout
        with httpx.Client(timeout=60.0, trust_env=False, transport=self.transport) as client:
            name = self.upload(client, prepared, job.name + ".png")
            refname = self.upload(client, flatten(reference), job.name + "-reference.png") if reference is not None else None
            workflow = graph(settings, name, canvas, refname)
            write_json(job / "workflow.json", workflow)
            self.check_graph(client, workflow)
            response = client.post(self.url + "/prompt", json={"prompt": workflow, "client_id": str(uuid.uuid4())})
            if response.is_error:
                raise RefinementError(f"ComfyUI rejected graph: {response.text[:4000]}")
            pid = response.json()["prompt_id"]
            write_json(job / "comfy-prompt.json", {"prompt_id": pid, "url": self.url})
            while time.monotonic() < deadline:
                history = client.get(self.url + "/history/" + pid)
                history.raise_for_status()
                record = history.json().get(pid)
                if record:
                    write_json(job / "comfy-history.json", record)
                    images = record.get("outputs", {}).get("9", {}).get("images", [])
                    if len(images) != 1:
                        raise RefinementError(f"Expected exactly one image; ComfyUI status: {record.get('status')}")
                    item = images[0]
                    response = client.get(self.url + "/view", params={k: item[k] for k in ("filename", "subfolder", "type")})
                    response.raise_for_status()
                    return load_png(response.content, require_alpha=False).convert("RGB")
                time.sleep(1.5)
            # Do not interrupt global ComfyUI queue: other clients may be using it.
            raise RefinementError(f"ComfyUI prompt {pid} timed out; it may still be running; inspect queue/history")


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def run_job(job: Path, source_bytes: bytes, settings: Settings, geometry_bytes: bytes | None = None, reference_bytes: bytes | None = None, client: ComfyClient | None = None) -> dict[str, Any]:
    settings.validate()
    if reference_bytes is not None and settings.backend != "h3-image":
        raise ValueError("reference image supported only by h3-image")
    source = load_png(source_bytes)
    manifest = validate_geometry(geometry_bytes, source.size) if geometry_bytes is not None else None
    reference = load_png(reference_bytes, require_alpha=False) if reference_bytes is not None else None
    prepared, canvas = prepare(source, settings)
    job.mkdir(parents=True, exist_ok=False)
    (job / "source.png").write_bytes(source_bytes)
    if geometry_bytes is not None:
        (job / "geometry.json").write_bytes(geometry_bytes)
    if reference_bytes is not None:
        (job / "reference.png").write_bytes(reference_bytes)
    prepared.save(job / "prepared.png")
    write_json(job / "request.json", {"settings": asdict(settings), "canvas": asdict(canvas), "source_sha256": sha256(source_bytes), "geometry_sha256": sha256(geometry_bytes) if geometry_bytes is not None else None, "reference_sha256": sha256(reference_bytes) if reference_bytes is not None else None})
    start = time.monotonic()
    try:
        if settings.backend == "identity":
            # True no-op control; avoid resampling and matte roundtrip.
            raw = prepared
            output, registered = source.copy(), flatten(source)
        else:
            if client is None:
                raise RefinementError("ComfyUI client is required")
            raw = client.render(prepared, settings, canvas, job, reference)
            raw.save(job / "raw.png")
            output, registered = restore(source, raw, canvas, settings.edge_preserve)
        raw.save(job / "raw.png")
        output.save(job / "refined.png")
        registered.save(job / "raw_registered.png")
        review(source, registered, output, manifest).save(job / "review.png")
        animation_preview(job / "animation-preview.gif", source, output, manifest)
        report = metrics(source, output, registered)
        report.update({"job_id": job.name, "backend": settings.backend, "elapsed_seconds": round(time.monotonic()-start, 3), "geometry_sha256": sha256((job / "geometry.json").read_bytes()) if geometry_bytes is not None else None, "geometry_byte_exact": (job / "geometry.json").read_bytes() == geometry_bytes if geometry_bytes is not None else None})
        if not report["size_preserved"] or not report["alpha_exact"] or report["geometry_byte_exact"] is False:
            raise RefinementError("Geometry preservation invariant failed")
        write_json(job / "metrics.json", report)
        write_json(job / "status.json", {"status": "complete"})
        return report
    except Exception as exc:
        write_json(job / "status.json", {"status": "failed", "error": str(exc)})
        raise


def bundle(job: Path) -> Path:
    target = job / "result.zip"
    tmp = job / ("bundle-" + uuid.uuid4().hex + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(job.iterdir()):
                if f.is_file() and f.suffix in (".png", ".json", ".gif"):
                    z.write(f, f.name)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target
