"""Blender scene of the T1 Down synthetic view and its per-frame update.

Everything lies in one image plane seen by an orthographic camera, with
unlit (emission) materials, so the output matches the 2D layout exactly:
ground, blade shadow, tower, blade, then weather overlays, glare and the
on-screen text. Scene lights (the rectangular fill light and local strong
lights) are evaluated per pixel in the shared look node group. Image
coordinates ``(u, v)`` in frame heights map to world ``(u - aspect/2, 0.5 - v)``.
A ``frame_change_pre`` handler samples the blade at the current subframe.
During rendering, the segment, background and overlays follow the output frame.
The ground comes from a list of backgrounds (procedural texture or image);
:func:`generate_ground` shows one of them.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import math
import os

import bpy
import numpy as np

from . import plan as planning
from . import geometry, shapes, textures

SCENE_KEY = 'wfrl_down_synth'
PLAN_KEY = 'wfrl_down_synth_plan'
ASPECT_KEY = 'wfrl_down_synth_aspect'
VERSION_KEY = 'wfrl_down_synth_version'
SCENE_VERSION = 5
SCENE_NAME = 'WFRL Down 仿真画面'
PREFIX = 'WFRL_Synth_'
TOWER_LEFT_U = .902
TOWER_CORNER_R = .04
TOWER_BOTTOM_RIGHT_V = .185
RAIN_SLOTS, SNOW_SLOTS, DROP_SLOTS = 700, 500, 40
SPOT_SLOTS = 4
_Z = dict(ground=0.0, shadow=.005, tower=.01, rim=.011, blade=.02, fog=.03, rain=.031, snow=.032, drops=.033,
          glare=.0335, noise=.034, vignette=.035, text=.04)
WEEKDAYS = ('星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日')
WEEKDAYS_EN = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')
_CJK_FONTS = ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/msyh.ttf', 'C:/Windows/Fonts/simhei.ttf',
              '/System/Library/Fonts/PingFang.ttc', '/System/Library/Fonts/STHeiti Medium.ttc',
              '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc')
_PLAN_CACHE = {}
_RENDER_FRAMES = {}
_QUIET = [0]
SHOWN_BACKGROUND_KEY = 'wfrl_down_synth_background_shown'
_TEXTURE_KEY = 'wfrl_down_synth_texture'
_GROUND_FIT = 'BackgroundFit'
# Segment of a recorded plan whose settings are applied.
SEGMENT_KEY = '_wfrl_segment_applied'
GROUND_HEIGHT = 1520
# Settings not carried by snapshots or copies: UI selections and the legacy single background.
_LOCAL_SETTINGS = {'rna_type', 'spot_index'}


@contextmanager
def quiet():
    """Set settings without running their update callbacks (plan rebuild, look refresh)."""
    _QUIET[0] += 1
    try:
        yield
    finally:
        _QUIET[0] -= 1


def is_quiet():
    return _QUIET[0] > 0


def _plain(value):
    return list(value) if hasattr(value, '__len__') and not isinstance(value, str) else value


def _group_dict(group):
    out = {}
    for prop in group.bl_rna.properties:
        key = prop.identifier
        if key in _LOCAL_SETTINGS or prop.type == 'POINTER':
            continue
        if prop.type == 'COLLECTION':
            out[key] = [_group_dict(item) for item in getattr(group, key)]
        else:
            out[key] = _plain(getattr(group, key))
    return out


def settings_dict(settings, exclude=()):
    """Every setting as plain JSON values, collections as lists of dicts."""
    return {key: value for key, value in _group_dict(settings).items() if key not in exclude}


def _apply_group(group, values):
    for key, value in values.items():
        prop = group.bl_rna.properties.get(key)
        if prop is None or prop.is_readonly and prop.type != 'COLLECTION' or key in _LOCAL_SETTINGS:
            continue
        if prop.type == 'COLLECTION':
            items = getattr(group, key)
            items.clear()
            for item_values in value:
                _apply_group(items.add(), item_values)
            continue
        try:
            setattr(group, key, tuple(value) if isinstance(value, list) else value)
        except (TypeError, ValueError, AttributeError):
            pass


def apply_settings(settings, values):
    """Write a :func:`settings_dict` back without update callbacks."""
    with quiet():
        _apply_group(settings, values)
    if 'backgrounds' in values:
        # An index identifies an item only within its own background list.
        settings.id_data.pop(SHOWN_BACKGROUND_KEY, None)


def is_synth(scene):
    return scene is not None and bool(scene.get(SCENE_KEY))


def srgb_to_linear(value):
    value = value / 255.0 if value > 1.0 else value
    return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4


def _linear(color):
    return tuple(srgb_to_linear(channel) for channel in color[:3]) + (1.0,)


def aspect_of(scene):
    """Frame aspect fixed when the scene is built; export sizes do not change the layout."""
    stored = scene.get(ASPECT_KEY)
    if stored:
        return float(stored)
    render = scene.render
    return render.resolution_x / render.resolution_y


def _world(u, v, z, aspect):
    return (u - aspect / 2, .5 - v, z)


# ----------------------------------------------------------------------------- node helpers

def _socket(sockets, name, kind=None):
    for socket in sockets:
        if socket.name == name and (kind is None or socket.type == kind) and socket.enabled:
            return socket
    for socket in sockets:
        if socket.name == name and (kind is None or socket.type == kind):
            return socket
    raise KeyError(name)


class _Nodes:
    def __init__(self, tree):
        self.tree, self.nodes, self.links = tree, tree.nodes, tree.links

    def node(self, kind, name=None, **settings):
        node = self.nodes.new(kind)
        if name:
            node.name = node.label = name
        for key, value in settings.items():
            setattr(node, key, value)
        return node

    def link(self, output, input_):
        self.links.new(output, input_)

    def value(self, name, default):
        node = self.node('ShaderNodeValue', name)
        node.outputs[0].default_value = default
        return node.outputs[0]

    def math(self, operation, a, b=None, clamp=False):
        node = self.node('ShaderNodeMath', operation=operation, use_clamp=clamp)
        for socket, value in zip(node.inputs, (a, b)):
            if value is None:
                continue
            if isinstance(value, (int, float)):
                socket.default_value = value
            else:
                self.link(value, socket)
        return node.outputs[0]

    def mix_color(self, factor, a, b, blend='MIX'):
        node = self.node('ShaderNodeMix', data_type='RGBA', blend_type=blend)
        for name, value in (('Factor', factor), ('A', a), ('B', b)):
            socket = _socket(node.inputs, name, 'VALUE' if name == 'Factor' else 'RGBA')
            if isinstance(value, (int, float)):
                socket.default_value = value
            elif isinstance(value, tuple):
                socket.default_value = value
            else:
                self.link(value, socket)
        return _socket(node.outputs, 'Result', 'RGBA')

    def smoothstep(self, value, low, high):
        node = self.node('ShaderNodeMapRange', data_type='FLOAT', interpolation_type='SMOOTHSTEP', clamp=True)
        for name, item in (('Value', value), ('From Min', low), ('From Max', high)):
            socket = _socket(node.inputs, name, 'VALUE')
            if isinstance(item, (int, float)):
                socket.default_value = item
            else:
                self.link(item, socket)
        return _socket(node.outputs, 'Result', 'VALUE')

    def attribute(self, name):
        node = self.node('ShaderNodeAttribute', attribute_type='GEOMETRY', attribute_name=name)
        return _socket(node.outputs, 'Factor')

    def uv(self):
        node = self.node('ShaderNodeTexCoord')
        separate = self.node('ShaderNodeSeparateXYZ')
        self.link(node.outputs['UV'], separate.inputs[0])
        return separate.outputs[0], separate.outputs[1], node.outputs['UV']


LOOK_VERSION = 4


def _rotated(n, u, v, cu, cv, cos, sin):
    """Coordinates of (u, v) in a frame centred at (cu, cv) and rotated by the given angle."""
    du, dv = n.math('SUBTRACT', u, cu), n.math('SUBTRACT', v, cv)
    a = n.math('ADD', n.math('MULTIPLY', du, cos), n.math('MULTIPLY', dv, sin))
    b = n.math('SUBTRACT', n.math('MULTIPLY', dv, cos), n.math('MULTIPLY', du, sin))
    return a, b


def _versioned_group(name):
    group = bpy.data.node_groups.get(name)
    if group is not None and group.get('wfrl_version') == LOOK_VERSION:
        return group, False
    # A material in another scene can still use the group with the original name.
    for candidate in bpy.data.node_groups:
        if candidate.get('wfrl_synth_group') == name and candidate.get('wfrl_version') == LOOK_VERSION:
            return candidate, False
    if group is not None and group.users == 0 and group.library is None:
        bpy.data.node_groups.remove(group)
    group = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    group['wfrl_synth_group'] = name
    group['wfrl_version'] = LOOK_VERSION
    return group, True


def _lights_group():
    """Per-pixel scene light from the world position.

    FillMask is the soft rectangle shared by all receivers. Fill includes the
    ground illuminance, Spots sums the local lights and Glare is their lens halo.
    Every parameter is a named Value node written by :func:`apply_lights`.
    """
    group, created = _versioned_group(PREFIX + 'Lights')
    if not created:
        return group
    for socket in ('Fill', 'Spots', 'Glare', 'FillMask'):
        group.interface.new_socket(socket, in_out='OUTPUT', socket_type='NodeSocketFloat')
    n = _Nodes(group)
    outputs = n.node('NodeGroupOutput')
    geometry = n.node('ShaderNodeNewGeometry')
    position = n.node('ShaderNodeSeparateXYZ')
    n.link(geometry.outputs['Position'], position.inputs[0])
    u = n.math('ADD', position.outputs[0], n.math('MULTIPLY', n.value('Aspect', 16 / 9), .5))
    v = n.math('SUBTRACT', .5, position.outputs[1])

    a, b = _rotated(n, u, v, n.value('Fill_U', 1.0), n.value('Fill_V', .4), n.value('Fill_Cos', 1.0),
                    n.value('Fill_Sin', 0.0))
    soft = n.value('Fill_Soft', .05)
    neg_soft = n.math('MULTIPLY', soft, -1.0)
    inside = None
    for coordinate, half in ((a, n.value('Fill_HalfW', .5)), (b, n.value('Fill_HalfH', .3))):
        edge = n.math('SUBTRACT', n.math('ABSOLUTE', coordinate), half)
        mask = n.math('SUBTRACT', 1.0, n.smoothstep(edge, neg_soft, soft))
        inside = mask if inside is None else n.math('MULTIPLY', inside, mask)
    n.link(inside, outputs.inputs['FillMask'])
    n.link(n.math('MULTIPLY', inside, n.value('Fill_Amount', 0.0)), outputs.inputs['Fill'])

    spots = glare = None
    for index in range(SPOT_SLOTS):
        key = f'Spot{index}_'
        a, b = _rotated(n, u, v, n.value(key + 'U', 0.0), n.value(key + 'V', 0.0), n.value(key + 'Cos', 1.0),
                        n.value(key + 'Sin', 0.0))
        ea = n.math('DIVIDE', a, n.value(key + 'RU', .05))
        eb = n.math('DIVIDE', b, n.value(key + 'RV', .05))
        radius = n.math('SQRT', n.math('ADD', n.math('MULTIPLY', ea, ea), n.math('MULTIPLY', eb, eb)))
        core = n.math('SUBTRACT', 1.0, n.smoothstep(radius, n.value(key + 'Core', .3), 1.0))
        spot = n.math('MULTIPLY', core, n.value(key + 'Amount', 0.0))
        distance2 = n.math('ADD', n.math('MULTIPLY', a, a), n.math('MULTIPLY', b, b))
        halo_r = n.value(key + 'HaloR', .1)
        halo = n.math('EXPONENT', n.math('DIVIDE', n.math('MULTIPLY', distance2, -1.0),
                                         n.math('MULTIPLY', halo_r, halo_r)))
        halo = n.math('MULTIPLY', halo, n.value(key + 'Halo', 0.0))
        spots = spot if spots is None else n.math('ADD', spots, spot)
        glare = halo if glare is None else n.math('ADD', glare, halo)
    n.link(spots, outputs.inputs['Spots'])
    n.link(glare, outputs.inputs['Glare'])
    return group


def _lights(n):
    node = n.node('ShaderNodeGroup', 'Lights')
    node.node_tree = _lights_group()
    return node


def _look_group():
    """Shared imaging look: saturation, contrast, tint and exposure including the scene lights.

    The blade has its own ambient gain. Rain, snow and lens drops use the
    global ambient gain and a share of the blade's local fill and spot light.
    """
    group, created = _versioned_group(PREFIX + 'Look')
    if not created:
        return group
    group.interface.new_socket('Color', in_out='INPUT', socket_type='NodeSocketColor')
    for socket in ('Ground', 'Blade', 'Tower', 'Weather'):
        group.interface.new_socket(socket, in_out='INPUT', socket_type='NodeSocketFloat')
    group.interface.new_socket('Color', in_out='OUTPUT', socket_type='NodeSocketColor')
    n = _Nodes(group)
    inputs, outputs = n.node('NodeGroupInput'), n.node('NodeGroupOutput')
    color = inputs.outputs['Color']
    luma = n.node('ShaderNodeVectorMath', 'Rec.709 Luma', operation='DOT_PRODUCT')
    n.link(color, luma.inputs[0])
    luma.inputs[1].default_value = (.2126, .7152, .0722)
    saturated = n.mix_color(n.value('Saturation', 1.0), luma.outputs['Value'], color)
    saturated.node.clamp_factor = False
    contrast = n.node('ShaderNodeBrightContrast')
    n.link(saturated, _socket(contrast.inputs, 'Color'))
    n.link(n.value('Contrast', 0.0), _socket(contrast.inputs, 'Contrast'))
    tint = n.node('ShaderNodeRGB', 'Tint')
    tint.outputs[0].default_value = (1, 1, 1, 1)

    lights = _lights(n)
    ground, blade, tower = inputs.outputs['Ground'], inputs.outputs['Blade'], inputs.outputs['Tower']
    spots = lights.outputs['Spots']
    base = n.math('ADD', n.math('MULTIPLY', n.value('Gain', 1.0), n.math('SUBTRACT', 1.0, blade)),
                  n.math('MULTIPLY', n.value('BladeGain', 1.0), blade))
    exposure = n.math('ADD', base, n.math('MULTIPLY', ground, n.math('ADD', lights.outputs['Fill'], spots)))
    weather = n.math('MULTIPLY', inputs.outputs['Weather'], n.value('WeatherLight', 1.0))
    blade_light = n.math('ADD', n.math('MULTIPLY', lights.outputs['FillMask'], n.value('BladeFill', 0.0)), spots)
    tower_light = n.math('ADD', n.math('MULTIPLY', lights.outputs['FillMask'], n.value('TowerFill', 0.0)), spots)
    exposure = n.math('ADD', exposure, n.math('MULTIPLY', n.math('ADD', blade, weather), blade_light))
    exposure = n.math('ADD', exposure, n.math('MULTIPLY', tower, tower_light))
    gain = n.node('ShaderNodeCombineColor', 'GainColor')
    for socket in gain.inputs:
        n.link(exposure, socket)
    scaled = n.mix_color(1.0, tint.outputs[0], gain.outputs[0], 'MULTIPLY')
    result = n.mix_color(1.0, contrast.outputs[0], scaled, 'MULTIPLY')
    n.link(result, outputs.inputs[0])
    return group


def _material(name, *, blended=False):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    material.node_tree.nodes.clear()
    material.surface_render_method = 'BLENDED' if blended else 'DITHERED'
    return material, _Nodes(material.node_tree)


def _emit(n, color, alpha=None, look=True, lit=None):
    """Emit color with optional alpha. The lit mapping sets the Ground, Blade, Tower and Weather look inputs."""
    if look:
        group = n.node('ShaderNodeGroup')
        group.node_tree = _look_group()
        for key, value in (lit or {}).items():
            group.inputs[key].default_value = value
        if isinstance(color, tuple):
            group.inputs[0].default_value = color
        else:
            n.link(color, group.inputs[0])
        color = group.outputs[0]
    emission = n.node('ShaderNodeEmission')
    if isinstance(color, tuple):
        emission.inputs['Color'].default_value = color
    else:
        n.link(color, emission.inputs['Color'])
    output = n.node('ShaderNodeOutputMaterial')
    if alpha is None:
        n.link(emission.outputs[0], output.inputs['Surface'])
        return
    mix = n.node('ShaderNodeMixShader')
    transparent = n.node('ShaderNodeBsdfTransparent')
    if isinstance(alpha, (int, float)):
        mix.inputs[0].default_value = alpha
    else:
        n.link(alpha, mix.inputs[0])
    n.link(transparent.outputs[0], mix.inputs[1])
    n.link(emission.outputs[0], mix.inputs[2])
    n.link(mix.outputs[0], output.inputs['Surface'])


def _image_material(name, image, lit=None):
    material, n = _material(name)
    texture = n.node('ShaderNodeTexImage', 'Image', image=image, interpolation='Linear', extension='EXTEND')
    _emit(n, texture.outputs['Color'], lit=lit)
    return material


def _blade_material():
    material, n = _material(PREFIX + 'Blade')
    s, lat = n.attribute('s'), n.attribute('lat')
    band, band_mix, highlight = n.attribute('band'), n.attribute('band_mix'), n.attribute('highlight')
    low, high = _linear((100, 121, 134)), _linear((206, 211, 217))
    base = n.mix_color(highlight, low, high)
    # Lighter leading edge on the left, darker trailing side on the right.
    edge = n.math('POWER', n.math('SUBTRACT', 1.0, lat), 6.0)
    base = n.mix_color(n.math('MULTIPLY', edge, .22), base, _linear((215, 220, 226)))
    base = n.mix_color(n.math('MULTIPLY', lat, .16), base, _linear((70, 84, 95)))
    noise = n.node('ShaderNodeTexNoise', noise_dimensions='3D')
    _socket(noise.inputs, 'Scale').default_value = 6.0
    base = n.mix_color(.05, base, noise.outputs['Color'], 'OVERLAY')
    red = n.math('ADD', n.math('LESS_THAN', band, shapes.TIP_BANDS[0]),
                 n.math('MULTIPLY', n.math('GREATER_THAN', band, shapes.TIP_BANDS[1]),
                        n.math('LESS_THAN', band, shapes.TIP_BANDS[2])))
    white = n.math('MULTIPLY', n.math('GREATER_THAN', band, shapes.TIP_BANDS[0]),
                   n.math('LESS_THAN', band, shapes.TIP_BANDS[1]))
    white_paint = n.node('ShaderNodeRGB', 'WhitePaint').outputs[0]
    white_paint.default_value = _linear((232, 234, 236))
    luminance = n.node('ShaderNodeRGBToBW')
    n.link(white_paint, luminance.inputs[0])
    ir_red = n.math('MULTIPLY', luminance.outputs[0], n.value('IRRedLevel', .85))
    red_paint = n.mix_color(n.value('IRMode', 0.0), _linear((196, 28, 36)), ir_red)
    colored = n.mix_color(n.math('MULTIPLY', red, band_mix), base, red_paint)
    colored = n.mix_color(n.math('MULTIPLY', white, band_mix), colored, white_paint)
    del s
    _emit(n, colored, lit=dict(Blade=1.0))
    return material


def _shadow_material():
    """Blade shadow cast by the fill light: removes the fill share of the ground brightness."""
    material, n = _material(PREFIX + 'Shadow', blended=True)
    lights = _lights(n).outputs
    other = n.math('ADD', n.value('Gain', 1.0), lights['Spots'])
    share = n.math('DIVIDE', lights['Fill'], n.math('ADD', lights['Fill'], other))
    lat = n.attribute('lat')
    edge = n.smoothstep(n.math('MINIMUM', lat, n.math('SUBTRACT', 1.0, lat)), 0.0, .08)
    alpha = n.math('MULTIPLY', n.math('MULTIPLY', share, edge), n.value('Strength', 0.0), clamp=True)
    _emit(n, (0.0, 0.0, 0.0, 1.0), alpha, look=False)
    return material


def _glare_material():
    """Lens halo around the local strong lights."""
    material, n = _material(PREFIX + 'Glare', blended=True)
    alpha = n.math('MULTIPLY', _lights(n).outputs['Glare'], 1.0, clamp=True)
    _emit(n, _linear((245, 246, 248)), alpha, look=False)
    return material


def _overlay_material(name, color, alpha_builder, *, lit=None):
    material, n = _material(name, blended=True)
    amount = n.value('Amount', 0.0)
    alpha = n.math('MULTIPLY', alpha_builder(n), amount, clamp=True)
    _emit(n, color if isinstance(color, tuple) else color(n), alpha, look=name != PREFIX + 'Vignette', lit=lit)
    return material


def _fog_alpha(n):
    _, _, uv = n.uv()
    noise = n.node('ShaderNodeTexNoise', noise_dimensions='4D')
    _socket(noise.inputs, 'Scale').default_value = 2.5
    n.link(uv, noise.inputs['Vector'])
    n.link(n.value('Time', 0.0), _socket(noise.inputs, 'W'))
    pattern = n.math('ADD', .8, n.math('MULTIPLY', n.math('SUBTRACT', noise.outputs['Factor'], .5), .6))
    total = n.math('MULTIPLY', pattern, n.value('Amount', 0.0), clamp=True)
    near = n.math('MULTIPLY', total, n.value('FogNear', .5))
    # Over ground the two faces compose to near + (1 - near) * far = total.
    far = n.math('DIVIDE', n.math('SUBTRACT', total, near), n.math('SUBTRACT', 1.0, near))
    mix = n.node('ShaderNodeMix', data_type='FLOAT')
    n.link(n.attribute('near_fog_face'), _socket(mix.inputs, 'Factor', 'VALUE'))
    n.link(far, _socket(mix.inputs, 'A', 'VALUE'))
    n.link(near, _socket(mix.inputs, 'B', 'VALUE'))
    return _socket(mix.outputs, 'Result', 'VALUE')


def _fog_color(n):
    node = n.node('ShaderNodeRGB', 'FogColor')
    node.outputs[0].default_value = _linear((190, 192, 190))
    return node.outputs[0]


def _streak_alpha(n):
    x, y, _ = n.uv()
    across = n.math('SUBTRACT', 1.0, n.math('ABSOLUTE', n.math('SUBTRACT', n.math('MULTIPLY', x, 2.0), 1.0)))
    return n.math('MULTIPLY', across, n.math('POWER', y, 1.5))


def _disc_alpha(n):
    x, y, _ = n.uv()
    dx, dy = n.math('SUBTRACT', x, .5), n.math('SUBTRACT', y, .5)
    radius = n.math('MULTIPLY', n.math('SQRT', n.math('ADD', n.math('MULTIPLY', dx, dx),
                                                        n.math('MULTIPLY', dy, dy))), 2.0)
    return n.math('SUBTRACT', 1.0, n.math('POWER', radius, 2.0), clamp=True)


def _drop_alpha(n):
    disc = _disc_alpha(n)
    ring = n.math('SUBTRACT', 1.0, disc)
    return n.math('MULTIPLY', n.math('GREATER_THAN', disc, 0.0), n.math('ADD', .25, n.math('MULTIPLY', ring, 1.2)))


def _noise_material(name, width, height):
    """Linear sensor noise: uniform relative gain ±Amount and independent read noise ±0.01 × Amount."""
    material, n = _material(name, blended=True)
    amount = n.value('Amount', 0.0)
    window = n.node('ShaderNodeTexCoord').outputs['Window']
    pixels = n.node('ShaderNodeVectorMath', 'PixelGrid', operation='MULTIPLY')
    n.link(window, pixels.inputs[0])
    pixels.inputs[1].default_value = (width, height, 0.0)
    floor = n.node('ShaderNodeVectorMath', 'PixelFloor', operation='FLOOR')
    n.link(pixels.outputs[0], floor.inputs[0])
    noise = n.node('ShaderNodeTexWhiteNoise', noise_dimensions='4D')
    n.link(floor.outputs[0], noise.inputs['Vector'])
    n.link(n.value('Time', 0.0), noise.inputs['W'])
    channels = n.node('ShaderNodeSeparateColor', mode='RGB')
    n.link(noise.outputs['Color'], channels.inputs[0])
    shot = n.math('SUBTRACT', channels.outputs['Red'], .5)
    read = n.math('SUBTRACT', channels.outputs['Green'], .5)
    amplitude = n.math('MULTIPLY', 2.0, amount)
    transmission = n.node('ShaderNodeBsdfTransparent')
    n.link(n.math('ADD', 1.0, n.math('MULTIPLY', amplitude, shot)), transmission.inputs['Color'])
    # EEVEE's Background closure carries a signed radiance offset through the blended surface.
    offset = n.node('ShaderNodeBackground', 'Read Noise')
    n.link(read, offset.inputs['Color'])
    n.link(n.math('MULTIPLY', .01, amplitude), offset.inputs['Strength'])
    combined = n.node('ShaderNodeAddShader')
    n.link(transmission.outputs[0], combined.inputs[0])
    n.link(offset.outputs[0], combined.inputs[1])
    n.link(combined.outputs[0], n.node('ShaderNodeOutputMaterial').inputs['Surface'])
    return material, pixels


def set_noise_grid(scene, width, height, percentage=100):
    """Sensor noise cells follow the output pixel grid."""
    node = obj(scene, 'Noise').active_material.node_tree.nodes.get('PixelGrid')
    if node is not None:
        node.inputs[1].default_value = (max(1, width * percentage // 100), max(1, height * percentage // 100), 0.0)


def _vignette_alpha(n):
    x, y, _ = n.uv()
    dx = n.math('MULTIPLY', n.math('SUBTRACT', x, .5), 1.77)
    dy = n.math('SUBTRACT', y, .5)
    radius = n.math('SQRT', n.math('ADD', n.math('MULTIPLY', dx, dx), n.math('MULTIPLY', dy, dy)))
    falloff = n.math('MAXIMUM', n.math('SUBTRACT', radius, .35), 0.0)
    return n.math('POWER', n.math('DIVIDE', falloff, .75), 2.0)


# ----------------------------------------------------------------------------- geometry

def _mesh_object(scene, name, vertices, faces, material, uvs=None):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    if uvs is not None:
        layer = mesh.uv_layers.new(name='UVMap')
        loop_uvs = [uvs[mesh.loops[index].vertex_index] for index in range(len(mesh.loops))]
        layer.data.foreach_set('uv', np.asarray(loop_uvs, np.float32).ravel())
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    return obj


def _plane(scene, name, z, material, aspect, inset=0.0):
    half = aspect / 2
    vertices = [(-half - inset, -.5 - inset, z), (half + inset, -.5 - inset, z),
                (half + inset, .5 + inset, z), (-half - inset, .5 + inset, z)]
    return _mesh_object(scene, name, vertices, [(0, 1, 2, 3)], material,
                        uvs=[(0, 0), (1, 0), (1, 1), (0, 1)])


def tower_bottom_v(u, aspect):
    return planning.TOWER_BOTTOM_V + (TOWER_BOTTOM_RIGHT_V - planning.TOWER_BOTTOM_V) * \
        (u - TOWER_LEFT_U) / max(aspect - TOWER_LEFT_U, 1e-6)


def _tower_outline(aspect):
    r = TOWER_CORNER_R
    cx = TOWER_LEFT_U + r
    cy = tower_bottom_v(cx, aspect) - r
    points = [(TOWER_LEFT_U, -.01), (TOWER_LEFT_U, cy)]
    for step in range(1, 12):
        angle = math.pi - step * (math.pi / 2) / 12
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    points += [(cx, cy + r), (aspect + .01, tower_bottom_v(aspect + .01, aspect)), (aspect + .01, -.01)]
    return points


def _tower(scene, material, aspect):
    points = _tower_outline(aspect)
    vertices = [_world(u, v, _Z['tower'], aspect) for u, v in points]
    width = aspect + .01 - TOWER_LEFT_U
    uvs = [((u - TOWER_LEFT_U) / width, 1 - (v + .01) / .26) for u, v in points]
    return _mesh_object(scene, PREFIX + 'Tower', vertices, [tuple(range(len(points)))], material, uvs)


def _tower_rim(scene, material, aspect):
    """Dark base shadow along the lower left edge and the rounded corner."""
    points = _tower_outline(aspect)[1:-2]
    start = (TOWER_LEFT_U, tower_bottom_v(TOWER_LEFT_U, aspect) - .075)
    points = [start] + points + [(TOWER_LEFT_U + .09, tower_bottom_v(TOWER_LEFT_U + .09, aspect))]
    inner, outer = [], []
    count = len(points)
    for index, (u, v) in enumerate(points):
        pu, pv = points[max(index - 1, 0)]
        nu, nv = points[min(index + 1, count - 1)]
        tu, tv = nu - pu, nv - pv
        length = math.hypot(tu, tv) or 1.0
        normal = (-tv / length, tu / length)          # outward: left of the direction of travel
        width = .013 * math.sin(math.pi * index / (count - 1)) ** .7
        inner.append(_world(u, v, _Z['rim'], aspect))
        outer.append(_world(u + normal[0] * width, v + normal[1] * width, _Z['rim'], aspect))
    vertices = inner + outer
    faces = [(i, i + 1, count + i + 1, count + i) for i in range(count - 1)]
    return _mesh_object(scene, PREFIX + 'TowerRim', vertices, faces, material)


def _blade(scene, material):
    grid, _ = shapes.outlines()
    rows = len(grid)
    vertices = [(0.0, 0.0, _Z['blade'])] * (2 * rows)
    faces = [(i, i + 1, rows + i + 1, rows + i) for i in range(rows - 1)]
    obj = _mesh_object(scene, PREFIX + 'Blade', vertices, faces, material)
    mesh = obj.data
    for name in ('s', 'lat', 'band', 'band_mix', 'highlight'):
        mesh.attributes.new(name, 'FLOAT', 'POINT')
    mesh.attributes['s'].data.foreach_set('value', np.r_[grid, grid].astype(np.float32))
    mesh.attributes['lat'].data.foreach_set('value', np.r_[np.zeros(rows), np.ones(rows)].astype(np.float32))
    return obj


def _quads(scene, name, slots, material, z):
    vertices = [(0.0, 0.0, z)] * (4 * slots)
    faces = [(4 * i, 4 * i + 1, 4 * i + 2, 4 * i + 3) for i in range(slots)]
    uvs = [(0, 0), (1, 0), (1, 1), (0, 1)] * slots
    return _mesh_object(scene, name, vertices, faces, material, uvs)


def _text(scene, name, material, size, align):
    curve = bpy.data.curves.new(name, 'FONT')
    curve.size, curve.align_x = size, align
    font = _cjk_font()
    if font is not None:
        curve.font = font
    curve.materials.append(material)
    obj = bpy.data.objects.new(name, curve)
    scene.collection.objects.link(obj)
    return obj


def _cjk_font():
    font = bpy.data.fonts.get(PREFIX + 'Font')
    if font is not None:
        return font
    for path in _CJK_FONTS:
        if os.path.isfile(path):
            try:
                font = bpy.data.fonts.load(path, check_existing=True)
            except RuntimeError:
                continue
            font.name = PREFIX + 'Font'
            return font
    return None


# ----------------------------------------------------------------------------- build

def _objects(scene):
    return {key: scene.get(PREFIX + key) for key in
            ('Camera', 'Ground', 'Tower', 'TowerRim', 'Blade', 'Shadow', 'Fog', 'Rain', 'Snow', 'Drops', 'Glare',
             'Noise', 'Vignette', 'Stamp', 'Label')}


def obj(scene, key):
    value = scene.get(PREFIX + key)
    return value if isinstance(value, bpy.types.Object) else None


def ensure_backgrounds(settings):
    """Give the scene at least one background (a procedural ground) and a valid selection."""
    items = settings.backgrounds
    with quiet():
        if not len(items):
            item = items.add()
            item.kind, item.texture_seed, item.name = 'PROCEDURAL', 1, '程序地面 1'
        if not 0 <= settings.background_index < len(items):
            settings.background_index = min(max(settings.background_index, 0), len(items) - 1)


def background_of(settings):
    """Return the selected background, including the default of an empty list."""
    ensure_backgrounds(settings)
    return settings.backgrounds[settings.background_index]


def background_at(settings, plan, time_s):
    """Background shown at a time: fixed, or per pass in list order or at random."""
    count = len(settings.backgrounds)
    if count <= 1 or settings.background_mode == 'FIXED' or plan is None:
        return min(max(settings.background_index, 0), max(count - 1, 0))
    group = planning.pass_at_or_after(plan, time_s) // max(settings.background_passes, 1)
    return planning.background_index(group, count, settings.background_mode, settings.background_seed,
                                     settings.background_index)


def prepare_backgrounds(scene):
    """Load or generate every background image up front, so switching only reassigns images."""
    settings = scene.wfrl_synth
    shown = scene.get(SHOWN_BACKGROUND_KEY)
    for index in range(len(settings.backgrounds)):
        generate_ground(scene, index)
    if shown is not None:
        generate_ground(scene, shown)


def _background_update(scene, plan, time_s):
    settings = scene.wfrl_synth
    if not len(settings.backgrounds):
        return
    index = background_at(settings, plan, time_s)
    if (scene.get(SHOWN_BACKGROUND_KEY) == index
            and _GROUND_FIT in obj(scene, 'Ground').active_material.node_tree.nodes):
        return
    try:
        generate_ground(scene, index)
    except (ValueError, RuntimeError) as exc:
        scene['wfrl_down_synth_error'] = str(exc)


def shown_background(scene):
    """The background item the ground currently shows."""
    settings = scene.wfrl_synth
    if not len(settings.backgrounds):
        return None
    index = scene.get(SHOWN_BACKGROUND_KEY, settings.background_index)
    return settings.backgrounds[min(max(int(index), 0), len(settings.backgrounds) - 1)]


def background_info(item):
    if item.kind == 'IMAGE':
        return dict(kind='IMAGE', image=bpy.path.abspath(item.image_path, library=item.id_data.library),
                    fit=item.fit, show_tower=item.show_tower)
    return dict(kind='PROCEDURAL', texture_seed=item.texture_seed, fit=item.fit, show_tower=item.show_tower)


def _tower_seed(settings, item):
    return item.texture_seed if item.kind == 'PROCEDURAL' else settings.backgrounds[0].texture_seed


def _texture_key(image):
    key = image.get(_TEXTURE_KEY)
    if key:
        return key
    if (not image.filepath and image.packed_file and image.name.startswith((PREFIX + 'Ground_', PREFIX + 'Tower_'))
            and image.name.rsplit('_', 1)[-1].isdigit()):
        return image.name
    return None


def _procedural_image(kind, seed, width, height, generate, refresh):
    key = f'{PREFIX}{kind}_{seed}'
    image = bpy.data.images.get(key)
    if image is None or _texture_key(image) != key or tuple(image.size) != (width, height):
        # A user image can have the cache name, and scenes can have different aspects.
        image = next((img for img in bpy.data.images
                      if _texture_key(img) == key and tuple(img.size) == (width, height)), None)
    if image is not None and not refresh:
        return image
    pixels = generate(width, height, seed)
    if image is None:
        image = bpy.data.images.new(key, width, height, alpha=False)
    image[_TEXTURE_KEY] = key
    rgba = np.ones((height, width, 4), np.float32)
    rgba[..., :3] = pixels[::-1] / 255.0
    image.pixels.foreach_set(rgba.ravel())
    image.update()
    image.pack()
    return image


def prune_background_images():
    """Release unused procedural textures after editing backgrounds in the sidebar."""
    from . import export
    if export.busy():
        return
    keep = set()
    for scene in bpy.data.scenes:
        if not is_synth(scene):
            continue
        settings = scene.wfrl_synth
        for item in settings.backgrounds:
            if item.kind == 'PROCEDURAL':
                keep.add(f'{PREFIX}Ground_{item.texture_seed}')
            keep.add(f'{PREFIX}Tower_{_tower_seed(settings, item)}')
    for image in list(bpy.data.images):
        key = _texture_key(image)
        # Material users include the displayed images and images shared outside the synth scenes.
        if key and key not in keep and image.users == 0 and image.library is None:
            bpy.data.images.remove(image)


def _set_ground_image(scene, image, fit):
    tree = obj(scene, 'Ground').active_material.node_tree
    texture = tree.nodes['Image']
    mapping = tree.nodes.get(_GROUND_FIT)
    if mapping is None:
        n = _Nodes(tree)
        mapping = n.node('ShaderNodeMapping', _GROUND_FIT, vector_type='POINT')
        uv = n.node('ShaderNodeTexCoord')
        n.link(uv.outputs['UV'], mapping.inputs['Vector'])
        n.link(mapping.outputs['Vector'], texture.inputs['Vector'])
    scale, offset = textures.background_uv_transform(aspect_of(scene), image.size, fit)
    mapping.inputs['Scale'].default_value = scale
    mapping.inputs['Location'].default_value = offset
    if texture.image != image:
        texture.image = image


def generate_ground(scene, index=None, *, refresh=False):
    """Show a background on the ground and tower. Refresh rereads the selected source."""
    settings = scene.wfrl_synth
    item = background_of(settings)
    if index is None:
        index = settings.background_index
    else:
        index = min(max(int(index), 0), len(settings.backgrounds) - 1)
        item = settings.backgrounds[index]
    if item.kind == 'IMAGE':
        path = bpy.path.abspath(item.image_path, library=scene.library) if item.image_path else ''
        if not path or not os.path.isfile(path):
            raise ValueError('背景图片不存在：' + (path or '未选择图片'))
        image = bpy.data.images.load(path, check_existing=True)
        if refresh:
            image.reload()
        if not all(image.size):
            raise ValueError('无法读取背景图片：' + path)
        fit = item.fit
    else:
        width = int(round(GROUND_HEIGHT * aspect_of(scene)))
        image = _procedural_image('Ground', item.texture_seed, width, GROUND_HEIGHT, textures.ground, refresh)
        fit = 'STRETCH'
    tower = _procedural_image('Tower', _tower_seed(settings, item), 1600, 300, textures.tower,
                             refresh and item.kind == 'PROCEDURAL')
    _set_ground_image(scene, image, fit)
    node = obj(scene, 'Tower').active_material.node_tree.nodes['Image']
    if node.image != tower:
        node.image = tower
    scene[SHOWN_BACKGROUND_KEY] = index
    for key in ('Tower', 'TowerRim'):
        part = obj(scene, key)
        if part.hide_render == item.show_tower or part.hide_viewport == item.show_tower:
            part.hide_render = part.hide_viewport = not item.show_tower


def build_scene(width=2688, height=1520):
    """Create the synthetic-view scene; the caller switches the window to it."""
    scene = bpy.data.scenes.new(SCENE_NAME)
    scene[SCENE_KEY] = True
    scene[ASPECT_KEY] = width / height
    scene[VERSION_KEY] = SCENE_VERSION
    render = scene.render
    render.engine = 'BLENDER_EEVEE'
    render.resolution_x, render.resolution_y, render.resolution_percentage = width, height, 100
    render.film_transparent = False
    scene.view_settings.view_transform, scene.view_settings.look = 'Standard', 'None'
    # 16 anti-aliasing samples keep shallow blade edges free of stair steps.
    scene.eevee.taa_render_samples, scene.eevee.taa_samples = 16, 8
    world = bpy.data.worlds.new(PREFIX + 'World')
    world.color = (0, 0, 0)
    scene.world = world
    aspect = width / height

    camera_data = bpy.data.cameras.new(PREFIX + 'Camera')
    camera_data.type, camera_data.ortho_scale = 'ORTHO', aspect
    camera_data.clip_start, camera_data.clip_end = .1, 20
    camera = bpy.data.objects.new(PREFIX + 'Camera', camera_data)
    camera.location = (0, 0, 5)
    scene.collection.objects.link(camera)
    scene.camera = camera

    ground = _plane(scene, PREFIX + 'Ground', _Z['ground'],
                    _image_material(PREFIX + 'Ground', None, dict(Ground=1.0)), aspect)
    tower = _tower(scene, _image_material(PREFIX + 'Tower', None, dict(Tower=1.0)), aspect)
    rim_material, n = _material(PREFIX + 'TowerRim')
    _emit(n, _linear((22, 24, 24)))
    rim = _tower_rim(scene, rim_material, aspect)
    blade = _blade(scene, _blade_material())
    # The shadow shares the blade mesh and is offset each frame.
    shadow = bpy.data.objects.new(PREFIX + 'Shadow', blade.data)
    scene.collection.objects.link(shadow)
    shadow.material_slots[0].link = 'OBJECT'
    shadow.material_slots[0].material = _shadow_material()
    glare = _plane(scene, PREFIX + 'Glare', 0.0, _glare_material(), aspect, .01)
    fog_material, n = _material(PREFIX + 'Fog', blended=True)
    fog_material.use_transparency_overlap = True
    _emit(n, _fog_color(n), _fog_alpha(n))
    # The tower, rim and blade occlude the far fog face. Both faces sample identical UVs.
    far_z = (_Z['shadow'] + _Z['tower']) / 2
    corners = ((-.01, 1.01), (aspect + .01, 1.01), (aspect + .01, -.01), (-.01, -.01))
    vertices = [_world(u, v, z, aspect) for z in (far_z - _Z['fog'], 0.0) for u, v in corners]
    fog = _mesh_object(scene, PREFIX + 'Fog', vertices, [(0, 1, 2, 3), (4, 5, 6, 7)], fog_material,
                       [(0, 0), (1, 0), (1, 1), (0, 1)] * 2)
    fog.data.attributes.new('near_fog_face', 'FLOAT', 'FACE').data[1].value = 1.0
    rain = _quads(scene, PREFIX + 'Rain', RAIN_SLOTS,
                  _overlay_material(PREFIX + 'Rain', _linear((214, 220, 226)), _streak_alpha, lit=dict(Weather=1)),
                  0.0)
    snow = _quads(scene, PREFIX + 'Snow', SNOW_SLOTS,
                  _overlay_material(PREFIX + 'Snow', _linear((240, 242, 245)), _disc_alpha, lit=dict(Weather=1)),
                  0.0)
    drops = _quads(scene, PREFIX + 'Drops', DROP_SLOTS,
                   _overlay_material(PREFIX + 'Drops', _linear((200, 206, 212)), _drop_alpha, lit=dict(Weather=1)),
                   0.0)
    noise_material, _ = _noise_material(PREFIX + 'Noise', width, height)
    noise = _plane(scene, PREFIX + 'Noise', 0.0, noise_material, aspect, .01)
    vignette = _plane(scene, PREFIX + 'Vignette', 0.0,
                      _overlay_material(PREFIX + 'Vignette', (0.0, 0.0, 0.0, 1.0), _vignette_alpha), aspect, .01)
    # EEVEE sorts blended objects by their origins. Keep the camera effects in optical order.
    for key, layer in (('fog', fog), ('rain', rain), ('snow', snow), ('drops', drops), ('glare', glare),
                       ('noise', noise), ('vignette', vignette)):
        layer.location.z = _Z[key]
    text_material, n = _material(PREFIX + 'Text')
    _emit(n, _linear((236, 236, 236)), look=False)
    stamp = _text(scene, PREFIX + 'Stamp', text_material, .03, 'LEFT')
    label = _text(scene, PREFIX + 'Label', text_material, .03, 'RIGHT')
    for key, value in dict(Camera=camera, Ground=ground, Tower=tower, TowerRim=rim, Blade=blade, Shadow=shadow,
                           Fog=fog, Rain=rain, Snow=snow, Drops=drops, Glare=glare, Noise=noise,
                           Vignette=vignette, Stamp=stamp, Label=label).items():
        scene[PREFIX + key] = value
    return scene


def validate(scene):
    if not is_synth(scene):
        return False, '当前不是 Down 仿真画面场景'
    if scene.get(VERSION_KEY) != SCENE_VERSION:
        return False, '场景由旧版本创建，请重新创建'
    missing = [key for key, value in _objects(scene).items()
               if not isinstance(value, bpy.types.Object) or scene.objects.get(value.name) != value]
    if missing:
        return False, '场景对象缺失：' + '、'.join(missing)
    return True, ''


def remove_scene(scene):
    """Remove the synth scene and its local data that has no users outside the scene."""
    objects = set(scene.objects)
    resources = objects.union(scene.collection.children_recursive)
    resources.update(obj.data for obj in objects if obj.data is not None)
    resources.update(slot.material for obj in objects for slot in obj.material_slots
                     if slot.material and slot.material.name.startswith(PREFIX))
    if scene.world is not None:
        resources.add(scene.world)
    _PLAN_CACHE.pop(scene.as_pointer(), None)
    _RENDER_FRAMES.pop(scene.as_pointer(), None)
    bpy.data.scenes.remove(scene)
    removable = {block for block in resources if block.library is None and not block.use_fake_user}
    users = bpy.data.user_map(subset=removable)
    # Retain dependencies of a shared object, mesh or instanced collection as well.
    while shared := {block for block in removable if users[block] - removable}:
        removable.difference_update(shared)
    if removable:
        bpy.data.batch_remove(ids=removable)


# ----------------------------------------------------------------------------- plan

def config_from(settings, aspect):
    return planning.PlanConfig(
        fps=settings.fps, length_mode=settings.length_mode, passes=settings.passes, duration_s=settings.duration_s,
        rpm_mode=settings.rpm_mode, rpm=settings.rpm, rpm_min=settings.rpm_min, rpm_max=settings.rpm_max,
        span_deg=settings.span_deg, shape_mode=settings.shape_mode, level=settings.level,
        sequence=settings.sequence, level_min=settings.level_min, level_max=settings.level_max,
        discrete_levels=settings.discrete_levels, tip_sway=settings.tip_sway, tip_sway_hz=settings.tip_sway_hz,
        track_mode=settings.track_mode, track_y=settings.track_y, track_slope=settings.track_slope,
        track_y_min=settings.track_y_min, track_y_max=settings.track_y_max, slope_max=settings.slope_max,
        climb=settings.climb, climb_shape=settings.climb_shape, climb_direction=settings.climb_direction,
        climb_px_min=settings.climb_px_min, climb_px_max=settings.climb_px_max, climb_width=settings.climb_width,
        climb_count=settings.climb_count, climb_probability=settings.climb_probability,
        seed=settings.seed, aspect=aspect)


def rebuild_plan(scene):
    """Rebuild the schedule from the settings; keeps the previous plan on error."""
    try:
        result = planning.build_plan(config_from(scene.wfrl_synth, aspect_of(scene)))
    except ValueError as exc:
        scene['wfrl_down_synth_error'] = str(exc)
        return None
    scene.pop('wfrl_down_synth_error', None)
    scene[PLAN_KEY] = json.dumps(result, ensure_ascii=False)
    scene.render.fps, scene.render.fps_base = result['fps'], 1.0
    scene.frame_start, scene.frame_end = 1, result['frames']
    if not scene.frame_start <= scene.frame_current <= scene.frame_end:
        scene.frame_current = 1
    apply_frame(scene, scene.frame_current)
    return result


def current_plan(scene):
    text = scene.get(PLAN_KEY)
    if not text:
        return None
    key = scene.as_pointer()
    cached = _PLAN_CACHE.get(key)
    if cached is None or cached[0] != text:
        cached = (text, json.loads(text))
        _PLAN_CACHE[key] = cached
    return cached[1]


# ----------------------------------------------------------------------------- per frame

def _set_value(material, name, value):
    node = material.node_tree.nodes.get(name) if material else None
    if node is not None and abs(node.outputs[0].default_value - value) > 1e-9:
        node.outputs[0].default_value = value


def _blade_update(scene, state, aspect):
    blade = obj(scene, 'Blade')
    shadow = obj(scene, 'Shadow')
    if not state['visible']:
        blade.location = shadow.location = (aspect * 4, 0, 0)
        return
    blade.location = (0, 0, 0)
    offset = scene.wfrl_synth.shadow_offset
    shadow.location = (offset[0], -offset[1], _Z['shadow'] - _Z['blade'])
    left, right, row_v = geometry.blade_outline(state, aspect)
    xs = np.r_[left, right] - aspect / 2
    vertex_v = np.tile(row_v, 2)
    co = np.column_stack([xs, .5 - vertex_v, np.full(xs.size, _Z['blade'])]).astype(np.float32)
    mesh = blade.data
    mesh.vertices.foreach_set('co', co.ravel())
    level = state['level']
    below_tip = vertex_v - state['tip_v']
    band = shapes.band_coordinate(level, below_tip)
    amplitude = .35 + .65 * min(level / 2.0, 1.0)
    highlight = amplitude * np.exp(-below_tip / .10)
    mesh.attributes['band'].data.foreach_set('value', band.astype(np.float32))
    mesh.attributes['band_mix'].data.foreach_set('value', np.full(xs.size, shapes.band_mix(level), np.float32))
    mesh.attributes['highlight'].data.foreach_set('value', highlight.astype(np.float32))
    mesh.update()


def _particles(slots, count, seed):
    rng = np.random.default_rng(seed)
    return rng.random((slots, 6)), count


def _quad_update(obj_, slots, centers, half_w, half_h, angle, z, aspect):
    """Write ``len(centers)`` oriented quads, collapsing the remaining slots off-screen."""
    co = np.zeros((slots, 4, 3), np.float32)
    co[:, :, 0] = aspect * 4
    count = len(centers)
    if count:
        cu, cv = centers[:, 0], centers[:, 1]
        ca, sa = np.cos(angle), np.sin(angle)
        corners = ((-1, -1), (1, -1), (1, 1), (-1, 1))
        for index, (sx, sy) in enumerate(corners):
            du, dv = sx * half_w, sy * half_h
            u = cu + du * ca - dv * sa
            v = cv + du * sa + dv * ca
            co[:count, index, 0] = u - aspect / 2
            co[:count, index, 1] = .5 - v
    co[:, :, 2] = z
    obj_.data.vertices.foreach_set('co', co.ravel())
    obj_.data.update()


def _weather_update(scene, time_s, aspect):
    settings = scene.wfrl_synth
    seed = settings.weather_seed

    def nadir_motion(params, speed):
        """Move each seeded point inward along its ray, wrapping at the padded frame edges."""
        point = np.array((settings.nadir_u, settings.nadir_v))
        frame = np.array((aspect, 1.0))
        ray = params[:, :2] * frame - point
        distance = np.linalg.norm(ray, axis=1)
        direction = ray / np.maximum(distance[:, None], 1e-12)
        direction[distance == 0] = (0, 1)

        def hits(edges, parallel):
            return np.divide(edges - point, direction, out=np.full_like(direction, parallel), where=direction != 0)

        far = hits(np.where(direction > 0, frame + .1, -.1), np.inf).min(axis=1)
        near = hits(np.where(direction > 0, -.1, frame + .1), -np.inf).max(axis=1)
        near = np.sqrt(np.maximum(near, 0.0))
        span = np.maximum(np.sqrt(far) - near, 1e-12)
        # Quadratic distance slows projected motion near the vanishing point.
        reference = max(1.0, np.linalg.norm(point - frame / 2))
        phase = (np.sqrt(distance) - near - time_s * speed / (2 * math.sqrt(reference))) % span
        radius = (near + phase) ** 2
        return (point + radius[:, None] * direction, np.arctan2(direction[:, 0], -direction[:, 1]),
                radius / reference)

    rain = obj(scene, 'Rain')
    count = int(round(RAIN_SLOTS * settings.rain))
    if count:
        params = np.random.default_rng(seed).random((RAIN_SLOTS, 4))[:count]
        length = .05 + .09 * params[:, 2]
        speed = 2.6 + 1.6 * params[:, 3]                       # frame heights per second
        half_w = .0011 + .0008 * params[:, 3]
        if settings.precip_mode == 'NADIR':
            centers, angle, scale = nadir_motion(params, speed)
            half_w, length = half_w * scale, length * scale
        else:
            span = 1.0 + length
            travel = (params[:, 1] * span + speed * time_s) % span - length / 2
            slant = math.radians(settings.rain_angle_deg)
            centers = np.column_stack([params[:, 0] * (aspect + .4) - .2 + travel * math.tan(slant), travel])
            angle = -slant
        _quad_update(rain, RAIN_SLOTS, centers, half_w, length / 2, angle, 0.0, aspect)
    else:
        _quad_update(rain, RAIN_SLOTS, np.zeros((0, 2)), 0, 0, 0, 0.0, aspect)
    snow = obj(scene, 'Snow')
    count = int(round(SNOW_SLOTS * settings.snow))
    if count:
        params = np.random.default_rng(seed + 1).random((SNOW_SLOTS, 5))[:count]
        speed = .12 + .2 * params[:, 2]
        size = .003 + .006 * params[:, 4] ** 2
        if settings.precip_mode == 'NADIR':
            centers, angle, scale = nadir_motion(params, speed)
            size = size * scale
            half_h = size * 1.5
        else:
            travel = (params[:, 1] * 1.05 + speed * time_s) % 1.05 - .025
            drift = .02 * np.sin(2 * np.pi * (params[:, 3] + .3 * time_s * (1 + params[:, 4])))
            centers = np.column_stack([params[:, 0] * aspect + drift, travel])
            half_h, angle = size, 0.0
        _quad_update(snow, SNOW_SLOTS, centers, size, half_h, angle, 0.0, aspect)
    else:
        _quad_update(snow, SNOW_SLOTS, np.zeros((0, 2)), 0, 0, 0, 0.0, aspect)
    drops = obj(scene, 'Drops')
    count = int(round(DROP_SLOTS * settings.lens_drops))
    if count:
        params = np.random.default_rng(seed + 2).random((DROP_SLOTS, 3))[:count]
        size = .01 + .03 * params[:, 2] ** 2
        centers = np.column_stack([params[:, 0] * aspect, params[:, 1]])
        _quad_update(drops, DROP_SLOTS, centers, size, size * .9, 0.0, 0.0, aspect)
    else:
        _quad_update(drops, DROP_SLOTS, np.zeros((0, 2)), 0, 0, 0, 0.0, aspect)
    for key in ('Fog', 'Noise'):
        _set_value(obj(scene, key).active_material, 'Time', time_s * (.05 if key == 'Fog' else 37.0))


def stamp_text(settings, time_s):
    try:
        start = datetime.strptime(settings.stamp_start.strip(), '%Y-%m-%d %H:%M:%S')
    except ValueError:
        start = datetime(2026, 9, 17, 17, 41, 51)
    moment = start + timedelta(seconds=int(math.floor(time_s + 1e-9)))
    names = WEEKDAYS if bpy.data.fonts.get(PREFIX + 'Font') else WEEKDAYS_EN
    return f'{moment:%Y-%m-%d} {names[moment.weekday()]} {moment:%H:%M:%S}'


def _text_update(scene, time_s, aspect):
    settings = scene.wfrl_synth
    stamp, label = obj(scene, 'Stamp'), obj(scene, 'Label')
    size = .03
    for item in (stamp, label):
        item.hide_render = item.hide_viewport = not settings.stamp
    if not settings.stamp:
        return
    text = stamp_text(settings, time_s)
    if stamp.data.body != text:
        stamp.data.body = text
    if label.data.body != settings.camera_label:
        label.data.body = settings.camera_label
    stamp.location = _world(.012, .012 + size * .8, _Z['text'], aspect)
    label.location = _world(aspect - .012, .012 + size * .8, _Z['text'], aspect)


def _segment_update(scene, plan, frame):
    """Apply the recorded settings of the segment holding a whole frame; segments switch between passes."""
    segments = plan.get('segments')
    if not segments or 'settings' not in segments[0]:
        return
    index = next((item['index'] for item in segments if item['frame_start'] <= frame <= item['frame_end']),
                 segments[-1]['index'] if frame > segments[-1]['frame_end'] else 0)
    if scene.get(SEGMENT_KEY) == index:
        return
    scene[SEGMENT_KEY] = index
    apply_settings(scene.wfrl_synth, segments[index]['settings'])
    apply_look(scene, keep_segment=True)


def apply_frame(scene, frame):
    plan = current_plan(scene)
    if plan is None or not validate(scene)[0]:
        return None
    output_frame = _RENDER_FRAMES.get(scene.as_pointer(), math.floor(frame + 1e-6))
    _segment_update(scene, plan, output_frame)
    aspect = aspect_of(scene)
    time_s = planning.frame_time(plan, frame)
    state = planning.state_at(plan, time_s)
    _blade_update(scene, state, aspect)
    # EEVEE samples on either side of the output frame. Keep weather geometry fixed for that exposure.
    whole = planning.frame_time(plan, output_frame)
    if scene.get('_wfrl_weather_frame') != whole:
        _weather_update(scene, whole, aspect)
        scene['_wfrl_weather_frame'] = whole
    # The background changes on whole frames between passes, never while the blade is in view.
    _background_update(scene, plan, whole)
    _text_update(scene, whole, aspect)
    return state


# ----------------------------------------------------------------------------- look

PRESETS = {
    'CLEAR': dict(shutter=0.5, gain=1.0, blade_gain=1.0, contrast=0.0, saturation=1.0, tint=(1, 1, 1), fog=0.0, rain=0.0, snow=0.0,
                  fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                  lens_drops=0.0, noise=.039, blur_px=1.5, vignette=.1, motion_blur=False, fill_light=False),
    'OVERCAST': dict(shutter=0.5, gain=.78, blade_gain=.78, contrast=-.12, saturation=.75, tint=(.95, .98, 1.03), fog=.08, rain=0.0,
                     fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                     snow=0.0, lens_drops=0.0, noise=.045, blur_px=1.8, vignette=.15, motion_blur=False, fill_light=False),
    'RAIN': dict(shutter=0.25, gain=.68, blade_gain=.68, contrast=-.15, saturation=.65, tint=(.93, .97, 1.04), fog=.18, rain=.45, snow=0.0,
                 fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                 lens_drops=.35, noise=.056, blur_px=2.4, vignette=.2, motion_blur=True, fill_light=False),
    'HEAVY_RAIN': dict(shutter=0.35, gain=.55, blade_gain=.55, contrast=-.25, saturation=.5, tint=(.92, .96, 1.05), fog=.32, rain=1.0,
                       fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                       snow=0.0, lens_drops=.8, noise=.06, blur_px=3.2, vignette=.25, motion_blur=True, fill_light=False),
    'FOG': dict(shutter=0.5, gain=.9, blade_gain=.9, contrast=-.3, saturation=.45, tint=(1, 1, 1), fog=.55, rain=0.0, snow=0.0,
                fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                lens_drops=0.0, noise=.03, blur_px=3.0, vignette=.1, motion_blur=False, fill_light=False),
    'DUST': dict(shutter=0.5, gain=.85, blade_gain=.85, contrast=-.25, saturation=.7, tint=(1.08, .98, .82), fog=.4, rain=0.0, snow=0.0,
                 fog_color=(.62, .47, .29), rain_angle_deg=12.0, ir_mode=False,
                 lens_drops=0.0, noise=.04, blur_px=2.6, vignette=.15, motion_blur=False, fill_light=False),
    'SNOW': dict(shutter=0.5, gain=.92, blade_gain=.92, contrast=-.18, saturation=.6, tint=(.96, .99, 1.04), fog=.22, rain=0.0, snow=.6,
                 fog_color=(.78, .82, .88), rain_angle_deg=12.0, ir_mode=False,
                 lens_drops=.1, noise=.040, blur_px=2.2, vignette=.15, motion_blur=False, fill_light=False),
    'DUSK': dict(shutter=0.35, gain=.42, blade_gain=.42, contrast=-.1, saturation=.55, tint=(1.05, .9, .8), fog=.05, rain=0.0, snow=0.0,
                 fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                 lens_drops=0.0, noise=.125, blur_px=2.0, vignette=.3, motion_blur=True, fill_light=False),
    'NIGHT': dict(shutter=0.5, gain=.16, blade_gain=.16, contrast=-.05, saturation=.3, tint=(.85, .92, 1.1), fog=.0, rain=0.0, snow=0.0,
                  fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=False,
                  lens_drops=0.0, noise=.280, blur_px=2.6, vignette=.4, motion_blur=True, fill_light=False),
    'NIGHT_FILL': dict(shutter=0.4, gain=.06, blade_gain=.06, contrast=.05, saturation=0.0, tint=(1, 1, 1), fog=.0, rain=0.0,
                       fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=True,
                       snow=0.0, lens_drops=0.0, noise=.167, blur_px=2.4, vignette=.35, motion_blur=True,
                       fill_light=True),
    'NIGHT_IR': dict(shutter=0.4, gain=.55, blade_gain=.55, contrast=.1, saturation=0.0, tint=(1, 1, 1), fog=.06, rain=0.0, snow=0.0,
                     fog_color=(.52, .52, .52), rain_angle_deg=12.0, ir_mode=True,
                     lens_drops=0.0, noise=.329, blur_px=2.4, vignette=.45, motion_blur=True, fill_light=False),
}


def apply_preset(settings, preset):
    values = PRESETS.get(preset)
    if values is None:
        return
    settings['_applying_preset'] = True
    try:
        for key, value in values.items():
            setattr(settings, key, value)
        if preset in ('CLEAR', 'OVERCAST', 'RAIN', 'HEAVY_RAIN', 'FOG', 'DUST', 'SNOW'):
            for spot in settings.spots:
                spot.enabled = False
    finally:
        settings['_applying_preset'] = False


def apply_look(scene, keep_segment=False):
    if not validate(scene)[0]:
        return
    if not keep_segment:
        scene.pop(SEGMENT_KEY, None)
    settings = scene.wfrl_synth
    group = _look_group()
    group.nodes['BladeGain'].outputs[0].default_value = settings.blade_gain
    group.nodes['Saturation'].outputs[0].default_value = settings.saturation
    group.nodes['Contrast'].outputs[0].default_value = settings.contrast
    group.nodes['Gain'].outputs[0].default_value = settings.gain
    group.nodes['Tint'].outputs[0].default_value = tuple(settings.tint) + (1.0,)
    blade = obj(scene, 'Blade').active_material
    _set_value(blade, 'IRMode', float(settings.ir_mode))
    _set_value(blade, 'IRRedLevel', settings.ir_red_level)
    fog = obj(scene, 'Fog').active_material
    _set_value(fog, 'Amount', settings.fog)
    _set_value(fog, 'FogNear', settings.fog_near)
    fog.node_tree.nodes['FogColor'].outputs[0].default_value = tuple(settings.fog_color) + (1.0,)
    _set_value(obj(scene, 'Rain').active_material, 'Amount', .55)
    _set_value(obj(scene, 'Snow').active_material, 'Amount', .9)
    _set_value(obj(scene, 'Drops').active_material, 'Amount', .45)
    _set_value(obj(scene, 'Noise').active_material, 'Amount', settings.noise)
    _set_value(obj(scene, 'Vignette').active_material, 'Amount', settings.vignette)
    background = shown_background(scene)
    tower = background.show_tower if background is not None else True
    for key, on in (('Fog', settings.fog > 0), ('Rain', settings.rain > 0), ('Snow', settings.snow > 0),
                    ('Drops', settings.lens_drops > 0), ('Noise', settings.noise > 0),
                    ('Vignette', settings.vignette > 0), ('Tower', tower), ('TowerRim', tower)):
        item = obj(scene, key)
        if item.hide_render == on or item.hide_viewport == on:
            item.hide_render = item.hide_viewport = not on
    state = light_state(settings)
    for key in ('Glare', 'Shadow'):
        item = obj(scene, key)
        on = state[key.lower()]
        if item.hide_render == on or item.hide_viewport == on:
            item.hide_render = item.hide_viewport = not on
    apply_lights(scene)
    scene.pop('_wfrl_weather_frame', None)
    # The recording prepares the render from its first snapshot before the animation starts.
    if not keep_segment or scene.as_pointer() not in _RENDER_FRAMES:
        render = scene.render
        set_noise_grid(scene, render.resolution_x, render.resolution_y, render.resolution_percentage)
        # The viewport uses the scene's camera resolution. Exports set it to the output size at 100%.
        filter_width = settings.blur_px * render.resolution_x / 2688
        bounds = render.bl_rna.properties['filter_size']
        render.filter_size = min(bounds.hard_max, max(bounds.hard_min, filter_width))
        render.use_motion_blur = settings.motion_blur
        render.motion_blur_shutter = settings.shutter
    if not keep_segment:
        apply_frame(scene, scene.frame_current + scene.frame_subframe)


def light_state(settings):
    spots = [spot for spot in settings.spots[:SPOT_SLOTS] if spot.enabled]
    return dict(fill=settings.fill_light, spots=spots,
                shadow=settings.fill_light and settings.fill_intensity > 0 and settings.shadow_strength > 0,
                glare=any(spot.halo > 0 and spot.intensity > 0 for spot in spots))


def apply_lights(scene):
    """Write the fill light and the local strong lights into the shared light and look groups."""
    settings = scene.wfrl_synth
    aspect = aspect_of(scene)
    state = light_state(settings)
    nodes, look = _lights_group().nodes, _look_group().nodes

    def put(tree, name, value):
        tree[name].outputs[0].default_value = float(value)

    put(nodes, 'Aspect', aspect)
    angle = math.radians(settings.fill_angle_deg)
    put(nodes, 'Fill_U', settings.fill_x * aspect)
    put(nodes, 'Fill_V', settings.fill_y)
    put(nodes, 'Fill_Cos', math.cos(angle))
    put(nodes, 'Fill_Sin', math.sin(angle))
    put(nodes, 'Fill_HalfW', settings.fill_width * aspect / 2)
    put(nodes, 'Fill_HalfH', settings.fill_height / 2)
    put(nodes, 'Fill_Soft', max(settings.fill_softness, 1e-4))
    put(nodes, 'Fill_Amount', settings.fill_intensity if state['fill'] else 0.0)
    put(look, 'BladeFill', settings.blade_light if state['fill'] else 0.0)
    put(look, 'TowerFill', settings.tower_light if state['fill'] else 0.0)
    put(look, 'WeatherLight', settings.weather_light)
    for index in range(SPOT_SLOTS):
        key = f'Spot{index}_'
        spot = state['spots'][index] if index < len(state['spots']) else None
        if spot is None:
            put(nodes, key + 'Amount', 0.0)
            put(nodes, key + 'Halo', 0.0)
            continue
        angle = math.radians(spot.angle_deg)
        put(nodes, key + 'U', spot.x * aspect)
        put(nodes, key + 'V', spot.y)
        put(nodes, key + 'Cos', math.cos(angle))
        put(nodes, key + 'Sin', math.sin(angle))
        put(nodes, key + 'RU', max(spot.size[0], 1e-4))
        put(nodes, key + 'RV', max(spot.size[1], 1e-4))
        put(nodes, key + 'Core', min(spot.core, .99))
        put(nodes, key + 'Amount', spot.intensity)
        put(nodes, key + 'Halo', spot.halo)
        put(nodes, key + 'HaloR', 2.5 * max(spot.size[0], spot.size[1], 1e-4))
    shadow = obj(scene, 'Shadow').material_slots[0].material
    _set_value(shadow, 'Strength', settings.shadow_strength if state['shadow'] else 0.0)
    _set_value(shadow, 'Gain', settings.gain)


@bpy.app.handlers.persistent
def on_frame_change(scene, depsgraph=None):
    if not is_synth(scene):
        return
    try:
        apply_frame(scene, scene.frame_current + scene.frame_subframe)
    except (ReferenceError, AttributeError, KeyError) as exc:
        scene['wfrl_down_synth_error'] = f'更新画面失败：{exc}'


@bpy.app.handlers.persistent
def _render_pre(scene, *args):
    if is_synth(scene):
        _RENDER_FRAMES[scene.as_pointer()] = scene.frame_current


@bpy.app.handlers.persistent
def _render_end(scene, *args):
    _RENDER_FRAMES.pop(scene.as_pointer(), None)


_HANDLERS = (('frame_change_pre', on_frame_change), ('render_pre', _render_pre),
             ('render_post', _render_end), ('render_complete', _render_end), ('render_cancel', _render_end))


def register_handlers():
    for name, handler in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if handler not in handlers:
            handlers.append(handler)


def unregister_handlers():
    for name, handler in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if handler in handlers:
            handlers.remove(handler)
    _RENDER_FRAMES.clear()
    _PLAN_CACHE.clear()
