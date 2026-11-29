"""Loopback-only by default. A single synchronous experimental job at a time."""
from __future__ import annotations
import json
import os
from pathlib import Path
import threading
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
import httpx
from sprite_refine import BACKENDS, MAX_BYTES, ComfyClient, Settings, bundle, run_job

app = FastAPI(title="Sprite Refinement", version="0.1.0")
ROOT = Path(os.getenv("SPRITE_REFINE_JOBS", "/jobs"))
COMFY = ComfyClient(os.getenv("SPRITE_REFINE_COMFY_URL", "http://127.0.0.1:8188"), float(os.getenv("SPRITE_REFINE_TIMEOUT", "3600")))
LOCK = threading.Lock()


def read_upload(file: UploadFile | None, limit: int = MAX_BYTES) -> bytes | None:
    if file is None:
        return None
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, "Upload too large")
    return data


@app.get("/health")
def health():
    return {"status": "ok", "backends": BACKENDS, "busy": LOCK.locked()}


@app.get("/v1/backend-health")
def backend_health():
    try:
        response = httpx.get(COMFY.url + "/system_stats", timeout=5, trust_env=False)
        response.raise_for_status()
        return {"comfyui": "reachable", "url": COMFY.url}
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"ComfyUI unavailable: {exc}") from exc


@app.post("/v1/refine")
def refine(source: UploadFile = File(...), settings: str = Form("{}"), geometry: UploadFile | None = File(None), reference: UploadFile | None = File(None)):
    if not LOCK.acquire(blocking=False):
        raise HTTPException(409, "One job is already running; retry after it finishes")
    job = ROOT / uuid.uuid4().hex
    try:
        cfg = Settings(**json.loads(settings))
        source_bytes = read_upload(source)
        assert source_bytes is not None
        report = run_job(job, source_bytes, cfg, read_upload(geometry, 8*1024**2), read_upload(reference), COMFY)
        return {"job_id": job.name, "metrics": report, "bundle": f"/v1/jobs/{job.name}/bundle"}
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        if job.exists():
            raise HTTPException(502, {"job_id": job.name, "error": str(exc)}) from exc
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, {"job_id": job.name, "error": str(exc)}) from exc
    finally:
        LOCK.release()


@app.get("/v1/jobs/{job_id}/bundle")
def get_bundle(job_id: str):
    try:
        if uuid.UUID(hex=job_id).hex != job_id:
            raise ValueError("invalid id")
    except ValueError:
        raise HTTPException(404, "Unknown job")
    job = ROOT / job_id
    if not (job / "status.json").is_file():
        raise HTTPException(404, "Unknown or unfinished job")
    return FileResponse(bundle(job), filename=f"sprite-refine-{job_id}.zip", media_type="application/zip")
