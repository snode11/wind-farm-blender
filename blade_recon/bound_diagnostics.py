"""Report image-identified states near the solver bounds after reconstruction."""
import math


BOUND_TOLERANCE = 0.001
ALARM_THRESHOLD = 0.05


def annotate_bound_diagnostics(result, lower, upper):
    """Add frame annotations and a sequence summary to an in-memory recon.json."""
    frames = result['frames']
    bounded = [(i, name) for i, name in enumerate(result['state_names'])
               if math.isfinite(lower[i]) or math.isfinite(upper[i])]
    counts = {name: {'lower': 0, 'upper': 0} for _, name in bounded}
    bound_frames = pitch_identified = pitch_lower = 0
    spreads = []
    for row in frames:
        active = []
        pitches = []
        std = row.get('observation_std')
        for i, name in bounded:
            if std is None or std[i] is None or not math.isfinite(std[i]):
                continue
            value = row['state'][i]
            is_pitch = name.startswith('pitch')
            if is_pitch:
                pitches.append(value)
            # Compare endpoints directly so a decimal such as -4.999 is included.
            if lower[i] - BOUND_TOLERANCE <= value <= lower[i] + BOUND_TOLERANCE:
                side = 'lower'
                if is_pitch:
                    pitch_lower += 1
            elif upper[i] - BOUND_TOLERANCE <= value <= upper[i] + BOUND_TOLERANCE:
                side = 'upper'
            else:
                continue
            active.append({'state': name, 'side': side})
            counts[name][side] += 1
        row['active_bounds'] = active
        if active:
            bound_frames += 1
        pitch_identified += len(pitches)
        spreads.append(max(pitches) - min(pitches) if len(pitches) >= 2 else None)

    fraction = bound_frames / len(frames) if frames else 0.0
    comparable = [s for s in spreads if s is not None]
    result['bound_diagnostics'] = {
        'total_frames': len(frames),
        'bound_frames': bound_frames,
        'bound_frame_fraction': fraction,
        'by_state': counts,
        'pitch_identified_count': pitch_identified,
        'pitch_lower_count': pitch_lower,
        'pitch_spread_deg': {
            'by_frame': spreads,
            'frame_count': len(comparable),
            'mean': math.fsum(comparable) / len(comparable) if comparable else None,
            'max': max(comparable, default=None),
        },
        'alarm_threshold': ALARM_THRESHOLD,
        'alarm': fraction > ALARM_THRESHOLD,
    }
