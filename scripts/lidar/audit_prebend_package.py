"""Same-input fixed estimator audit, separate +/-3 and +/-15 degree populations."""
from pathlib import Path
import argparse,hashlib,json
import math
import sys
import numpy as np

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.lidar.audit_prebend_baseline import metrics
from wfrl.lidar.physics import Calibration,first_hit,tip_reference,simplified_estimate
from wfrl.lidar.moving_tower import horizontal_clearance,tip_surface_clearance,background_hit
from scripts.lidar._atomic_output import new_directory


def read_budget(package, manifest, explicit=None):
    name = 'measurement-acceptance.json'
    bound_hash = manifest['files'].get(name)
    if explicit is None and not bound_hash:
        raise ValueError(f'{package}: no manifest-bound {name}; supply --budget PATH')
    path = Path(explicit) if explicit is not None else package / name
    try:
        raw = path.read_bytes()
        document = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f'Cannot read acceptance budget {path}: {exc}; supply --budget PATH') from exc
    digest = hashlib.sha256(raw).hexdigest()
    if path.resolve() == (package / name).resolve() and bound_hash and digest != bound_hash:
        raise ValueError(f'Acceptance budget hash differs from package manifest: {path}')
    if not isinstance(document, dict) or not isinstance(document.get('budget', document), dict):
        raise ValueError(f'{path}: --budget requires a JSON object containing acceptance thresholds')
    budget = document.get('budget', document)
    for field in ('E95_m', 'Emax_m', 'Vmin_sample_fraction', 'Vmin_passage_fraction'):
        value = budget.get(field)
        if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                or (field.endswith('_fraction') and value > 1)):
            raise ValueError(f'{path}: invalid or missing acceptance budget field {field}')
    source = dict(path=str(path.resolve()), sha256=digest,
                  selection='explicit' if explicit is not None else 'package_manifest')
    return budget, source


def parse_audit_args(description, argv=None):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('package', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--budget', type=Path, help='Budget JSON; defaults to manifest-bound measurement-acceptance.json')
    return parser.parse_args(argv)


def audit(package,output,budget_path=None):
    from scripts.lidar.package_prebend_probe import save_json

    package,output=Path(package),Path(output)
    with new_directory(output) as output:
        manifest_raw = (package / 'manifest.json').read_bytes()
        m = json.loads(manifest_raw)
        budget, budget_source = read_budget(package, m, budget_path)
        for n,h in m['files'].items():
            if hashlib.sha256((package/n).read_bytes()).hexdigest()!=h:raise ValueError('Package integrity mismatch')
        with np.load(package/'geometry.npz') as a:times=a['times'];poses=a['poses'];transforms=a['transforms']
        with np.load(package/'tower-motion.npz') as a:towers=a['transforms'];nacelles=a['nacelle'];heights=a['heights']
        with np.load(package/'reference-surfaces.npz') as a:refs=a['blades'];tri=a['triangles'];tref=a['tower'];ttri=a['tower_triangles']
        ring=np.array([np.flatnonzero(tref[:,2]==h) for h in heights]);cal=Calibration()
        data=json.loads((package/'data.json').read_text(encoding='utf-8'));allrows={};report={}
        for k,tid in enumerate(m['turbine_ids']):
            recorded={(r['time_s'],r['blade_id']):r for r in data[tid]['measurements']};rows=[]
            for i,t in enumerate(times):
                angles=(poses[i,k,1]+np.arange(3)*120)%360-180
                blades=np.flatnonzero(abs(angles)<=15)
                if not len(blades):continue
                surfaces=[(np.einsum('sij,snj->sni',tr[:,:,:3],ref.reshape(19,-1,3))+tr[:,:,3][:,None]).reshape(-1,3) for ref,tr in zip(refs,transforms[i,k])]
                tr=towers[i,k];tw=tref.copy();tw[ring]=np.einsum('sij,snj->sni',tr[:,:,:3],tw[ring])+tr[:,:,3][:,None]
                n=nacelles[i,k];origin=n[:,:3]@np.asarray(cal.origin_m)+n[:,3]
                for b in blades:
                    key=(float(t),int(b+1));old=recorded.get(key)
                    if old is not None:
                        row=dict(old)
                    else:
                        center=tip_reference(surfaces[b],19)
                        center_truth,_=horizontal_clearance(center,tw,ttri)
                        truth,tip,wall=tip_surface_clearance(surfaces[b],tw,ttri)
                        row=dict(time_s=float(t),blade_id=int(b+1),expected=True,truth_m=truth,center_truth_m=center_truth,
                            passage_id=f'b{b+1}-p{round((float(poses[i,k,1])+b*120-180)/360)}',beams={})
                        for j,direction in enumerate(cal.directions(),1):
                            direction=n[:,:3]@direction;candidates=[]
                            for other,surface in enumerate(surfaces,1):
                                hit=first_hit(origin,direction,surface,tri)
                                if hit:candidates.append((hit[0],other,hit))
                            hit=background_hit(origin,direction,tw,ttri)
                            if hit:candidates.append((hit[0],hit[2],hit))
                            nearest=min(candidates,key=lambda h:h[0]) if candidates else None
                            valid=bool(nearest and nearest[1]==b+1 and cal.min_range_m<=nearest[0]<=cal.max_range_m)
                            distance=nearest[0] if nearest else None
                            estimate=simplified_estimate(distance,valid,cal.angles_deg[j-1],cal.y_lidar_m,cal.r_tip_m)
                            row['beams'][f'B{j}']=dict(valid=valid,slant_range_m=distance,estimate_m=estimate,error_m=estimate-truth if valid else None)
                    row.update(angle_deg=float(angles[b]),yaw_deg=float(poses[i,k,0]),tower_top_displacement_m=float(np.linalg.norm(n[:,:3]@[0,0,87.6]+n[:,3]-[0,0,87.6])))
                    rows.append(row)
            narrow=[r for r in rows if (r['time_s'],r['blade_id']) in recorded]
            nm,wm=metrics(narrow),metrics(rows)
            diff=np.array([r['center_truth_m']-r['truth_m'] for r in rows])
            low=[min((r for r in rows if r['passage_id']==p),key=lambda r:r['truth_m']) for p in sorted({r['passage_id'] for r in rows})]
            median_tower=np.median([r['tower_top_displacement_m'] for r in narrow])
            q=dict(old_window=nm,extended_window=wm,
                by_blade={str(b):metrics([r for r in narrow if r['blade_id']==b]) for b in (1,2,3)},
                by_pose={'lower_tower_motion':metrics([r for r in narrow if r['tower_top_displacement_m']<=median_tower]),
                         'higher_tower_motion':metrics([r for r in narrow if r['tower_top_displacement_m']>median_tower]),
                         'yaw_below_5deg':metrics([r for r in narrow if abs(r['yaw_deg'])<5]),
                         'yaw_at_least_5deg':metrics([r for r in narrow if abs(r['yaw_deg'])>=5])},
                tip_definition=dict(max_difference_m=float(diff.max()),p95_difference_m=float(np.percentile(diff,95)),
                    threshold_changes=sum((r['truth_m']<=7)!=(r['center_truth_m']<=7) for r in rows)),
                lowest_truth_frames=[{key:r[key] for key in ('time_s','blade_id','truth_m','angle_deg')}|dict(B2_valid=r['beams']['B2']['valid'],in_old_window=(r['time_s'],r['blade_id']) in recorded) for r in low])
            q['passes_error']=nm['p95_m'] is not None and nm['p95_m']<=budget['E95_m'] and nm['max_abs_m']<=budget['Emax_m']
            q['passes_availability']=nm['valid_fraction']>=budget['Vmin_sample_fraction'] and 1-nm['missed_passages']/nm['passages']>=budget['Vmin_passage_fraction']
            report[tid]=q;allrows[tid]=rows
            print(tid,nm,q['passes_error'],q['passes_availability'],flush=True)
            save_json(output/'summary.json',report)
        save_json(output/'rows.json',allrows)
        save_json(output/'provenance.json', dict(source_package=str(package.resolve()),
            source_manifest_sha256=hashlib.sha256(manifest_raw).hexdigest(),
            budget=budget, budget_source=budget_source))
    return report


def main(argv=None):
    args = parse_audit_args(__doc__, argv)
    return audit(args.package, args.output, args.budget)


if __name__=='__main__':
    main()
