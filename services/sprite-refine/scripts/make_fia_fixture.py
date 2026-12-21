#!/usr/bin/env python3
"""Export authored Fia attack and touched-to-void animation for sprite-refine."""
import argparse
import json
import math
import sys
import tempfile
import subprocess
from pathlib import Path
from PIL import Image


def points(doc, clip, i, n):
    times = [doc.frame_time(clip, j, n) for j in range(n)]
    t = times[i]
    lift = doc.plant_offsets(clip, times)[i]
    world, _ = doc.solve(clip, t, channel_overrides=doc.lowered(clip, t, lift) if lift else None)
    s = int(doc.frame.get('render_scale', 1))
    return {name: [float(x*s) for x in bone.origin] for name,bone in world.items()}


def export(out, stem, target, clip, frames, records, cols, rev):
    boxes = [f.getchannel('A').getbbox() for f in frames]
    assert all(boxes) and len({f.size for f in frames}) == 1
    W,H = frames[0].size
    # Shared crop preserves registration across frames, with no rescaling.
    l,t = max(0,min(b[0] for b in boxes)-8), max(0,min(b[1] for b in boxes)-8)
    r,b = min(W,max(b[2] for b in boxes)+8), min(H,max(b[3] for b in boxes)+8)
    w,h = r-l,b-t
    cols = min(cols,len(frames))
    sheet = Image.new('RGBA',(cols*w,math.ceil(len(frames)/cols)*h))
    cells=[]
    for i,(frame,rec) in enumerate(zip(frames,records)):
        x,y = i%cols*w,i//cols*h
        frame=frame.crop((l,t,r,b))
        sheet.paste(frame,(x,y))
        cells.append(dict(rec,index=i,name=f'{clip}:{i}',rect_xywh=[x,y,w,h],
            landmarks={k:[v[0]-l,v[1]-t] for k,v in rec['landmarks'].items()},
            alpha_bbox_xyxy=frame.getchannel('A').getbbox()))
    sheet.save(out/f'{stem}.png')
    (out/f'{stem}.json').write_text(json.dumps(dict(schema='sprite-refine.fixture.v1',kind='animation',
        character='fia',variant=target,animation=clip,frame_count=len(frames),canvas_size=list(sheet.size),
        ambition_revision=rev,native_frame_size=[W,H],native_crop_xyxy=[l,t,r,b],cells=cells,
        coordinate_convention='pixel coordinates, landmarks relative to cell, rect_xywh relative to sheet',
        note='Authored solved bone origins; experimental render, not production collision data.'),indent=2)+'\n')
    print(stem,len(frames),sheet.size,flush=True)
    if any(q[0]==0 or q[1]==0 or q[2]==W or q[3]==H for q in boxes):
        print('WARNING: frame touches native canvas edge; inspect for clipping',file=sys.stderr)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ambition',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--attack',default='attack_side')
    p.add_argument('--cols',type=int,default=6)
    args=p.parse_args()
    if args.cols<1: p.error('cols must be positive')
    root=args.ambition.resolve(); out=args.out.resolve(); out.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(root/'tools/ambition_sprite2d_renderer'))
    from ambition_sprite2d_renderer.targets.characters import fia
    from ambition_sprite2d_renderer.chargen.combat_turn import view_at
    from ambition_sprite2d_renderer.chargen.sheets import RiggedCharacter
    try:
        rev=subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True,stderr=subprocess.DEVNULL).strip()
    except (OSError,subprocess.CalledProcessError): rev='unknown'
    with tempfile.TemporaryDirectory(prefix='fia-fixture-') as tmp:
        tmp=Path(tmp)
        files=fia._rigs('fia',tmp/'normal')
        rc=RiggedCharacter(files.rigs,rows=[args.attack])
        clip,n,ms=rc.rows()[0]
        base=rc.docs[rc.views[clip]]
        frames=[]; records=[]
        for i in range(n):
            t=base.frame_time(clip,i,n)
            view=view_at(base.clips[clip],t,rc.views[clip],[k for k,d in rc.docs.items() if clip in d.clips])
            frames.append(rc.render_frame(clip,i,n))
            records.append(dict(landmarks=points(rc.docs[view],clip,i,n),duration_ms=ms,view=view,normalized_time=t))
        export(out,'fia-'+clip.replace('_','-'),'fia',clip,frames,records,args.cols,rev)
        sheet=fia._make_sheet('fia_void',tmp/'void')
        n=fia.TRANSFORM_FRAMES; pose=fia.TRANSFORM_POSE
        landmarks=points(sheet.transform,pose,0,int(sheet.transform.clips[pose]['frames']))
        frames=[]; records=[]
        for i in range(n):
            frames.append(sheet.render_frame('transform',i,n))
            u=i/(n-1)
            records.append(dict(landmarks=landmarks,duration_ms=fia.TRANSFORM_FRAME_MS,view=fia.TRANSFORM_VIEW,
                                normalized_time=u,changed_regions=fia.changed_regions(u)))
        export(out,'fia-void-transform','fia_void','transform',frames,records,args.cols,rev)
        for name,doc in [('fia',rc.docs['front_3q']),('fia-void',sheet.docs['front_3q'])]:
            frame=doc.render_frame('idle',0,int(doc.clips['idle']['frames']))
            frame.crop(frame.getchannel('A').getbbox()).save(out/f'{name}-reference.png')

if __name__=='__main__': main()
