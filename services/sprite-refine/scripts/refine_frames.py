#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28,<1", "pillow>=10"]
# ///
"""Run an existing sprite-refine reference experiment on individual frames.

The anchor ZIP supplies the exact settings and reference, and its matching
source frame is reused. No server changes or production asset edits required.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import time
import zipfile

import httpx
from PIL import Image, ImageChops, ImageDraw


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(obj):
    return (json.dumps(obj, indent=2, sort_keys=True) + '\n').encode()


def png(im):
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    return buf.getvalue()


def image(data, mode='RGBA'):
    with Image.open(io.BytesIO(data)) as im:
        return im.convert(mode)


def same(a, b):
    return a.mode == b.mode and a.size == b.size and a.tobytes() == b.tobytes()


def flatten(im):
    return Image.alpha_composite(Image.new('RGBA', im.size, (128,128,128,255)), im.convert('RGBA')).convert('RGB')


def load_bundle(path):
    with zipfile.ZipFile(path) as z:
        files = {name: z.read(name) for name in ('request.json', 'source.png', 'geometry.json', 'reference.png', 'refined.png', 'raw_registered.png', 'status.json')}
    req = json.loads(files['request.json'])
    if json.loads(files['status.json']).get('status') != 'complete':
        raise ValueError(f'{path}: job not complete')
    for key, name in [('source_sha256','source.png'),('geometry_sha256','geometry.json'),('reference_sha256','reference.png')]:
        if req.get(key) != digest(files[name]):
            raise ValueError(f'{path}: incorrect {key}')
    src, refined = image(files['source.png']), image(files['refined.png'])
    raw = image(files['raw_registered.png'], 'RGB')
    if src.size != refined.size or raw.size != src.size or not same(src.getchannel('A'), refined.getchannel('A')):
        raise ValueError(f'{path}: output dimensions or alpha changed')
    return req, files, src, refined, raw


def single_meta(meta, cell):
    _, _, w, h = cell['rect_xywh']
    return dict(meta, canvas_size=[w,h], frame_count=1,
                cells=[dict(cell, index=0, rect_xywh=[0,0,w,h])])


def verify_job(path, settings, reference, src, geometry):
    req, files, actual_src, refined, raw = load_bundle(path)
    if req['settings'] != settings or files['reference.png'] != reference:
        raise ValueError(f'{path}: settings or reference mismatch')
    if not same(src, actual_src) or json.loads(files['geometry.json']) != geometry:
        raise ValueError(f'{path}: source or geometry mismatch')
    return refined, raw


def submit(client, url, settings, reference, src_bytes, geometry_bytes, dest, busy_timeout, poll):
    files = {'source': ('frame.png',src_bytes,'image/png'),
             'geometry': ('frame.json',geometry_bytes,'application/json'),
             'reference': ('reference.png',reference,'image/png')}
    deadline = time.monotonic() + busy_timeout
    while True:
        r = client.post(url + '/v1/refine', data={'settings':json.dumps(settings)}, files=files)
        if r.status_code != 409:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('Service still busy; rerun to resume completed frames')
        print(f'  busy; retrying in {poll:g}s', flush=True)
        time.sleep(min(poll, max(0,deadline-time.monotonic())))
    if r.is_error:
        raise RuntimeError(f'Job failed ({r.status_code}): {r.text}')
    bundle = r.json()['bundle']
    if not bundle.startswith('/v1/jobs/') or not bundle.endswith('/bundle'):
        raise ValueError(f'Unexpected bundle endpoint: {bundle}')
    tmp = dest.with_suffix('.zip.tmp')
    try:
        with client.stream('GET',url+bundle) as res:
            res.raise_for_status()
            with tmp.open('wb') as f:
                for chunk in res.iter_bytes():
                    f.write(chunk)
        verify_job(tmp,settings,reference,image(src_bytes),json.loads(geometry_bytes))
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def previews(out, source, cells, results):
    # The reassembled sheets retain original cell positions. Unprocessed
    # cells are transparent (gray in raw sheet), never silently original art.
    assembled = Image.new('RGBA',source.size)
    raw_sheet = Image.new('RGB',source.size,(128,128,128))
    tiles=[]; durations=[]
    for i,cell in enumerate(cells):
        if i not in results:
            continue
        x,y,w,h = cell['rect_xywh']
        src=source.crop((x,y,x+w,y+h)); refined,raw=results[i]
        assembled.paste(refined,(x,y)); raw_sheet.paste(raw,(x,y))
        tile=Image.new('RGB',(3*w,h+30),(38,41,46))
        for j,(label,im) in enumerate([('SOURCE',flatten(src)),('RAW REGISTERED',raw),('ALPHA LOCKED',flatten(refined))]):
            tile.paste(im,(j*w,30)); ImageDraw.Draw(tile).text((j*w+5,8),f'{i:02d} {label}',fill='white')
        tiles.append(tile); durations.append(cell['duration_ms'])
    if not tiles:
        return
    assembled.save(out/'refined-sheet.png'); raw_sheet.save(out/'raw-registered-sheet.png')
    # Two pose comparisons across for readability (one if very wide).
    tw=max(t.width for t in tiles); th=max(t.height for t in tiles)
    cols=2 if tw<=1000 and len(tiles)>1 else 1
    contact=Image.new('RGB',(tw*cols,th*((len(tiles)+cols-1)//cols)),(38,41,46))
    for j,t in enumerate(tiles): contact.paste(t,((j%cols)*tw,(j//cols)*th))
    contact.save(out/'comparison.png')
    complete=len(results)==len(cells)
    if complete and len({t.size for t in tiles})==1:
        tiles[0].save(out/'animation-preview.gif',save_all=True,append_images=tiles[1:],duration=durations,loop=0,disposal=2)
    else:
        (out/'animation-preview.gif').unlink(missing_ok=True)
    (out/'progress.json').write_bytes(json_bytes({'completed_indices':sorted(results),'total_frames':len(cells),'complete':complete}))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('--geometry',type=Path,required=True)
    p.add_argument('--anchor',type=Path,required=True,help='Successful single-frame H3 result ZIP')
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--frames',help='Comma-separated zero-based cell indices; default all')
    p.add_argument('--url',default='http://127.0.0.1:8189')
    p.add_argument('--timeout',type=float,default=3900)
    p.add_argument('--busy-timeout',type=float,default=7200)
    p.add_argument('--poll',type=float,default=20)
    args=p.parse_args()
    if args.timeout<=0 or args.busy_timeout<0 or args.poll<=0: p.error('Invalid timeout or poll')
    source_bytes=args.source.read_bytes(); geometry_bytes=args.geometry.read_bytes()
    source=image(source_bytes); meta=json.loads(geometry_bytes); cells=meta['cells']
    if meta.get('schema')!='sprite-refine.fixture.v1' or meta.get('kind')!='animation' or meta['canvas_size']!=list(source.size) or meta.get('frame_count')!=len(cells) or not cells:
        raise ValueError('Expected matching sprite-refine animation fixture')
    source_frames=[]; geometry_frames=[]
    for i,cell in enumerate(cells):
        x,y,w,h=cell['rect_xywh']
        if not (0<=x<x+w<=source.width and 0<=y<y+h<=source.height): raise ValueError(f'Frame {i}: invalid rectangle')
        crop=source.crop((x,y,x+w,y+h)); source_frames.append(crop); geometry_frames.append(single_meta(meta,cell))
    indices=sorted(set(map(int,args.frames.split(',')))) if args.frames else list(range(len(cells)))
    if not indices or min(indices)<0 or max(indices)>=len(cells): p.error('Invalid --frames indices')
    req, files, anchor_src, _, _=load_bundle(args.anchor)
    settings=req['settings']; reference=files['reference.png']
    if settings.get('backend')!='h3-image': raise ValueError('Expected reference-guided H3 anchor')
    anchor_meta=json.loads(files['geometry.json'])
    matches=[i for i,crop in enumerate(source_frames) if same(crop,anchor_src) and geometry_frames[i]==anchor_meta]
    if len(matches)!=1: raise ValueError(f'Expected one exact anchor match, found {matches}; use the original source sheet and geometry')
    anchor_index=matches[0]
    out=args.out; out.mkdir(parents=True,exist_ok=True); jobs=out/'jobs'; jobs.mkdir(exist_ok=True)
    experiment={'source_sha256':digest(source_bytes),'geometry_sha256':digest(geometry_bytes),'reference_sha256':digest(reference),'anchor_sha256':digest(args.anchor.read_bytes()),'anchor_index':anchor_index,'settings':settings}
    plan=out/'experiment.json'
    if plan.exists() and json.loads(plan.read_bytes())!=experiment: raise ValueError('Experiment differs from existing output directory; choose a new --out')
    plan.write_bytes(json_bytes(experiment)); (out/'geometry.json').write_bytes(geometry_bytes)
    print(f'Anchor = frame {anchor_index}; selected {indices}; output {out}',flush=True)
    results={}
    # Reuse anchor and previous successful jobs, even if not in current subset.
    for i in range(len(cells)):
        dest=jobs/f'{i:03d}.zip'
        if i==anchor_index and not dest.exists():
            tmp=dest.with_suffix('.zip.tmp'); tmp.write_bytes(args.anchor.read_bytes()); tmp.replace(dest)
        if dest.exists():
            results[i]=verify_job(dest,settings,reference,source_frames[i],geometry_frames[i]); print(f'Frame {i}: cached',flush=True)
    previews(out,source,cells,results)
    with httpx.Client(timeout=args.timeout,trust_env=False) as client:
        for i in indices:
            if i in results: continue
            dest=jobs/f'{i:03d}.zip'
            print(f'Frame {i}: submitting {settings["backend"]}',flush=True)
            submit(client,args.url.rstrip('/'),settings,reference,png(source_frames[i]),json_bytes(geometry_frames[i]),dest,args.busy_timeout,args.poll)
            results[i]=verify_job(dest,settings,reference,source_frames[i],geometry_frames[i]); previews(out,source,cells,results)
    print(f'Completed {len(results)}/{len(cells)}; see {out / "comparison.png"}',flush=True)


if __name__=='__main__': main()
