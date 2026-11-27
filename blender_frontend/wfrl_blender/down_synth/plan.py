"""Blade pass schedule of the T1 Down synthetic view.

Image coordinates are in frame heights: ``u`` runs right from the left edge
(0 to ``aspect``), ``v`` runs down from the top edge (0 to 1). Each pass moves the
blade tip from right to left along a straight track ``v = y + slope * (u - aspect/2)``
at constant speed. The rotor speed sets both the sweep speed, through the rotor
angle the frame width covers, and the interval to the next pass. A pass may
change its deflection level while the blade is in view.
"""
from dataclasses import asdict, dataclass, field
import math
import random
import re

from . import shapes

SCHEMA = 'wfrl.down_synth.plan.v1'
DEFAULT_ASPECT = 2688 / 1520
# Lowest tower edge (frame heights from the top) and the track limits below it.
TOWER_BOTTOM_V = .236
TRACK_MIN_V = TOWER_BOTTOM_V + .02
TRACK_MAX_V = .97
MAX_SLOPE = .1
# Share of the in-view travel over which an in-pass level change happens.
TRANSITION_WINDOW = (.3, .7)
_EDGE_MARGIN = .02
_PASS_GAP_S = .05


@dataclass
class PlanConfig:
    fps: int = 25
    length_mode: str = 'PASSES'          # PASSES or DURATION
    passes: int = 6
    duration_s: float = 10.0
    lead_in_s: float = .3
    lead_out_s: float = .3
    rpm_mode: str = 'FIXED'              # FIXED or RANDOM
    rpm: float = 12.0
    rpm_min: float = 8.0
    rpm_max: float = 14.0
    span_deg: float = 30.0               # rotor angle covered by the frame width
    shape_mode: str = 'FIXED'            # FIXED, SEQUENCE or RANDOM
    level: float = 0.0
    sequence: str = '0, 0>3, 2'
    level_min: float = 0.0
    level_max: float = 4.0
    discrete_levels: bool = False
    transition_probability: float = .3
    track_mode: str = 'FIXED'            # FIXED or RANDOM
    track_y: float = .55
    track_slope: float = 0.0
    track_y_min: float = .35
    track_y_max: float = .75
    slope_max: float = .05
    seed: int = 1
    aspect: float = DEFAULT_ASPECT


@dataclass
class PassSpec:
    level_start: float = None
    level_end: float = None
    track_y: float = None
    slope: float = None
    rpm: float = None
    tokens: dict = field(default_factory=dict)


_NUMBER = r'[-+]?\d+(?:\.\d+)?'
_TOKEN = re.compile(rf'^(?P<d0>{_NUMBER})(?:>(?P<d1>{_NUMBER}))?(?:@(?P<y>{_NUMBER}))?'
                    rf'(?:/(?P<k>{_NUMBER}))?(?:[rR](?P<rpm>{_NUMBER}))?$')


def parse_sequence(text):
    """Pass specs from ``"0, 0>3, 2@0.5/-0.05r12"``.

    Each item is ``level`` or ``start>end`` with optional ``@track_y``, ``/slope``
    and ``r<rpm>``; items are separated by commas, semicolons or spaces.
    """
    text = re.sub(r'\s*([>@/])\s*', r'\1', str(text or '').strip())
    specs = []
    for item in filter(None, re.split(r'[,，;；\s]+', text)):
        match = _TOKEN.match(item)
        if not match:
            raise ValueError(f'无法识别的形态序列项“{item}”；格式如 0、0>3、2@0.5/-0.05r12')
        values = {key: float(value) for key, value in match.groupdict().items() if value is not None}
        for key in ('d0', 'd1'):
            if key in values and not 0.0 <= values[key] <= shapes.MAX_LEVEL:
                raise ValueError(f'形态值须在 0～{shapes.MAX_LEVEL:g} 之间：“{item}”')
        if 'y' in values and not 0.0 <= values['y'] <= 1.0:
            raise ValueError(f'轨迹高度须在 0～1 之间：“{item}”')
        if 'k' in values and abs(values['k']) > MAX_SLOPE + 1e-9:
            raise ValueError(f'轨迹斜率绝对值不能超过 {MAX_SLOPE:g}：“{item}”')
        if 'rpm' in values and not .5 <= values['rpm'] <= 40:
            raise ValueError(f'转速须在 0.5～40 rpm 之间：“{item}”')
        specs.append(PassSpec(values['d0'], values.get('d1', values['d0']), values.get('y'),
                              values.get('k'), values.get('rpm'), values))
    if not specs:
        raise ValueError('形态序列为空')
    return specs


def clamp_track(track_y, slope, aspect=DEFAULT_ASPECT):
    """Keep the whole visible track below the tower and inside the frame."""
    slope = max(-MAX_SLOPE, min(MAX_SLOPE, float(slope)))
    half_rise = abs(slope) * aspect / 2
    low, high = TRACK_MIN_V + half_rise, TRACK_MAX_V - half_rise
    return max(low, min(high, float(track_y))), slope


def _random_level(rng, cfg):
    low, high = sorted((shapes.clamp_level(cfg.level_min), shapes.clamp_level(cfg.level_max)))
    if cfg.discrete_levels:
        choices = [level for level in shapes.LEVELS if low - 1e-9 <= level <= high + 1e-9] or [low]
        return rng.choice(choices)
    return round(rng.uniform(low, high), 2)


def _pass_values(index, cfg, specs, rng):
    spec = specs[index % len(specs)] if specs else PassSpec()
    if cfg.rpm_mode == 'RANDOM':
        low, high = sorted((cfg.rpm_min, cfg.rpm_max))
        rpm = round(rng.uniform(low, high), 2)
    else:
        rpm = float(cfg.rpm)
    if cfg.track_mode == 'RANDOM':
        slope_max = min(abs(cfg.slope_max), MAX_SLOPE)
        slope = round(rng.uniform(-slope_max, slope_max), 4)
        low, high = sorted((cfg.track_y_min, cfg.track_y_max))
        track_y = rng.uniform(low, high)
    else:
        track_y, slope = cfg.track_y, cfg.track_slope
    if cfg.shape_mode == 'RANDOM':
        start = _random_level(rng, cfg)
        end = _random_level(rng, cfg) if rng.random() < cfg.transition_probability else start
    elif cfg.shape_mode == 'SEQUENCE':
        start, end = spec.level_start, spec.level_end
    else:
        start = end = shapes.clamp_level(cfg.level)
    rpm = spec.rpm if spec.rpm is not None else rpm
    track_y = spec.track_y if spec.track_y is not None else track_y
    slope = spec.slope if spec.slope is not None else slope
    track_y, slope = clamp_track(track_y, slope, cfg.aspect)
    return dict(rpm=float(rpm), level_start=float(start), level_end=float(end),
                track_y=round(track_y, 4), slope=round(slope, 4))


def track_v(entry, u, aspect):
    return entry['track_y'] + entry['slope'] * (u - aspect / 2)


def build_plan(cfg):
    """Schedule passes and the frame count; deterministic for a given config."""
    if cfg.fps < 1:
        raise ValueError('帧率须大于 0')
    if not 1.0 <= cfg.span_deg <= 90.0:
        raise ValueError('画面覆盖叶轮角度须在 1°～90° 之间')
    specs = parse_sequence(cfg.sequence) if cfg.shape_mode == 'SEQUENCE' else []
    rng = random.Random(int(cfg.seed))
    aspect = float(cfg.aspect)
    limit = cfg.passes if cfg.length_mode == 'PASSES' else None
    if limit is not None and limit < 1:
        raise ValueError('叶片划过次数须大于 0')
    if limit is None and cfg.duration_s <= 0:
        raise ValueError('时长须大于 0')
    passes, center, previous_exit = [], None, cfg.lead_in_s - _PASS_GAP_S
    while limit is None or len(passes) < limit:
        values = _pass_values(len(passes), cfg, specs, rng)
        speed = aspect * 6.0 * values['rpm'] / cfg.span_deg          # frame heights per second
        enter_v = track_v(values, aspect, aspect)
        exit_v = track_v(values, 0.0, aspect)
        right = max(shapes.extents(values['level_start'], enter_v)[1],
                    shapes.extents(values['level_end'], enter_v)[1]) + _EDGE_MARGIN
        left = max(shapes.extents(values['level_start'], exit_v)[0],
                   shapes.extents(values['level_end'], exit_v)[0]) + _EDGE_MARGIN
        u_enter, u_exit = aspect + right, -left
        if center is None:
            center = cfg.lead_in_s + (u_enter - aspect / 2) / speed
        else:
            center += 60.0 / (3.0 * passes[-1]['rpm'])
        t_enter = center - (u_enter - aspect / 2) / speed
        if t_enter < previous_exit + _PASS_GAP_S:
            center += previous_exit + _PASS_GAP_S - t_enter
            t_enter = previous_exit + _PASS_GAP_S
        if limit is None and t_enter >= cfg.duration_s:
            break
        t_exit = center + (aspect / 2 - u_exit) / speed
        values.update(index=len(passes), speed=round(speed, 6), t_center=round(center, 6),
                      t_enter=round(t_enter, 6), t_exit=round(t_exit, 6), u_enter=round(u_enter, 6),
                      u_exit=round(u_exit, 6))
        passes.append(values)
        previous_exit = t_exit
        if len(passes) > 100000:
            raise ValueError('叶片划过次数过多')
    if limit is None:
        duration = float(cfg.duration_s)
    else:
        duration = passes[-1]['t_exit'] + cfg.lead_out_s
    frames = max(1, int(math.ceil(duration * cfg.fps - 1e-9)))
    return dict(schema=SCHEMA, aspect=aspect, fps=int(cfg.fps), frames=frames, duration_s=round(frames / cfg.fps, 6),
                config=asdict(cfg), passes=passes)


def _smoothstep(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def state_at(plan, time_s):
    """Tip position and deflection level at a time; ``visible`` is False between passes."""
    aspect = plan['aspect']
    for entry in plan['passes']:
        if entry['t_enter'] <= time_s <= entry['t_exit']:
            u = aspect / 2 - entry['speed'] * (time_s - entry['t_center'])
            progress = (entry['u_enter'] - u) / (entry['u_enter'] - entry['u_exit'])
            low, high = TRANSITION_WINDOW
            weight = _smoothstep((progress - low) / (high - low))
            level = entry['level_start'] + (entry['level_end'] - entry['level_start']) * weight
            return dict(visible=True, pass_index=entry['index'], tip_u=u, tip_v=track_v(entry, u, aspect),
                        level=level, progress=progress, rpm=entry['rpm'])
    return dict(visible=False, pass_index=None, tip_u=None, tip_v=None, level=None, progress=None, rpm=None)


def frame_time(plan, frame):
    """Time of a 1-based frame number; frame 1 is t = 0."""
    return (frame - 1) / plan['fps']
