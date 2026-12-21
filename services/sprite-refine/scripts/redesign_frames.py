#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28,<1", "pillow>=10", "numpy>=1.26", "opencv-python>=4.8"]
# ///
"""Redesign every authored animation cell independently with one appearance reference.

Install alongside explore_sprite_design.py. Outputs are experimental artwork,
not a fitted rig, collision metadata, or temporally conditioned animation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw
import explore_sprite_design as design


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n')


def make_reference(path):
    """Crop transparent reference art, with gray margins rather than black."""
    with Image.open(path) as im:
        rgba = im.convert('RGBA')
    bbox = rgba.getchannel('A').point(lambda a: 255 if a >= 32 else 0).getbbox()
    if bbox is None:
        raise ValueError('Empty appearance reference')
    art = rgba.crop(bbox)
    margin = max(8, round(max(art.size) * .12))
    canvas = Image.new('RGBA', (art.width+2*margin, art.height+2*margin), (128,128,128,255))
    canvas.alpha_composite(art, (margin, margin))
    canvas.thumbnail((1024,1024), Image.Resampling.LANCZOS)
    return design.png(canvas.convert('RGB'))


def frame_inputs(source, meta):
    if (meta.get('schema') != 'sprite-refine.fixture.v1' or meta.get('kind') != 'animation'
            or meta.get('canvas_size') != list(source.size)
            or meta.get('frame_count') != len(meta.get('cells', [])) or not meta['cells']):
        raise ValueError('Expected a matching sprite-refine animation fixture')
    frames = []
    for i, cell in enumerate(meta['cells']):
        x,y,w,h = cell['rect_xywh']
        if not (0 <= x < x+w <= source.width and 0 <= y < y+h <= source.height):
            raise ValueError(f'Invalid rectangle for frame {i}')
        if cell.get('index', i) != i or cell['duration_ms'] <= 0:
            raise ValueError(f'Invalid index or duration for frame {i}')
        frame = source.crop((x,y,x+w,y+h))
        sm = {k:meta[k] for k in ('schema','kind','character','variant','animation','ambition_revision') if k in meta}
        sm.update(canvas_size=[w,h],frame_count=1,
                  cells=[dict(cell,index=0,rect_xywh=[0,0,w,h])])
        frames.append((frame,sm))
    if len({im.size for im,_ in frames}) != 1:
        raise ValueError('Sequence requires uniform source cell dimensions; use a common crop first')
    return frames


def expected_job(anchor_settings, source, geometry, reference, args):
    padded, meta, _ = design.pad_input(source, geometry, args.padding)
    settings = dict(anchor_settings, backend='h3-image',
                    seed=args.seed if args.seed is not None else anchor_settings['seed'],
                    work_size=args.work_size or anchor_settings['work_size'],
                    prompt=design.PROMPTS['redesign'] + ' Specific art direction: '+args.direction+'.' + design.SUFFIX)
    return settings, design.png(padded), (json.dumps(meta,indent=2)+'\n').encode(), reference


def verify(job, expected):
    req, files = design.load_job(job)
    settings, src, geo, ref = expected
    if req['settings'] != settings or files['source.png'] != src or files['geometry.json'] != geo or files['reference.png'] != ref:
        raise ValueError(f'{job}: cached job does not match experiment; use a new --out')
    return req, files


def assemble(out, results, durations, n, columns):
    if not results:
        return
    # Same canvas mapping for every frame: no per-frame bbox normalization.
    # This exposes model-induced translation, scale changes, and flickering.
    size = next(iter(results.values()))[1].size
    w,h = size
    if any(im.size != size for _,im in results.values()):
        raise ValueError('Inconsistent model canvases; cannot assemble on a common scale')
    cols = min(columns,n); rows = (n+cols-1)//cols
    atlas = Image.new('RGBA',(cols*w,rows*h))
    # Bounded review tiles; keep individual full-resolution candidates on disk.
    factor=min(1., 320/max(w,h)); tw,th=max(1,round(w*factor)),max(1,round(h*factor))
    preview_cols=min(2,n); preview_rows=(n+preview_cols-1)//preview_cols
    comparison=Image.new('RGB',(2*tw*preview_cols,(th+26)*preview_rows),(35,38,42))
    dr=ImageDraw.Draw(comparison)
    gifs=[]; complete=len(results)==n
    for i,(src,im) in sorted(results.items()):
        atlas.paste(im,((i%cols)*w,(i//cols)*h))
        x=(i%preview_cols)*2*tw; y=(i//preview_cols)*(th+26)
        for j,(label,picture) in enumerate((('SOURCE',src),('REDESIGN',design.flatten(im)))):
            comparison.paste(picture.resize((tw,th),Image.Resampling.LANCZOS),(x+j*tw,y+26))
            dr.text((x+j*tw+5,y+6),f'{i:02d} {label}',fill='white')
        if complete:
            gifs.append(design.flatten(im).resize((tw,th),Image.Resampling.LANCZOS))
    atlas.save(out/'redesigned-sheet.png')
    comparison.save(out/'comparison.png')
    if complete:
        gifs[0].save(out/'animation-preview.gif',save_all=True,append_images=gifs[1:],duration=durations,loop=0,disposal=2)
    else:
        (out/'animation-preview.gif').unlink(missing_ok=True)
    write_json(out/'progress.json',{'completed_indices':sorted(results),'total_frames':n,'complete':complete,
                                   'cell_size':list(size),'columns':cols,'rows':rows,
                                   'note':'Unapproved artwork; common padded canvas, authored timing only; no alpha lock or fitted geometry.'})


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path); p.add_argument('--geometry',type=Path,required=True)
    p.add_argument('--anchor',type=Path,required=True,help='Prior H3 job ZIP, used for settings only')
    p.add_argument('--reference',type=Path,required=True,help='Preferred redesigned full-body appearance image (RGBA recommended)')
    p.add_argument('--out',type=Path,required=True); p.add_argument('--frames',help='Comma-separated zero-based indices; default all')
    p.add_argument('--direction',default='Keep the same character design and costume in every frame. Preserve the general gait phase, direction, limb ordering and weapon shown in Picture 1, but improve anatomy and posing freely. Do not copy the pose of Picture 2.')
    p.add_argument('--padding',type=float,default=1.45); p.add_argument('--work-size',type=int,default=1536); p.add_argument('--seed',type=int,default=11)
    p.add_argument('--url',default='http://127.0.0.1:8189'); p.add_argument('--timeout',type=float,default=3900); p.add_argument('--busy-timeout',type=float,default=7200)
    p.add_argument('--columns',type=int,default=4); p.add_argument('--assemble-only',action='store_true',help='Review cached jobs without GPU requests')
    args=p.parse_args(argv)
    if not 1<=args.padding<=3 or not 256<=args.work_size<=4096 or args.columns<1 or args.timeout<=0 or args.busy_timeout<0 or not args.direction.strip():
        p.error('Invalid padding, work size, columns, timeout, or direction')
    raw_source=args.source.read_bytes(); raw_geo=args.geometry.read_bytes()
    source=design.read_image(raw_source,'RGBA'); meta=json.loads(raw_geo)
    frames=frame_inputs(source,meta); n=len(frames)
    chosen=sorted(set(map(int,args.frames.split(',')))) if args.frames else list(range(n))
    if not chosen or min(chosen)<0 or max(chosen)>=n:
        p.error('Invalid --frames')
    req,_=design.load_job(args.anchor)
    if req['settings'].get('backend')!='h3-image':
        raise ValueError('Expected H3 anchor')
    ref=make_reference(args.reference)
    out=args.out; out.mkdir(parents=True,exist_ok=True)
    plan={'schema':'sprite-design.sequence.v1','source_sha256':digest(raw_source),'geometry_sha256':digest(raw_geo),
          'anchor_sha256':digest(args.anchor.read_bytes()),'reference_sha256':digest(ref),
          'direction':args.direction,'padding':args.padding,'work_size':args.work_size,'seed':args.seed}
    pf=out/'experiment.json'
    if pf.exists() and json.loads(pf.read_text())!=plan:
        raise ValueError('Output directory contains a different experiment; use a new --out')
    write_json(pf,plan); reference=out/'appearance-reference.png'; reference.write_bytes(ref)
    (out/'source-geometry.json').write_bytes(raw_geo)
    results={}; durations=[int(c['duration_ms']) for c in meta['cells']]
    for i,(frame,geo) in enumerate(frames):
        d=out/'frames'/f'{i:03d}'; job=d/'job.zip'
        expected=expected_job(req['settings'],frame,geo,ref,args)
        if job.exists():
            verify(job,expected)
            if not (d/'recovery'/'candidate-native-scale.png').exists():
                design.recover(job,d/'recovery')
        elif i in chosen and not args.assemble_only:
            d.mkdir(parents=True,exist_ok=True)
            sp=d/'input.png'; gp=d/'input.json'; sp.write_bytes(design.png(frame)); gp.write_text(json.dumps(geo, indent=2)+'\n')
            print(f'Frame {i:02d}/{n-1:02d}: redesign',flush=True)
            design.generate(SimpleNamespace(anchor=args.anchor,source=sp,geometry=gp,reference=reference,out=d,
                mode='redesign',direction=args.direction,padding=args.padding,seed=args.seed,work_size=args.work_size,
                url=args.url,timeout=args.timeout,busy_timeout=args.busy_timeout,detect_pose=False,matte_low=None,matte_high=None))
        if job.exists():
            _,files=verify(job,expected)
            src=design.read_image(files['prepared.png'],'RGB')
            with Image.open(d/'recovery'/'candidate-native-scale.png') as im: candidate=im.convert('RGBA')
            results[i]=(src,candidate)
            print(f'Frame {i:02d}: ready',flush=True)
            assemble(out,results,durations,n,args.columns)
    print(f'Completed {len(results)}/{n} frames; output: {out}',flush=True)


if __name__=='__main__': main()
