#!/usr/bin/env python3
"""Render actual Ambition goblin frames and canonical components with landmarks.

Run with the Ambition sprite renderer's Python environment; no local-ai or
model dependencies required. This is an experimental sheet, not a published
runtime atlas. Do not regenerate gameplay geometry from the refined pixels.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import subprocess
import sys

from PIL import Image


def dump(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def revision(root):
    try:
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        # Source exports need not contain .git; the archive metadata does.
        archive_info = root / "GIT_WELL_ARCHIVE_INFO.txt"
        return archive_info.read_text().strip() if archive_info.is_file() else "unknown"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ambition", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--clip", choices=["idle", "run", "walk", "jump", "dash", "slash"], default="run")
    p.add_argument("--frame-size", type=int, default=256)
    p.add_argument("--parts", action="store_true", help="Also export canonical native goblin components")
    args = p.parse_args()
    if not 128 <= args.frame_size <= 512:
        p.error("frame-size must be 128..512")
    root = args.ambition.resolve()
    renderer = root / "tools/ambition_sprite2d_renderer"
    sys.path.insert(0, str(renderer))
    from ambition_sprite2d_renderer.registry import CharacterJob
    from ambition_sprite2d_renderer.targets.characters.goblin_side import SideGoblinGenerator
    from ambition_sprite2d_renderer.targets.characters import _goblin_look as LOOK, _goblin_direction as DIR

    job = CharacterJob.load(renderer / "ambition_sprite2d_renderer/configs/goblin.yaml")
    gen = SideGoblinGenerator()
    spec = gen.sample_spec(job)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    n = gen.animations()[args.clip]["frames"]
    duration = gen.animations()[args.clip]["duration_ms"]
    size = (args.frame_size, args.frame_size)
    cols = min(4, n)
    rows = math.ceil(n / cols)
    canvas = Image.new("RGBA", (cols*size[0], rows*size[1]))
    S = size[0] / (128.0 * LOOK.LOOKS[spec.look]["canvas"])
    cells = []
    for i in range(n):
        frame = gen.render_animation_frame(spec, args.clip, i, n, size, supersample=job.render.supersample)
        pose = gen.pose_for_animation(args.clip, i, n)
        layout = gen._layout(spec, pose, S)
        x, y = i % cols * size[0], i // cols * size[1]
        canvas.paste(frame, (x, y))
        points = {k: layout[k] for k in ("root", "body", "head", "neck_base", "pelvis")}
        for side in ("near", "far"):
            for key, point in zip(("shoulder", "elbow", "hand"), layout[side+"_arm"]):
                points[side+"_"+key] = point
            for key, point in zip(("hip", "knee", "ankle"), layout[side+"_leg"][:3]):
                points[side+"_"+key] = point
        cells.append({"name": f"{args.clip}:{i}", "index": i, "rect_xywh": [x,y,*size], "duration_ms": duration,
                      "landmarks": points, "layout": layout, "pose": asdict(pose),
                      "alpha_bbox_xyxy": frame.getchannel("A").getbbox(), "feet_origin": gen._figure(spec,S)[1]})
    stem = f"goblin-{args.clip}"
    canvas.save(out / f"{stem}.png")
    shared = {"schema": "sprite-refine.fixture.v1", "ambition_revision": revision(root), "character": "goblin", "spec": asdict(spec),
              "coordinate_convention": "pixel coordinates, +x right, +y down; landmarks relative to each cell, rect_xywh relative to sheet"}
    manifest = {**shared, "kind": "animation", "canvas_size": list(canvas.size), "animation": args.clip,
                "frame_count": n, "cells": cells, "authored_attack_hitbox": gen.attack_hitboxes(size).get(args.clip),
                "note": "Experimental untrimmed render, not published game collision data. Preserve existing production metadata separately."}
    dump(out / f"{stem}.json", manifest)
    print(f"{stem}: {n} frames, {canvas.size}")

    if args.parts:
        # Native reusable painter rasters, not independently drawn substitutes.
        # The sheet is a review fixture, not the packed runtime flipbook atlas.
        painter = LOOK.Painter(spec.look, eye_inset=spec.eye_inset, eye_socket_darkness=spec.eye_socket_darkness)
        scale = 3.0
        limb = painter.L["limb"]
        skin, shade = DIR.limb_tones(painter.pal, True, 0.0)
        def segment(length, r0, r1, kind):
            ink, fill = painter.segment(scale, length, r0*limb, r1*limb, skin, shade, kind=kind)
            if ink[0].size != fill[0].size or ink[1] != fill[1]:
                raise RuntimeError("Segment layers no longer share native pivot/canvas")
            return Image.alpha_composite(ink[0], fill[0]), ink[1]
        pieces = [
            ("head", painter.head(scale, False, 0., False, 0.)),
            ("torso", painter.torso(scale, yaw=0.0)),
            ("far_ear", painter.far_ear(scale)),
            ("weapon", painter.weapon(scale, spec.held_item.lower())),
            ("upper_arm", segment(spec.arm_upper, 2.3, 1.7, "upper_arm")),
            ("forearm", segment(spec.arm_lower, 1.7, 1.5, "forearm")),
            ("near_hand", painter.hand(scale, True)),
            ("far_hand", painter.hand(scale, False)),
            ("thigh", segment(spec.leg_upper, 2.7, 1.9, "thigh")),
            ("shin", segment(spec.leg_lower, 1.9, 1.6, "shin")),
            ("near_foot", painter.foot(scale, True)),
            ("far_foot", painter.foot(scale, False)),
        ]
        cell_size = 256
        part_sheet = Image.new("RGBA", (4*cell_size, 3*cell_size))
        part_cells = []
        for i, (name, (image, pivot)) in enumerate(pieces):
            bbox = image.getchannel("A").getbbox()
            trimmed = image.crop(bbox)
            if max(trimmed.size) > cell_size-16:
                raise RuntimeError(f"{name} does not fit fixture cell")
            offset = [(cell_size-d)//2 for d in trimmed.size]
            x, y = (i%4)*cell_size, (i//4)*cell_size
            part_sheet.paste(trimmed, (x+offset[0], y+offset[1]))
            adjusted_pivot = [pivot[0]-bbox[0]+offset[0], pivot[1]-bbox[1]+offset[1]]
            part_cells.append({"name": name, "index": i, "rect_xywh": [x,y,cell_size,cell_size],
                               "landmarks": {"pivot": adjusted_pivot}, "native_pivot": pivot,
                               "native_size": image.size, "native_crop_xyxy": bbox, "cell_offset": offset})
        part_sheet.save(out / "goblin-parts.png")
        dump(out / "goblin-parts.json", {**shared, "kind": "canonical_parts", "canvas_size": list(part_sheet.size),
                                       "cells": part_cells, "note": "Native painter components, trimmed and placed without rescaling; not a runtime atlas."})
        print(f"goblin-parts: {len(part_cells)} components, {part_sheet.size}")


if __name__ == "__main__":
    main()
