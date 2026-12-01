"""Check every saved structural tip against independent same-run scalar output."""
from pathlib import Path
import argparse,json,sys
import numpy as np
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'blender_frontend'))
from wfrl_blender.farm_flex import read_package
from wfrl_blender.deflection import beamdyn_root_frame, read_comparison, rigid_frame, compare
from wfrl_blender.tower_motion import read_tower
from scripts.lidar._atomic_output import write_text


def validate(package,output):
    manifest,times,transforms,poses,readers=read_package(package)
    d=read_comparison(package,manifest,times,poses)
    if d is None:
        raise ValueError('Missing T1 structural deflection comparison')
    support=read_tower(package,manifest,times)
    errors=[]
    beamdyn = 'tip_local_m' in d
    tip = d['tip_local_m'] if beamdyn else np.array([0., 0., d['scalars']['TipRad']])
    for b in (1,2,3):
        hub, _, rest_axes = rigid_frame(d['scalars'], [0]*6, b)
        rest = hub + rest_axes @ tip
        for i,pose in enumerate(d['poses']):
            if beamdyn:
                hub, axes = beamdyn_root_frame(d['scalars'], b, transforms[i,0,b-1,0])
            else:
                hub, axes, _ = rigid_frame(d['scalars'], pose, b, d['nacelle'][i])
            ref = hub + axes @ tip
            tr=transforms[i,0,b-1,-1]
            actual=tr[:,:3]@rest+tr[:,3]
            errors.append(compare(actual,ref,axes,d['simulation'][i,b-1])['error'])
    if not errors or not np.isfinite(errors).all():
        raise ValueError('Missing/nonfinite structural deflection errors')
    maximum=np.max(np.abs(errors),axis=0)
    if np.max(maximum)>.0002:raise ValueError('Structural deflection disagreement: '+str(maximum))
    data=json.loads((Path(package)/'data.json').read_text(encoding='utf-8'))
    result=dict(status='PASS',saved_tips=len(errors),max_error_m=maximum.tolist(),
        tower_station_count=len(support['heights']),statistics={tid:p['statistics'] for tid,p in data.items()})
    write_text(output, json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('package');p.add_argument('output');a=p.parse_args()
    validate(a.package,a.output)
