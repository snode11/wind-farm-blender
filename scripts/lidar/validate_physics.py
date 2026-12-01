"""Numerical evidence: analytic geometry, independent mesh/time refinement comparisons."""
from pathlib import Path
import hashlib
import json,sys,math
import numpy as np
ROOT=Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT))
from scripts.lidar._atomic_output import write_text
from scripts.lidar.process_physics import beam_return, read_source_frames
from wfrl.lidar.evidence import (
    SPATIAL_KIND,
    TEMPORAL_KIND,
    require_halved_timesteps,
    truth_numerical_error,
)
from wfrl.lidar.physics import (
    Calibration,
    first_hit,
    read_surface,
    simplified_estimate,
    tip_reference,
    truth_clearance,
)

SOLVER_INPUT = Path('FarmInputs/FFTest_WT1.fst')


def analytic_evidence():
    tip=np.array([3.,4.,0.]);distance,wall=truth_clearance(tip)
    errors=[]
    # Regular polygon distance converges to independent analytic circular wall.
    for n in [32,64,128,256]:
        theta=np.linspace(0,2*np.pi,n,endpoint=False);p=np.stack([3*np.cos(theta),3*np.sin(theta)],axis=1);q=np.roll(p,-1,axis=0);v=q-p
        u=np.clip(np.einsum('ij,ij->i',tip[:2]-p,v)/np.einsum('ij,ij->i',v,v),0,1)
        nearest=p+u[:,None]*v;d=float(np.linalg.norm(nearest-tip[:2],axis=1).min());errors.append(dict(vertices=n,distance_m=d,error_m=abs(d-2)))
    assert abs(distance-2)<1e-12 and abs(np.linalg.norm(tip-wall)-2)<1e-12
    assert errors[-1]['error_m']<errors[0]['error_m']
    # Rigid vertical plane at x=-8; sensor(-2,0,10); theta30 -> slant12 -> clearance5.
    points=np.array([[-8,-20,-20],[-8,20,-20],[-8,20,20],[-8,-20,20.]])
    hit=first_hit([-2,0,10],[-.5,0,-math.sqrt(.75)],points,np.array([[0,1,2],[0,2,3]]))
    estimate=simplified_estimate(hit[0],True,30,2,3);assert abs(estimate-5)<1e-12
    return dict(analytic_truth_error_m=abs(distance-2),rigid_formula_error_m=abs(estimate-5),circle_polygon_convergence=errors)

def verify_solver_time_grid(run, config):
    """Match the input used by this run to its declared integration and output grid."""
    path = run / SOLVER_INPUT
    if not path.is_file():
        raise ValueError(f'{run}: missing solver time input {SOLVER_INPUT}')
    content = path.read_bytes()
    if 'inputs' in config:
        inventory = config['inputs']
        if not isinstance(inventory, list):
            raise ValueError(f'{run}: invalid solver input SHA256 inventory')
        digests = [entry.get('sha256') for entry in inventory
                   if isinstance(entry, dict) and isinstance(entry.get('path'), str)
                   and Path(entry['path'].replace('\\', '/')) == SOLVER_INPUT]
        if digests != [hashlib.sha256(content).hexdigest()]:
            raise ValueError(f'{run}: missing, duplicate or mismatched SHA256 for {SOLVER_INPUT}')
    fps, dt = config['fps'], config['dt_s']
    if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in (fps, dt)):
        raise ValueError(f'{run}: invalid configured output rate or integration step')
    expected = {'DT': dt, 'DT_Out': 1 / fps, 'VTK_fps': fps}
    seen = set()
    for line in content.decode('utf-8').splitlines():
        tokens = line.split()
        if len(tokens) < 2 or tokens[1] not in expected:
            continue
        token, key = tokens[:2]
        if key in seen:
            raise ValueError(f'{path}: duplicate solver time field {key}')
        seen.add(key)
        value = float(token.replace('D', 'E').replace('d', 'e'))
        if value != expected[key]:
            raise ValueError(f'{path}: {key} differs from run configuration')
    if seen != expected.keys():
        raise ValueError(f'{path}: missing solver time fields {sorted(expected.keys() - seen)}')


def frame_stride(base, refined, kind):
    if kind == SPATIAL_KIND:
        if base['span_refined'] is not False or refined['span_refined'] is not True:
            raise ValueError('spatial comparison requires 19 to 37 sections')
        if (base['dt_s'], base['fps']) != (refined['dt_s'], refined['fps']):
            raise ValueError('spatial comparison changes the temporal grid')
        return 1
    if kind != TEMPORAL_KIND:
        raise ValueError(f'unknown comparison kind: {kind}')
    if base['span_refined'] is not True or refined['span_refined'] is not True:
        raise ValueError('temporal comparison requires two 37-section grids')
    require_halved_timesteps(base['dt_s'], refined['dt_s'], base['fps'], refined['fps'])
    return 2


def compare(base, refined, kind):
    base, refined = Path(base), Path(refined)
    bc, rc = [json.loads((run/'run_config.json').read_text(encoding='utf-8'))
              for run in (base, refined)]
    stride = frame_stride(bc, rc, kind)
    if any(bc[key] != rc[key] for key in ('startup_discard_s', 'duration_s')):
        raise ValueError('comparison requires the same physical time interval')
    verify_solver_time_grid(base, bc)
    verify_solver_time_grid(refined, rc)
    coarse_state, _, coarse_files = read_source_frames(base, bc)
    fine_state, _, fine_files = read_source_frames(refined, rc)
    coarse_frames = {i / bc['fps']: i for i in range(len(coarse_state))}
    measurements = json.loads((base/'processed.json').read_text(encoding='utf-8'))['measurements']
    if not measurements:
        raise ValueError('no saved measurements to compare')
    calibration = Calibration()
    direction = calibration.directions()[1]
    coarse_sections = 37 if bc['span_refined'] else 19
    differences, ranges = [], []
    for row in measurements:
        t, blade = row['time_s'], row['blade_id']
        if (type(t) not in (int, float) or t not in coarse_frames
                or not bc['startup_discard_s'] <= t <= bc['duration_s']):
            raise ValueError(f'{base}: measurement time {t} is outside its saved output grid')
        if type(blade) is not int or blade not in coarse_files:
            raise ValueError(f'{base}: invalid measurement blade {blade}')
        frame = coarse_frames[t]
        fine_frame = stride * frame
        if fine_frame >= len(fine_state) or fine_frame / rc['fps'] != t:
            raise ValueError(f'{refined}: no matching output time for {t}')
        coarse = read_surface(coarse_files[blade][frame])
        fine = read_surface(fine_files[blade][fine_frame])
        coarse_truth, _ = truth_clearance(tip_reference(coarse[0], coarse_sections))
        fine_truth, _ = truth_clearance(tip_reference(fine[0], 37))
        coarse_hit, valid = beam_return(coarse_files, frame, blade, coarse, calibration, direction)
        recorded = row['beams']['B2']
        if (coarse_truth != row['truth_m'] or valid is not recorded['valid']
                or (valid and coarse_hit[0] != recorded['slant_range_m'])):
            raise ValueError(f'{base}: saved measurement differs from source geometry at {t}, blade {blade}')
        differences.append(abs(fine_truth - coarse_truth))
        if valid:
            fine_hit = first_hit(calibration.origin_m, direction, *fine)
            if fine_hit:
                ranges.append(abs(fine_hit[0] - coarse_hit[0]))
    return dict(kind=kind, base_run=base.name, refined_run=refined.name,
                paired_samples=len(differences), max_truth_difference_m=max(differences),
                mean_truth_difference_m=float(np.mean(differences)),
                max_paired_slant_difference_m=max(ranges) if ranges else None,
                baseline_dt_s=bc['dt_s'], refined_dt_s=rc['dt_s'],
                baseline_fps=bc['fps'], refined_fps=rc['fps'],
                baseline_span_sections=coarse_sections, refined_span_sections=37)

def main():
    import argparse
    from wfrl.lidar.sampling import compare_grids
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base',type=Path);parser.add_argument('spatial',type=Path);parser.add_argument('temporal',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args()
    if args.output.exists():raise FileExistsError(args.output)
    paths=[args.base,args.spatial,args.temporal]
    configs=[json.loads((p/'run_config.json').read_text(encoding='utf-8')) for p in paths]
    for p in paths:
        if json.loads((p/'exit_status.json').read_text(encoding='utf-8'))['exit_code']!=0 or 'FAST.Farm terminated normally.' not in (p/'solver.log').read_text(encoding='utf-8'):raise ValueError('validation solver incomplete: '+str(p))
    if any(len({c[k] for c in configs})!=1 for k in ['wind_mps','duration_s','startup_discard_s']):raise ValueError('incompatible physical cases')
    b,space,time=configs
    frame_stride(b, space, SPATIAL_KIND)
    frame_stride(space, time, TEMPORAL_KIND)
    spatial_data=json.loads((args.spatial/'processed.json').read_text(encoding='utf-8'));temporal_data=json.loads((args.temporal/'processed.json').read_text(encoding='utf-8'))
    evidence=dict(run_id=args.base.name,analytic=analytic_evidence(),spatial=compare(args.base,args.spatial,SPATIAL_KIND),temporal=compare(args.spatial,args.temporal,TEMPORAL_KIND))
    evidence['sampling']=compare_grids(spatial_data,temporal_data,space['fps'],time['fps'])
    evidence['sampling'].update(base_run=str(args.spatial),refined_run=str(args.temporal))
    evidence['truth_numerical_error_m']=truth_numerical_error(evidence['spatial'], evidence['temporal'])
    evidence['interpretation']='Empirical two-level differences, not a rigorous uncertainty bound. No field accuracy or continuous-time collision claim.'
    args.output.parent.mkdir(exist_ok=True,parents=True)
    write_text(args.output, json.dumps(evidence,indent=2,allow_nan=False), exclusive=True)
    print(args.output)

if __name__=='__main__':main()
