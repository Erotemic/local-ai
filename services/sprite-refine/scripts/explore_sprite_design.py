#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28,<1", "pillow>=10", "numpy>=1.26", "opencv-python>=4.8"]
# ///
"""Experimental free-form sprite redesign and geometry recovery.

Uses existing sprite-refine H3 API; the locked output is NOT the result.
Recover a candidate matte and landmark proposals from full-resolution raw.png.
Never writes production geometry or declares proposed joints authoritative.
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
from pathlib import Path
import time
import zipfile

import cv2
import httpx
import numpy as np
from PIL import Image, ImageDraw


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + '\n')


def read_image(data, mode):
    with Image.open(io.BytesIO(data)) as im:
        return im.convert(mode)


def png(im):
    b = io.BytesIO(); im.save(b, 'PNG'); return b.getvalue()


def load_job(path):
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        req = json.loads(z.read('request.json'))
        if json.loads(z.read('status.json')).get('status') != 'complete':
            raise ValueError('Job not complete')
        files = {k: z.read(k) for k in ('source.png','prepared.png','raw.png','geometry.json','reference.png') if k in names}
    for k, name in [('source_sha256','source.png'), ('geometry_sha256','geometry.json'), ('reference_sha256','reference.png')]:
        if name in files and req.get(k) != hashlib.sha256(files[name]).hexdigest():
            raise ValueError(f'Job hash mismatch: {name}')
    return req, files


def single_geometry(data, size):
    obj = json.loads(data)
    if obj.get('canvas_size') != list(size) or len(obj.get('cells', [])) != 1 or obj['cells'][0]['rect_xywh'] != [0,0,*size]:
        raise ValueError('Expected a single full-canvas frame with matching geometry; extract the frame first')
    return obj


def pad_input(im, meta, factor):
    from math import ceil
    w,h = im.size
    W,H = ceil(w*factor),ceil(h*factor)
    x,y = (W-w)//2,(H-h)//2
    out = Image.new('RGBA',(W,H)); out.paste(im,(x,y))
    # Create a temporary experimental sidecar; don't copy stale native crop,
    # collision data or arbitrary coordinate-bearing fields into the new canvas.
    cell = meta['cells'][0]
    points = {k:[float(p[0])+x,float(p[1])+y] for k,p in cell.get('landmarks',{}).items()}
    new = {'schema':'sprite-refine.fixture.v1','kind':'animation','canvas_size':[W,H], 'frame_count':1,
           'coordinate_convention':'pixel coordinates, +x right, +y down; landmarks relative to padded cell',
           'note':'Temporary padded source; authored landmarks only, not generated geometry.',
           'cells':[{'name':cell.get('name','source'),'index':0,'rect_xywh':[0,0,W,H],
                     'duration_ms':cell.get('duration_ms',100),'landmarks':points}]}
    for k in ('character','variant','animation','ambition_revision'):
        if k in meta: new[k] = meta[k]
    if 'view' in cell: new['cells'][0]['view'] = cell['view']
    return out,new,[x,y]


PROMPTS = {
    'redesign': 'Redesign the single full-body game sprite in Picture 1 into polished hand-inked 2D action-game art, using the character identity, costume, palette and illustration quality of Picture 2. Improve anatomy, facial structure, hand shape, silhouette, clothing construction, folds, and overall visual appeal. You MAY adjust limb positions, body proportions, hair shape, and clothing contours to make the pose natural and expressive. Preserve the character identity, general action and viewing direction, NOT the exact pixel outline or exact joint positions.',
    'repose': 'Draw a new full-body action-game sprite of the same character. Picture 1 is a starting pose only; do not trace it. Use the appearance, costume and polished linework of Picture 2. Change the stance, body orientation and limb positions as necessary for the requested action. Use clear, expressive, anatomically coherent posing and readable silhouette.',
}
SUFFIX = ' Output exactly one complete character, centered on a uniform flat RGB (128,128,128) gray background. Leave generous empty margins around all extremities. No ground, cast shadows, text, panels, props unrelated to the character, scenery, borders, or extra characters.'


def generate(args):
    req, files = load_job(args.anchor)
    if (args.source is None) != (args.geometry is None):
        raise ValueError('--source and --geometry must be supplied together')
    if args.source:
        source_data, geometry_data = args.source.read_bytes(), args.geometry.read_bytes()
    else:
        source_data, geometry_data = files['source.png'], files['geometry.json']
    source = read_image(source_data,'RGBA')
    meta = single_geometry(geometry_data, source.size)
    source, meta_pad, offset = pad_input(source,meta,args.padding)
    reference = png(Image.open(args.reference).convert('RGB')) if args.reference else files.get('reference.png')
    if not reference: raise ValueError('No reference in anchor; provide --reference')
    args.out.mkdir(parents=True,exist_ok=True)
    dest = args.out/'job.zip'
    if dest.exists(): raise FileExistsError(f'{dest} exists; use recover or choose a new output directory')
    settings = dict(req['settings'],backend='h3-image',seed=args.seed if args.seed is not None else req['settings']['seed'],
                    work_size=args.work_size or req['settings']['work_size'],
                    prompt=PROMPTS[args.mode] + (' Specific art direction: '+args.direction+'.' if args.direction else '') + SUFFIX)
    src_bytes=png(source); geo_bytes=(json.dumps(meta_pad,indent=2)+'\n').encode()
    (args.out/'original-source.png').write_bytes(source_data)
    (args.out/'original-geometry.json').write_bytes(geometry_data)
    dump(args.out/'experiment.json',{'mode':args.mode,'anchor':str(args.anchor),'settings':settings,'source_padding_offset_xy':offset,
                                    'source_size':list(meta['canvas_size']),'padded_size':list(source.size)})
    payload={'source':('source.png',src_bytes,'image/png'),'geometry':('geometry.json',geo_bytes,'application/json'),
             'reference':('reference.png',reference,'image/png')}
    deadline=time.monotonic()+args.busy_timeout
    base=args.url.rstrip('/')
    with httpx.Client(timeout=args.timeout,trust_env=False) as client:
        while True:
            print('Submitting free-form H3 experiment',flush=True)
            r=client.post(base+'/v1/refine',data={'settings':json.dumps(settings)},files=payload)
            if r.status_code!=409: break
            if time.monotonic()>=deadline: raise RuntimeError('Service still busy; no new job accepted')
            print('Service busy; retrying in 15s',flush=True); time.sleep(15)
        if r.is_error: raise RuntimeError(f'Job failed ({r.status_code}): {r.text}')
        path=r.json()['bundle']
        if not path.startswith('/v1/jobs/') or not path.endswith('/bundle'): raise ValueError('Unexpected bundle endpoint')
        tmp=dest.with_suffix('.zip.tmp')
        try:
            with client.stream('GET',base+path) as response:
                response.raise_for_status()
                with tmp.open('wb') as f:
                    for chunk in response.iter_bytes(): f.write(chunk)
            actual,actual_files=load_job(tmp)
            if actual['settings']!=settings or actual_files['source.png']!=src_bytes or actual_files['geometry.json']!=geo_bytes or actual_files['reference.png']!=reference:
                raise ValueError('Returned job does not match request')
            tmp.replace(dest)
        finally: tmp.unlink(missing_ok=True)
    recover(dest,args.out/'recovery',args.detect_pose,args.matte_low,args.matte_high)


def matte(raw, low=None, high=None):
    """Heuristic flat-matte key; estimates transparency without source alpha."""
    arr=np.asarray(raw,dtype=np.float32)
    border=np.concatenate([arr[0],arr[-1],arr[:,0],arr[:,-1]])
    bg=np.median(border,axis=0)
    d=np.max(np.abs(arr-bg),axis=2)
    noise=float(np.percentile(np.max(np.abs(border-bg),axis=1),99))
    low=max(6.,noise+3.) if low is None else float(low)
    high=max(22.,low+14.) if high is None else float(high)
    if not 0<=low<high<=255: raise ValueError('Require 0 <= matte-low < matte-high <= 255')
    # Keep components containing sufficient strong foreground. Do not assume
    # one connected body (hands, ponytail, effects may be disconnected).
    n, labels, stats, _=cv2.connectedComponentsWithStats((d>low).astype(np.uint8),connectivity=8)
    strong=np.bincount(labels[d>=high].ravel(),minlength=n)
    keep=(stats[:,cv2.CC_STAT_AREA]>=max(6,int(d.size*0.000006))) & (strong>=3)
    keep[0]=False
    mask=keep[labels]
    a=np.clip((d-low)/(high-low),0,1)*mask
    # The simple key can punch holes in gray foreground. Only fill tiny
    # enclosed holes; large gray holes remain ambiguous and need review.
    n2, l2, s2, _=cv2.connectedComponentsWithStats((~mask).astype(np.uint8),connectivity=8)
    border_labels=set(np.concatenate([l2[0],l2[-1],l2[:,0],l2[:,-1]]).tolist())
    fill=np.array([i!=0 and i not in border_labels and s2[i,cv2.CC_STAT_AREA]<max(8,d.size*0.000015) for i in range(n2)])
    a[fill[l2]]=1.
    # Remove the approximate gray matte from partial-alpha pixels.
    rgb=np.clip((arr-bg*(1-a[...,None]))/np.maximum(a[...,None],1/255),0,255)
    rgb[a==0]=0
    rgba=Image.fromarray(np.dstack([np.rint(rgb).astype(np.uint8),np.rint(a*255).astype(np.uint8)]),'RGBA')
    if not rgba.getchannel('A').getbbox(): raise ValueError('No foreground recovered; inspect raw or change matte thresholds')
    return rgba,{'background_rgb':bg.tolist(),'border_noise_p99':noise,'matte_low':low,'matte_high':high,
                 'warning':'Heuristic flat-matte key; gray clothing, shadows and nonuniform background may be misclassified.'}


def flatten(im):
    return Image.alpha_composite(Image.new('RGBA',im.size,(128,128,128,255)),im.convert('RGBA')).convert('RGB')


def source_alpha_in_work(source,canvas):
    w,h=canvas['scaled_size']; x,y=canvas['offset']
    a=Image.new('L',tuple(canvas['work_size'])); a.paste(source.getchannel('A').resize((w,h),Image.Resampling.LANCZOS),(x,y)); return a


def sample(field, point):
    x,y=map(float,point); h,w=field.shape[:2]
    if not (0<=x<=w-1 and 0<=y<=h-1): return None
    ix,iy=int(x),int(y); jx,jy=min(ix+1,w-1),min(iy+1,h-1)
    u,v=x-ix,y-iy
    return (1-v)*((1-u)*field[iy,ix]+u*field[iy,jx])+v*((1-u)*field[jy,ix]+u*field[jy,jx])


def track_landmarks(prepared, raw, source_alpha, new_alpha, points, work_limit=768):
    """Source-assisted correspondence proposals, not semantic detection."""
    W,H=raw.size; s=min(1.,work_limit/max(W,H)); w,h=max(32,round(W*s)),max(32,round(H*s)); scale=np.array([w/W,h/H])
    def gray(im): return cv2.cvtColor(np.asarray(im.resize((w,h),Image.Resampling.LANCZOS).convert('RGB')),cv2.COLOR_RGB2GRAY)
    a,b=gray(prepared),gray(raw)
    def flow(a,b): return cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM).calc(a,b,None)
    f,r=flow(a,b),flow(b,a)
    sa=np.asarray(source_alpha.resize((w,h),Image.Resampling.BILINEAR)); ta=np.asarray(new_alpha.resize((w,h),Image.Resampling.BILINEAR))
    gradient=cv2.magnitude(cv2.Sobel(a,cv2.CV_32F,1,0),cv2.Sobel(a,cv2.CV_32F,0,1))
    result={}
    for name,p0 in points.items():
        p=np.asarray(p0,dtype=float)*scale
        v=sample(f,p)
        if v is None:
            result[name]={'source_xy':list(p0),'proposed_xy':None,'status':'outside_canvas'}; continue
        q=p+v; rev=sample(r,q)
        if rev is None:
            result[name]={'source_xy':list(p0),'proposed_xy':None,'status':'outside_canvas'}; continue
        fb=float(np.linalg.norm(v+rev))
        ix,iy=map(lambda z:int(round(z)),p); patch=gradient[max(0,iy-5):iy+6,max(0,ix-5):ix+6]
        texture=float(np.mean(patch)) if patch.size else 0.
        source_visible=float(sample(sa,p))>=96
        target_visible=float(sample(ta,q))>=96
        status='review' if fb<=3 and texture>=10 and source_visible and target_visible else 'low_confidence'
        result[name]={'source_xy':list(p0),'proposed_xy':(q/scale).tolist(),'forward_backward_error_tracking_px':fb,
                      'local_gradient':texture,'source_foreground':source_visible,'target_foreground':target_visible,'status':status}
    return result


BODY_NAMES=['nose','left_eye','right_eye','left_ear','right_ear','left_shoulder','right_shoulder','left_elbow','right_elbow','left_wrist','right_wrist','left_hip','right_hip','left_knee','right_knee','left_ankle','right_ankle']
BODY_EDGES=[(5,6),(5,7),(7,9),(6,8),(8,10),(5,11),(6,12),(11,12),(11,13),(13,15),(12,14),(14,16)]


def detect_humanoid(raw,out):
    # Optional independent semantic detector. CPU inference, first use downloads models.
    from rtmlib import Wholebody
    detector=Wholebody(to_openpose=False,mode='balanced',backend='onnxruntime',device='cpu')
    pts,scores=detector(cv2.cvtColor(np.asarray(raw.convert('RGB')),cv2.COLOR_RGB2BGR))
    pts,scores=np.asarray(pts),np.asarray(scores)
    people=[]; overlay=raw.copy(); draw=ImageDraw.Draw(overlay)
    if pts.ndim==3:
        for p,c in zip(pts,scores):
            c=np.asarray(c).reshape(-1)
            valid=np.isfinite(p).all(axis=1)&np.isfinite(c)
            people.append({'keypoints':[{'index':i,'name':BODY_NAMES[i] if i<len(BODY_NAMES) else None,
                 'xy':[float(x),float(y)] if valid[i] else None,'score':float(c[i]) if valid[i] else None} for i,(x,y) in enumerate(p)]})
            for i,j in BODY_EDGES:
                if valid[i] and valid[j] and min(c[i],c[j])>=.35: draw.line([tuple(p[i]),tuple(p[j])],fill='#00f4b0',width=3)
            for i,(x,y) in enumerate(p[:17]):
                if valid[i] and c[i]>=.35: draw.ellipse((x-4,y-4,x+4,y+4),fill='#00f4b0',outline='black')
    dump(out/'humanoid-detection.json',{'schema':'sprite-design.humanoid-detection.v1','coordinate_space':'full model canvas pixels',
          'detector':'rtmlib Wholebody / RTMW, balanced, CPU','people':people,'note':'Independent generic human detection, not mapped to Ambition near/far or accessory bones.'})
    overlay.save(out/'humanoid-detection.png')


def recover(job,out,detect_pose=False,low=None,high=None):
    req,files=load_job(job)
    source=read_image(files['source.png'],'RGBA'); prepared=read_image(files['prepared.png'],'RGB'); raw=read_image(files['raw.png'],'RGB')
    canvas=req['canvas']; W,H=canvas['work_size']; sw,sh=canvas['scaled_size']; ox,oy=canvas['offset']
    if raw.size!=(W,H) or prepared.size!=raw.size or list(source.size)!=canvas['source_size']:
        raise ValueError('Inconsistent canvas metadata')
    meta=single_geometry(files['geometry.json'],source.size) if 'geometry.json' in files else None
    out.mkdir(parents=True,exist_ok=True)
    candidate,info=matte(raw,low,high)
    src_alpha=source_alpha_in_work(source,canvas); dst_alpha=candidate.getchannel('A')
    a=np.asarray(src_alpha)>=128; b=np.asarray(dst_alpha)>=128
    points={k:[ox+float(p[0])*sw/source.width,oy+float(p[1])*sh/source.height] for k,p in (meta['cells'][0].get('landmarks',{}) if meta else {}).items()}
    proposed=track_landmarks(prepared,raw,src_alpha,dst_alpha,points) if points else {}
    candidate.save(out/'candidate-full.png'); dst_alpha.save(out/'candidate-alpha.png'); raw.save(out/'raw-full.png')
    # Native-scale canvas INCLUDES model padding. No crop of newly generated extremities.
    native_size=(round(W*source.width/sw),round(H*source.height/sh))
    candidate.resize(native_size,Image.Resampling.LANCZOS).save(out/'candidate-native-scale.png')
    overlay=flatten(candidate); draw=ImageDraw.Draw(overlay)
    for name,d in proposed.items():
        p=d['source_xy']; q=d['proposed_xy']
        if q is None: continue
        color='#33e5aa' if d['status']=='review' else '#ff9f43'
        radius=max(4,round(max(W,H)/160))
        draw.line([tuple(p),tuple(q)],fill=color,width=max(2,radius//2))
        x,y=q; draw.ellipse((x-radius,y-radius,x+radius,y+radius),fill=color,outline='black',width=max(1,radius//4))
        x,y=p; r=max(2,radius//3); draw.ellipse((x-r,y-r,x+r,y+r),fill='#ee55bb')
        d['proposed_native_scale_xy']=[q[0]*native_size[0]/W,q[1]*native_size[1]/H]
    dump(out/'landmark-proposals.json',{'schema':'sprite-design.landmark-proposals.v1','status':'unapproved',
          'coordinate_space':'full model canvas pixels, origin top-left','canvas_size':[W,H], 'native_scale_size':list(native_size),
          'source_canvas':canvas,'method':'DIS optical flow with forward/backward consistency and local gradient checks',
          'note':'These are correspondence guesses, not semantic redetection or valid production rig joints. Green means review, not accepted.', 'landmarks':proposed})
    info.update({'source_silhouette_iou':float((a&b).sum()/max(1,(a|b).sum())), 'new_foreground_pixels_outside_source':int((b&~a).sum()),
                 'source_foreground_pixels_lost':int((a&~b).sum()),'candidate_touches_canvas_border':bool(b[0].any() or b[-1].any() or b[:,0].any() or b[:,-1].any()),
                 'landmark_proposals':len(proposed),'low_confidence':sum(d['status']!='review' for d in proposed.values())})
    dump(out/'recovery-metrics.json',info)
    tw=min(W,460); th=round(H*tw/W)
    review=Image.new('RGB',(tw*4,th+28),(36,39,43)); dr=ImageDraw.Draw(review)
    for i,(label,im) in enumerate([('SOURCE',prepared),('RAW',raw),('NEW ALPHA (not locked)',flatten(candidate)),('FLOW PROPOSALS (review)',overlay)]):
        review.paste(im.resize((tw,th),Image.Resampling.LANCZOS),(i*tw,28)); dr.text((i*tw+5,7),label,fill='white')
    review.save(out/'review.png'); overlay.save(out/'landmark-proposals.png')
    print(json.dumps(info,indent=2),flush=True)
    if detect_pose: detect_humanoid(raw,out)
    print(f'Wrote experimental recovery to {out}',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__); commands=p.add_subparsers(dest='command',required=True)
    g=commands.add_parser('generate',help='Submit a free-form H3 experiment and recover candidate geometry')
    g.add_argument('--anchor',type=Path,required=True); g.add_argument('--source',type=Path); g.add_argument('--geometry',type=Path); g.add_argument('--reference',type=Path)
    g.add_argument('--mode',choices=PROMPTS,default='redesign'); g.add_argument('--direction',default=''); g.add_argument('--padding',type=float,default=1.45)
    g.add_argument('--seed',type=int); g.add_argument('--work-size',type=int); g.add_argument('--url',default='http://127.0.0.1:8189'); g.add_argument('--timeout',type=float,default=3900); g.add_argument('--busy-timeout',type=float,default=1800)
    r=commands.add_parser('recover',help='Recover geometry from an existing single-frame service ZIP without inference'); r.add_argument('job',type=Path)
    for cmd in (g,r):
        cmd.add_argument('--out',type=Path,required=True); cmd.add_argument('--detect-pose',action='store_true',help='Optional rtmlib Wholebody (requires rtmlib + onnxruntime)'); cmd.add_argument('--matte-low',type=float); cmd.add_argument('--matte-high',type=float)
    args=p.parse_args()
    if args.command=='generate':
        if not 1<=args.padding<=3: p.error('--padding must be 1..3')
        generate(args)
    else: recover(args.job,args.out,args.detect_pose,args.matte_low,args.matte_high)

if __name__=='__main__': main()
