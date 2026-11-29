#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28,<1", "resvg-py>=0.3"]
# ///
"""Submit a local PNG or trusted self-contained SVG, then download the job bundle."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

import httpx


def source_png(path: Path) -> bytes:
    if path.suffix.lower() == ".svg":
        # Match Ambition's SVG rasterizer. Rasterize locally, not in the server;
        # callers must use trusted, self-contained SVG and matching pixel geometry.
        import resvg_py
        return bytes(resvg_py.svg_to_bytes(svg_string=path.read_text(), skip_system_fonts=True))
    if path.suffix.lower() != ".png":
        raise ValueError("Expected a PNG or self-contained SVG")
    return path.read_bytes()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--geometry", type=Path, help="JSON sidecar in source pixel coordinates")
    p.add_argument("--reference", type=Path, help="PNG/SVG style reference, H3 only")
    p.add_argument("--backend", choices=["identity", "sdxl-img2img", "sdxl-canny", "h3-image"], default="sdxl-canny")
    p.add_argument("--prompt", help="Override the built-in appearance-only prompt")
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--denoise", type=float, default=.30)
    p.add_argument("--control-strength", type=float, default=.85)
    p.add_argument("--steps", type=int, default=24)
    p.add_argument("--work-size", type=int, default=0, help="Longest side in model space, 0=backend default")
    p.add_argument("--allow-edge-color-changes", action="store_true")
    p.add_argument("--url", default="http://127.0.0.1:8189")
    p.add_argument("--timeout", type=float, default=3900)
    p.add_argument("--out", type=Path, required=True, help="Destination zip (not unpacked automatically)")
    args = p.parse_args()
    if args.out.exists():
        p.error(f"Refusing to overwrite {args.out}")
    settings = {k: getattr(args,k) for k in ("backend","seed","denoise","control_strength","steps","work_size")}
    settings["edge_preserve"] = not args.allow_edge_color_changes
    if args.prompt:
        settings["prompt"] = args.prompt
    files = {"source": (args.source.stem + ".png", source_png(args.source), "image/png")}
    if args.geometry:
        files["geometry"] = (args.geometry.name, args.geometry.read_bytes(), "application/json")
    if args.reference:
        files["reference"] = (args.reference.stem + ".png", source_png(args.reference), "image/png")
    base = args.url.rstrip("/")
    with httpx.Client(timeout=args.timeout, trust_env=False) as client:
        print(f"Submitting {args.backend} job to {base}", flush=True)
        result = client.post(base + "/v1/refine", data={"settings": json.dumps(settings)}, files=files)
        if result.is_error:
            print(result.text, file=sys.stderr)
            result.raise_for_status()
        report = result.json()
        print(json.dumps(report, indent=2))
        # The service returns only this local relative endpoint.
        bundle_path = report["bundle"]
        if not bundle_path.startswith("/v1/jobs/"):
            raise RuntimeError("Unexpected bundle path")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        temp = args.out.with_suffix(args.out.suffix + ".tmp")
        try:
            with client.stream("GET", base + bundle_path) as response:
                response.raise_for_status()
                with temp.open("wb") as f:
                    for chunk in response.iter_bytes():
                        f.write(chunk)
            temp.replace(args.out)
        finally:
            temp.unlink(missing_ok=True)
    print(f"Saved {args.out}")


if __name__ == "__main__":
    main()
