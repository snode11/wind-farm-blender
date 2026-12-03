"""Blade pass schedule of the T1 Down synthetic view.

Image coordinates are in frame heights: ``u`` runs right from the left edge
(0 to ``aspect``), ``v`` runs down from the top edge (0 to 1). Each pass moves the
blade tip from right to left along a straight track ``v = y + slope * (u - aspect/2)``
at constant speed. The rotor speed sets both the sweep speed, through the rotor
angle the frame width covers, and the interval to the next pass. The deflection
level is chosen before the blade enters the frame and stays fixed for the whole
pass; in view only the tip sways slightly (``tip_sway``, a lateral sine offset
fading out over ``shapes.TIP_SWAY_LENGTH`` below the tip). With the climb on,
a pass may leave the straight track while the tip crosses a window centred on the
vertical centre line: the blade, shape unchanged, moves up or down in stair
steps or saw teeth (:func:`climb_offset`).
"""
from bisect import bisect_left
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from itertools import pairwise, takewhile
import math
import random
import re

from . import shapes

SCHEMA = 'wfrl.down_synth.plan.v2'
DEFAULT_ASPECT = 2688 / 1520
# Lowest tower edge (frame heights from the top) and the track limits below it.
TOWER_BOTTOM_V = .236
TRACK_MIN_V = TOWER_BOTTOM_V + .02
TRACK_MAX_V = .97
MAX_SLOPE = .1
# Largest tip sway amplitude, frame heights.
MAX_TIP_SWAY = .02
# Tip climb near the vertical centre line: heights are given in pixels of the
# 1520-pixel-high full frame and stored in frame heights.
CLIMB_REFERENCE_PX = 1520
MAX_CLIMB_PX = 200
MAX_CLIMB_COUNT = 10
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
    sequence: str = '0, 3, 2'
    level_min: float = 0.0
    level_max: float = 4.0
    discrete_levels: bool = False
    tip_sway: float = .004               # tip sway amplitude in view, frame heights
    tip_sway_hz: float = 1.5
    track_mode: str = 'FIXED'            # FIXED or RANDOM
    track_y: float = .55
    track_slope: float = 0.0
    track_y_min: float = .35
    track_y_max: float = .75
    slope_max: float = .05
    climb: bool = False                  # tip climb while crossing the vertical centre line
    climb_shape: str = 'STEP'            # STEP or SAWTOOTH
    climb_direction: str = 'RANDOM'      # UP, DOWN or RANDOM per pass
    climb_px_min: float = 10.0           # climb height range, pixels of the 1520-pixel-high frame
    climb_px_max: float = 40.0
    climb_width: float = .4              # centred window, fraction of the frame width
    climb_count: int = 1                 # stair steps or saw teeth
    climb_probability: float = 1.0       # share of passes that climb
    seed: int = 1
    aspect: float = DEFAULT_ASPECT


@dataclass
class PassSpec:
    level: float = None
    track_y: float = None
    slope: float = None
    rpm: float = None
    tokens: dict = field(default_factory=dict)


_NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)'
_TOKEN = re.compile(rf'^(?P<d0>{_NUMBER})(?:@(?P<y>{_NUMBER}))?'
                    rf'(?:/(?P<k>{_NUMBER}))?(?:[rR](?P<rpm>{_NUMBER}))?$')


def _validate_rpm(value, label):
    try:
        in_range = .5 <= float(value) <= 40
    except (TypeError, ValueError, OverflowError):
        in_range = False
    if not in_range:
        raise ValueError(f'{label}须在 0.5～40 rpm 之间')


def parse_sequence(text):
    """Pass specs from ``"0, 3, 2@0.5/-0.05r12"``.

    Each item is one ``level`` per pass with optional ``@track_y``, ``/slope``
    and ``r<rpm>``; items are separated by commas, semicolons or spaces. The
    level of a pass is fixed before the blade enters the frame.
    """
    text = re.sub(r'\s*([>@/])\s*', r'\1', str(text or '').strip())
    specs = []
    for item in filter(None, re.split(r'[,，;；\s]+', text)):
        if '>' in item:
            raise ValueError(f'形态只在叶片入画前改变，不能在一次划过中途切换：“{item}”；'
                             '请把 a>b 写成相邻两次划过 a, b')
        match = _TOKEN.match(item)
        if not match:
            raise ValueError(f'无法识别的形态序列项“{item}”；格式如 0、3、2@0.5/-0.05r12')
        values = {key: float(value) for key, value in match.groupdict().items() if value is not None}
        if not 0.0 <= values['d0'] <= shapes.MAX_LEVEL:
            raise ValueError(f'形态值须在 0～{shapes.MAX_LEVEL:g} 之间：“{item}”')
        if 'y' in values and not 0.0 <= values['y'] <= 1.0:
            raise ValueError(f'轨迹高度须在 0～1 之间：“{item}”')
        if 'k' in values and abs(values['k']) > MAX_SLOPE + 1e-9:
            raise ValueError(f'轨迹斜率绝对值不能超过 {MAX_SLOPE:g}：“{item}”')
        if 'rpm' in values:
            _validate_rpm(values['rpm'], f'序列项“{item}”的转速')
        specs.append(PassSpec(values['d0'], values.get('y'), values.get('k'), values.get('rpm'), values))
    if not specs:
        raise ValueError('形态序列为空')
    return specs


def clamp_track(track_y, slope, aspect=DEFAULT_ASPECT, climb=0.0):
    """Fit the four-decimal track and its signed climb between the vertical limits."""
    slope = round(max(-MAX_SLOPE, min(MAX_SLOPE, float(slope))), 4)
    half_rise = abs(slope) * aspect / 2
    low = math.ceil((TRACK_MIN_V + half_rise - min(0.0, climb)) * 10000) / 10000
    high = math.floor((TRACK_MAX_V - half_rise - max(0.0, climb)) * 10000) / 10000
    return max(low, min(high, round(float(track_y), 4))), slope


def _rounded_uniform(rng, low, high):
    return max(low, min(high, round(rng.uniform(low, high), 2)))


def _random_level(rng, cfg):
    low, high = sorted((shapes.clamp_level(cfg.level_min), shapes.clamp_level(cfg.level_max)))
    if cfg.discrete_levels:
        choices = [level for level in shapes.LEVELS if low <= level <= high]
        if not choices:
            choices = [min(shapes.LEVELS, key=lambda level: max(low - level, level - high))]
        return rng.choice(choices)
    return _rounded_uniform(rng, low, high)


def _pass_values(index, cfg, specs, rng):
    spec = specs[index % len(specs)] if specs else PassSpec()
    if cfg.rpm_mode == 'RANDOM':
        low, high = sorted((float(cfg.rpm_min), float(cfg.rpm_max)))
        rpm = _rounded_uniform(rng, low, high)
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
        level = _random_level(rng, cfg)
    elif cfg.shape_mode == 'SEQUENCE':
        level = spec.level
    else:
        level = shapes.clamp_level(cfg.level)
    phase = rng.random()
    rpm = spec.rpm if spec.rpm is not None else rpm
    track_y = spec.track_y if spec.track_y is not None else track_y
    slope = spec.slope if spec.slope is not None else slope
    return dict(rpm=float(rpm), level=float(level), track_y=track_y, slope=slope,
                sway_phase=round(phase, 6))


def track_v(entry, u, aspect):
    return entry['track_y'] + entry['slope'] * (u - aspect / 2)


def climb_profile(shape, count, p):
    """Climb share (0 to 1) at progress ``p`` through the window, in the direction of travel.

    ``STEP`` climbs in ``count`` stair steps to the full height and descends the
    same way (``count`` = 1 is a single raised plateau); ``SAWTOOTH`` repeats
    ``count`` teeth that rise linearly and drop back at once. Outside 0 ≤ p < 1 it is 0.
    """
    if not 0.0 <= p < 1.0:
        return 0.0
    count = max(1, int(count))
    if shape == 'SAWTOOTH':
        return (p * count) % 1.0
    bins = 2 * count - 1
    index = min(int(p * bins), bins - 1)
    return (min(index, bins - 1 - index) + 1) / count


def climb_offset(entry, u, aspect):
    """Vertical tip offset of a pass at ``u`` (frame heights, down positive); 0 without a climb."""
    height = entry.get('climb', 0.0)
    if not height:
        return 0.0
    half = entry['climb_width'] * aspect / 2
    p = (aspect / 2 + half - u) / (2 * half)
    return height * climb_profile(entry['climb_shape'], entry['climb_count'], p)


def _climb_values(cfg, rng):
    """Per-pass climb: signed height in frame heights (up negative), shape, count and window."""
    values = dict(climb=0.0, climb_shape=cfg.climb_shape, climb_count=int(cfg.climb_count),
                  climb_width=float(cfg.climb_width))
    if not cfg.climb:
        return values
    # The draws always happen, so the probability does not shift the sequence of later passes.
    chance, size, side = rng.random(), rng.random(), rng.random()
    if chance >= cfg.climb_probability:
        return values
    low, high = sorted((cfg.climb_px_min, cfg.climb_px_max))
    pixels = low + (high - low) * size
    direction = cfg.climb_direction if cfg.climb_direction in ('UP', 'DOWN') else ('UP' if side < .5 else 'DOWN')
    values['climb'] = round((-pixels if direction == 'UP' else pixels) / CLIMB_REFERENCE_PX, 6)
    return values


def _pass_bounds(entry, aspect, padding):
    """Tip positions that clear the right edge on entry and the left edge on exit."""
    level, slope = entry['level'], entry['slope']
    if slope:
        # Climb is confined to the frame. An upward-sloping track outside an edge
        # can expose more rows, up to the reach of the entire strip on that side.
        full_left, full_right = shapes.extents(level)
        enter_v = track_v(entry, aspect, aspect) + min(0.0, slope) * (full_left + padding)
        exit_v = track_v(entry, 0.0, aspect) - max(0.0, slope) * (full_right + padding)
        left = shapes.extents(level, enter_v)[0]
        right = shapes.extents(level, exit_v)[1]
    else:
        left, right = shapes.extents(level, entry['track_y'])
    return aspect + left + padding, -right - padding


def build_plan(cfg):
    """Schedule passes and the frame count; deterministic for a given config."""
    if cfg.fps < 1:
        raise ValueError('帧率须大于 0')
    _validate_rpm(cfg.rpm, '转速')
    _validate_rpm(cfg.rpm_min, '最小转速')
    _validate_rpm(cfg.rpm_max, '最大转速')
    if not 1.0 <= cfg.span_deg <= 90.0:
        raise ValueError('画面覆盖叶轮角度须在 1°～90° 之间')
    if not 0.0 <= cfg.tip_sway <= MAX_TIP_SWAY:
        raise ValueError(f'叶尖摆动幅度须在 0～{MAX_TIP_SWAY:g} 之间')
    if cfg.tip_sway_hz < 0:
        raise ValueError('叶尖摆动频率不能为负')
    if cfg.climb:
        if cfg.climb_shape not in ('STEP', 'SAWTOOTH'):
            raise ValueError('爬升轨迹须为台阶或锯齿')
        if not (0.0 <= cfg.climb_px_min <= MAX_CLIMB_PX and 0.0 <= cfg.climb_px_max <= MAX_CLIMB_PX):
            raise ValueError(f'爬升高度须在 0～{MAX_CLIMB_PX} 像素之间')
        if not .02 <= cfg.climb_width <= 1.0:
            raise ValueError('爬升区间须在画面宽度的 0.02～1 之间')
        if not 1 <= int(cfg.climb_count) <= MAX_CLIMB_COUNT:
            raise ValueError(f'台阶数或齿数须在 1～{MAX_CLIMB_COUNT} 之间')
        if not 0.0 <= cfg.climb_probability <= 1.0:
            raise ValueError('爬升概率须在 0～1 之间')
    specs = parse_sequence(cfg.sequence) if cfg.shape_mode == 'SEQUENCE' else []
    rng = random.Random(int(cfg.seed))
    # Climb draws are independent of the other per-pass choices.
    climb_rng = random.Random(int(cfg.seed) * 7919 + 104729)
    aspect = float(cfg.aspect)
    limit = cfg.passes if cfg.length_mode == 'PASSES' else None
    if limit is not None and limit < 1:
        raise ValueError('叶片划过次数须大于 0')
    if limit is None and cfg.duration_s <= 0:
        raise ValueError('时长须大于 0')
    passes, center, previous_exit = [], None, cfg.lead_in_s - _PASS_GAP_S
    while limit is None or len(passes) < limit:
        values = _pass_values(len(passes), cfg, specs, rng)
        values.update(_climb_values(cfg, climb_rng))
        values['track_y'], values['slope'] = clamp_track(values['track_y'], values['slope'], aspect, values['climb'])
        speed = round(aspect * 6.0 * values['rpm'] / cfg.span_deg, 6)
        # Both times in the tip displacement are stored to the nearest microsecond.
        padding = cfg.tip_sway + _EDGE_MARGIN + speed * 1e-6
        u_enter, u_exit = _pass_bounds(values, aspect, padding)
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
        values.update(index=len(passes), speed=speed, t_center=round(center, 6),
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


def _segment_frames(segments, entry):
    """Inclusive frame limits of the original segment, including passes joined more than once."""
    if 'segment_frames' in entry:
        return entry['segment_frames']
    segment = segments[entry['segment']]
    return segment['frame_start'], segment['frame_end']


def _segment_window(plan, entry):
    """Half-open time range of the pass's segment, unbounded for a standalone plan."""
    segments = plan.get('segments')
    if not segments:
        return -math.inf, math.inf
    first, last = _segment_frames(segments, entry)
    return frame_time(plan, first), last / plan['fps']


def readout_passes(plan, start, end, segment=None):
    """Passes overlapping a row readout, with inclusive times inside their own segment."""
    passes = plan['passes']
    first = bisect_left(passes, start, key=lambda entry: entry['t_exit'])
    for index in range(first, len(passes)):
        entry = passes[index]
        if entry['t_enter'] > end:
            break
        if plan.get('segments') and segment is not None and entry['segment'] != segment:
            continue
        lo, hi = _segment_window(plan, entry)
        lo = max(start, entry['t_enter'], lo)
        hi = min(end, entry['t_exit'], math.nextafter(hi, -math.inf))
        if lo <= hi:
            yield entry, lo, hi


def pass_pose(plan, entry, time_s):
    """Tip translation, lateral sway and climb for a sample of a known pass."""
    aspect, config = plan['aspect'], plan['config']
    amplitude = entry.get('tip_sway', config.get('tip_sway', 0.0))
    frequency = entry.get('tip_sway_hz', config.get('tip_sway_hz', 0.0))
    u = aspect / 2 - entry['speed'] * (time_s - entry['t_center'])
    sway = amplitude * math.sin(2 * math.pi * (frequency * (time_s - entry['t_enter']) + entry['sway_phase']))
    climb = climb_offset(entry, u, aspect)
    return u, track_v(entry, u, aspect) + climb, sway, climb


@dataclass(frozen=True)
class TimeIndex:
    exits: tuple
    ordered: bool


def time_index(plan):
    """Index for repeated queries while the pass order and time bounds stay unchanged."""
    passes = plan['passes']
    ordered = all(a['t_enter'] <= b['t_enter'] and a['t_exit'] <= b['t_exit'] for a, b in pairwise(passes))
    return TimeIndex(tuple(p['t_exit'] for p in passes), ordered)


def _candidates(passes, time_s, index, in_view=False):
    if index is None or not index.ordered:
        return passes
    first = bisect_left(index.exits, time_s)
    candidates = map(passes.__getitem__, range(first, len(passes)))
    return takewhile(lambda p: p['t_enter'] <= time_s, candidates) if in_view else candidates


def state_at(plan, time_s, index=None):
    """Tip position, deflection level and tip sway at a time; ``visible`` is False between passes.

    ``tip_sway`` is the lateral offset of the tip point (frame heights, right positive);
    the outline bends by it over ``shapes.TIP_SWAY_LENGTH`` below the tip.
    """
    for entry in _candidates(plan['passes'], time_s, index, in_view=True):
        if entry['t_enter'] <= time_s <= entry['t_exit']:
            start, end = _segment_window(plan, entry)
            if not start <= time_s < end:
                continue
            u, v, sway, climb = pass_pose(plan, entry, time_s)
            progress = (entry['u_enter'] - u) / (entry['u_enter'] - entry['u_exit'])
            return dict(visible=True, time_s=time_s, pass_index=entry['index'], tip_u=u, tip_v=v,
                        level=entry['level'], tip_sway=sway, climb=climb, progress=progress, rpm=entry['rpm'])
    return dict(visible=False, time_s=time_s, pass_index=None, tip_u=None, tip_v=None, level=None, tip_sway=None, climb=None,
                progress=None, rpm=None)


def frame_time(plan, frame):
    """Time of a 1-based frame number; frame 1 is t = 0."""
    return (frame - 1) / plan['fps']


def pass_at_or_after(plan, time_s, index=None):
    """Index of the pass in view at ``time_s`` or the next one to enter; the last pass after the end."""
    passes = plan['passes']
    for entry in _candidates(passes, time_s, index):
        if time_s <= entry['t_exit'] and time_s < _segment_window(plan, entry)[1]:
            return entry['index']
    return passes[-1]['index'] if passes else 0


def background_index(pass_index, count, mode, seed=0, fixed=0):
    """Background of a pass among ``count``: ``FIXED`` keeps ``fixed``, ``SEQUENCE`` cycles, ``RANDOM`` draws."""
    if count <= 1:
        return 0
    if mode == 'SEQUENCE':
        return pass_index % count
    if mode == 'RANDOM':
        return random.Random(int(seed) * 100003 + int(pass_index)).randrange(count)
    return min(max(int(fixed), 0), count - 1)


def _shift_time(time_s, frame_offset, fps, segment_offset):
    """Shift frame boundaries exactly and nominal pass times from their segment's microsecond clock."""
    frame = round(time_s * fps)
    if time_s == frame / fps:
        return (frame_offset + frame) / fps
    if segment_offset:
        time_s = round(time_s - segment_offset / fps, 6)
    return (frame_offset + segment_offset) / fps + time_s


def concat_plans(plans):
    """Join plans end to end, retaining the original segments and their settings.

    PASSES segments meet between passes. A DURATION segment cuts off any pass
    still in progress at its exclusive end on the frame clock.
    """
    if not plans:
        raise ValueError('没有可拼接的计划')
    first = plans[0]
    fps, aspect = first['fps'], first['aspect']
    passes, segments, frames = [], [], 0
    for sub in plans:
        if sub['fps'] != fps or abs(sub['aspect'] - aspect) > 1e-9:
            raise ValueError('拼接的计划帧率或画面宽高比不一致')
        sub_segments = sub.get('segments') or [
            dict(frame_start=1, frame_end=sub['frames'], passes=[0, len(sub['passes']) - 1])]
        config = sub['config']
        pass_offset = len(passes)
        for segment in sub_segments:
            index = len(segments)
            start = frames + segment['frame_start']
            first_pass, last_pass = segment['passes']
            segments.append(dict(deepcopy(segment), index=index, frame_start=start,
                                 frame_end=frames + segment['frame_end'], t_start=(start - 1) / fps,
                                 passes=[pass_offset + first_pass, pass_offset + last_pass]))
            for entry in sub['passes'][first_pass:last_pass + 1]:
                joined = dict(entry)
                first_frame, last_frame = entry.get('segment_frames', (segment['frame_start'], segment['frame_end']))
                if 'segment_frames' in entry:
                    joined['segment_frames'] = [frames + first_frame, frames + last_frame]
                for key in ('t_enter', 't_center', 't_exit'):
                    joined[key] = _shift_time(entry[key], frames, fps, first_frame - 1)
                joined.update(t_exit=min(joined['t_exit'], (frames + last_frame) / fps), index=len(passes),
                              segment=index, tip_sway=entry.get('tip_sway', config['tip_sway']),
                              tip_sway_hz=entry.get('tip_sway_hz', config['tip_sway_hz']))
                passes.append(joined)
        frames += sub['frames']
    return dict(schema=SCHEMA, aspect=aspect, fps=fps, frames=frames, duration_s=frames / fps,
                config=dict(first['config']), passes=passes, segments=segments)
