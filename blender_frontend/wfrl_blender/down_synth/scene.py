"""Blender scene of the T1 Down synthetic view and its per-frame update.

Everything lies in one image plane seen by an orthographic camera, with
unlit (emission) materials, so the output matches the 2D layout exactly:
ground, tower, blade, then weather overlays and the on-screen text. Image
coordinates ``(u, v)`` in frame heights map to world ``(u - aspect/2, 0.5 - v)``.
A ``frame_change_pre`` handler moves the blade and the overlays, so timeline
playback, scrubbing, motion blur and rendering all evaluate the same state.
"""
from datetime import datetime, timedelta
import json
import math
import os

import bpy
import numpy as np

from . import plan as planning
from . import shapes, textures

SCENE_KEY = 'wfrl_down_synth'
PLAN_KEY = 'wfrl_down_synth_plan'
SCENE_NAME = 'WFRL Down 仿真画面'
PREFIX = 'WFRL_Synth_'
TOWER_LEFT_U = .902
TOWER_CORNER_R = .04
TOWER_BOTTOM_RIGHT_V = .185
RAIN_SLOTS, SNOW_SLOTS, DROP_SLOTS = 700, 500, 40
_Z = dict(ground=0.0, tower=.01, rim=.011, blade=.02, fog=.03, rain=.031, snow=.032, drops=.033,
          noise=.034, vignette=.035, text=.04)
WEEKDAYS = ('星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日')
WEEKDAYS_EN = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')
_CJK_FONTS = ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/msyh.ttf', 'C:/Windows/Fonts/simhei.ttf',
              '/System/Library/Fonts/PingFang.ttc', '/System/Library/Fonts/STHeiti Medium.ttc',
              '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc')
_PLAN_CACHE = {}


def is_synth(scene):
    return scene is not None and bool(scene.get(SCENE_KEY))


def srgb_to_linear(value):
    value = value / 255.0 if value > 1.0 else value
    return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4


def _linear(color):
    return tuple(srgb_to_linear(channel) for channel in color[:3]) + (1.0,)


def aspect_of(scene):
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

    def attribute(self, name):
        node = self.node('ShaderNodeAttribute', attribute_type='GEOMETRY', attribute_name=name)
        return _socket(node.outputs, 'Factor')

    def uv(self):
        node = self.node('ShaderNodeTexCoord')
        separate = self.node('ShaderNodeSeparateXYZ')
        self.link(node.outputs['UV'], separate.inputs[0])
        return separate.outputs[0], separate.outputs[1], node.outputs['UV']


def _look_group():
    name = PREFIX + 'Look'
    group = bpy.data.node_groups.get(name)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    group.interface.new_socket('Color', in_out='INPUT', socket_type='NodeSocketColor')
    group.interface.new_socket('Color', in_out='OUTPUT', socket_type='NodeSocketColor')
    n = _Nodes(group)
    inputs, outputs = n.node('NodeGroupInput'), n.node('NodeGroupOutput')
    saturation = n.node('ShaderNodeHueSaturation')
    _socket(saturation.inputs, 'Hue').default_value = .5
    n.link(n.value('Saturation', 1.0), _socket(saturation.inputs, 'Saturation'))
    n.link(inputs.outputs[0], _socket(saturation.inputs, 'Color'))
    contrast = n.node('ShaderNodeBrightContrast')
    n.link(saturation.outputs[0], _socket(contrast.inputs, 'Color'))
    n.link(n.value('Contrast', 0.0), _socket(contrast.inputs, 'Contrast'))
    tint = n.node('ShaderNodeRGB', 'Tint')
    tint.outputs[0].default_value = (1, 1, 1, 1)
    gain = n.node('ShaderNodeCombineColor', 'GainColor')
    gain_value = n.value('Gain', 1.0)
    for socket in gain.inputs:
        n.link(gain_value, socket)
    scaled = n.mix_color(1.0, tint.outputs[0], gain.outputs[0], 'MULTIPLY')
    result = n.mix_color(1.0, contrast.outputs[0], scaled, 'MULTIPLY')
    n.link(result, outputs.inputs[0])
    return group


def _material(name, *, blended=False):
    material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    material.use_nodes = True
    material.node_tree.nodes.clear()
    material.surface_render_method = 'BLENDED' if blended else 'DITHERED'
    return material, _Nodes(material.node_tree)


def _emit(n, color, alpha=None, look=True):
    if look:
        group = n.node('ShaderNodeGroup')
        group.node_tree = _look_group()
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


def _image_material(name, image):
    material, n = _material(name)
    texture = n.node('ShaderNodeTexImage', 'Image', image=image, interpolation='Linear', extension='EXTEND')
    _emit(n, texture.outputs['Color'])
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
    colored = n.mix_color(n.math('MULTIPLY', red, band_mix), base, _linear((196, 28, 36)))
    colored = n.mix_color(n.math('MULTIPLY', white, band_mix), colored, _linear((232, 234, 236)))
    del s
    _emit(n, colored)
    return material


def _overlay_material(name, color, alpha_builder):
    material, n = _material(name, blended=True)
    amount = n.value('Amount', 0.0)
    alpha = n.math('MULTIPLY', alpha_builder(n), amount, clamp=True)
    _emit(n, color if isinstance(color, tuple) else color(n), alpha, look=name != PREFIX + 'Vignette')
    return material


def _fog_alpha(n):
    _, _, uv = n.uv()
    noise = n.node('ShaderNodeTexNoise', noise_dimensions='4D')
    _socket(noise.inputs, 'Scale').default_value = 2.5
    n.link(uv, noise.inputs['Vector'])
    n.link(n.value('Time', 0.0), _socket(noise.inputs, 'W'))
    return n.math('ADD', .8, n.math('MULTIPLY', n.math('SUBTRACT', noise.outputs['Factor'], .5), .6))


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
    material, n = _material(name, blended=True)
    amount = n.value('Amount', 0.0)
    _, _, uv = n.uv()
    pixels = n.node('ShaderNodeVectorMath', 'PixelGrid', operation='MULTIPLY')
    n.link(uv, pixels.inputs[0])
    pixels.inputs[1].default_value = (width, height, 1.0)
    floor = n.node('ShaderNodeVectorMath', 'PixelFloor', operation='FLOOR')
    n.link(pixels.outputs[0], floor.inputs[0])
    noise = n.node('ShaderNodeTexWhiteNoise', noise_dimensions='4D')
    n.link(floor.outputs[0], noise.inputs['Vector'])
    n.link(n.value('Time', 0.0), noise.inputs['W'])
    # Scaled through the look so the speckle follows the overall brightness and tint.
    grey = n.math('MULTIPLY', noise.outputs['Value'], .75)
    _emit(n, grey, amount)
    return material, pixels


def set_noise_grid(scene, width, height):
    """Sensor noise cells follow the output pixel grid."""
    node = obj(scene, 'Noise').active_material.node_tree.nodes.get('PixelGrid')
    if node is not None:
        node.inputs[1].default_value = (float(width), float(height), 1.0)


def _vignette_alpha(n):
    x, y, _ = n.uv()
    dx = n.math('MULTIPLY', n.math('SUBTRACT', x, .5), 1.77)
    dy = n.math('SUBTRACT', y, .5)
    radius = n.math('SQRT', n.math('ADD', n.math('MULTIPLY', dx, dx), n.math('MULTIPLY', dy, dy)))
    return n.math('POWER', n.math('DIVIDE', n.math('SUBTRACT', radius, .35), .75, clamp=False), 2.0)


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
    grid, _, _ = shapes.outline(0.0)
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
            ('Camera', 'Ground', 'Tower', 'TowerRim', 'Blade', 'Fog', 'Rain', 'Snow', 'Drops', 'Noise',
             'Vignette', 'Stamp', 'Label')}


def obj(scene, key):
    value = scene.get(PREFIX + key)
    return value if isinstance(value, bpy.types.Object) else None


def generate_ground(scene):
    settings = scene.wfrl_synth
    width, height = scene.render.resolution_x, scene.render.resolution_y
    name = PREFIX + 'GroundImage'
    path = bpy.path.abspath(settings.background_image) if settings.background_image else ''
    if path:
        if not os.path.isfile(path):
            raise ValueError('背景图片不存在：' + path)
        image = bpy.data.images.load(path, check_existing=True)
    else:
        pixels = textures.ground(width, height, settings.texture_seed)
        image = _image(name, pixels)
    material = obj(scene, 'Ground').active_material
    material.node_tree.nodes['Image'].image = image
    tower_pixels = textures.tower(1600, 300, settings.texture_seed)
    obj(scene, 'Tower').active_material.node_tree.nodes['Image'].image = _image(PREFIX + 'TowerImage', tower_pixels)


def _image(name, pixels):
    height, width = pixels.shape[:2]
    image = bpy.data.images.get(name)
    if image is None or tuple(image.size) != (width, height):
        if image is not None:
            bpy.data.images.remove(image)
        image = bpy.data.images.new(name, width, height, alpha=False)
    rgba = np.ones((height, width, 4), np.float32)
    rgba[..., :3] = pixels[::-1] / 255.0
    image.pixels.foreach_set(rgba.ravel())
    image.update()
    image.pack()
    return image


def build_scene(width=2688, height=1520):
    """Create the synthetic-view scene; the caller switches the window to it."""
    scene = bpy.data.scenes.new(SCENE_NAME)
    scene[SCENE_KEY] = True
    render = scene.render
    render.engine = 'BLENDER_EEVEE'
    render.resolution_x, render.resolution_y, render.resolution_percentage = width, height, 100
    render.film_transparent = False
    scene.view_settings.view_transform, scene.view_settings.look = 'Standard', 'None'
    scene.eevee.taa_render_samples, scene.eevee.taa_samples = 8, 8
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

    ground = _plane(scene, PREFIX + 'Ground', _Z['ground'], _image_material(PREFIX + 'Ground', None), aspect)
    tower = _tower(scene, _image_material(PREFIX + 'Tower', None), aspect)
    rim_material, n = _material(PREFIX + 'TowerRim')
    _emit(n, _linear((22, 24, 24)))
    rim = _tower_rim(scene, rim_material, aspect)
    blade = _blade(scene, _blade_material())
    fog = _plane(scene, PREFIX + 'Fog', _Z['fog'], _overlay_material(PREFIX + 'Fog', _fog_color, _fog_alpha),
                 aspect, .01)
    rain = _quads(scene, PREFIX + 'Rain', RAIN_SLOTS,
                  _overlay_material(PREFIX + 'Rain', _linear((214, 220, 226)), _streak_alpha), _Z['rain'])
    snow = _quads(scene, PREFIX + 'Snow', SNOW_SLOTS,
                  _overlay_material(PREFIX + 'Snow', _linear((240, 242, 245)), _disc_alpha), _Z['snow'])
    drops = _quads(scene, PREFIX + 'Drops', DROP_SLOTS,
                   _overlay_material(PREFIX + 'Drops', _linear((200, 206, 212)), _drop_alpha), _Z['drops'])
    noise_material, _ = _noise_material(PREFIX + 'Noise', width, height)
    noise = _plane(scene, PREFIX + 'Noise', _Z['noise'], noise_material, aspect, .01)
    vignette = _plane(scene, PREFIX + 'Vignette', _Z['vignette'],
                      _overlay_material(PREFIX + 'Vignette', (0.0, 0.0, 0.0, 1.0), _vignette_alpha), aspect, .01)
    text_material, n = _material(PREFIX + 'Text')
    _emit(n, _linear((236, 236, 236)), look=False)
    stamp = _text(scene, PREFIX + 'Stamp', text_material, .03, 'LEFT')
    label = _text(scene, PREFIX + 'Label', text_material, .03, 'RIGHT')
    for key, value in dict(Camera=camera, Ground=ground, Tower=tower, TowerRim=rim, Blade=blade, Fog=fog,
                           Rain=rain, Snow=snow, Drops=drops, Noise=noise, Vignette=vignette,
                           Stamp=stamp, Label=label).items():
        scene[PREFIX + key] = value
    return scene


def validate(scene):
    if not is_synth(scene):
        return False, '当前不是 Down 仿真画面场景'
    missing = [key for key, value in _objects(scene).items() if not isinstance(value, bpy.types.Object)]
    if missing:
        return False, '场景对象缺失：' + '、'.join(missing)
    return True, ''


# ----------------------------------------------------------------------------- plan

def config_from(settings, aspect):
    return planning.PlanConfig(
        fps=settings.fps, length_mode=settings.length_mode, passes=settings.passes, duration_s=settings.duration_s,
        rpm_mode=settings.rpm_mode, rpm=settings.rpm, rpm_min=settings.rpm_min, rpm_max=settings.rpm_max,
        span_deg=settings.span_deg, shape_mode=settings.shape_mode, level=settings.level,
        sequence=settings.sequence, level_min=settings.level_min, level_max=settings.level_max,
        discrete_levels=settings.discrete_levels, transition_probability=settings.transition_probability,
        track_mode=settings.track_mode, track_y=settings.track_y, track_slope=settings.track_slope,
        track_y_min=settings.track_y_min, track_y_max=settings.track_y_max, slope_max=settings.slope_max,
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
    mesh = blade.data
    grid, left, right = shapes.outline(state['level'] if state['visible'] else 0.0)
    rows = len(grid)
    if not state['visible']:
        blade.location = (aspect * 4, 0, 0)
        return
    blade.location = (0, 0, 0)
    u, v = state['tip_u'], state['tip_v']
    xs = np.r_[u + left, u + right] - aspect / 2
    ys = .5 - (v + np.r_[grid, grid])
    co = np.column_stack([xs, ys, np.full(2 * rows, _Z['blade'])]).astype(np.float32)
    mesh.vertices.foreach_set('co', co.ravel())
    level = state['level']
    band = shapes.band_coordinate(level, np.r_[grid, grid])
    amplitude = .35 + .65 * min(level / 2.0, 1.0)
    highlight = amplitude * np.exp(-np.r_[grid, grid] / .10)
    mesh.attributes['band'].data.foreach_set('value', band.astype(np.float32))
    mesh.attributes['band_mix'].data.foreach_set('value', np.full(2 * rows, shapes.band_mix(level), np.float32))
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
    rain = obj(scene, 'Rain')
    count = int(round(RAIN_SLOTS * settings.rain))
    if count:
        params = np.random.default_rng(seed).random((RAIN_SLOTS, 4))[:count]
        length = .05 + .09 * params[:, 2]
        speed = 2.6 + 1.6 * params[:, 3]                       # frame heights per second
        span = 1.0 + length
        travel = (params[:, 1] * span + speed * time_s) % span - length / 2
        slant = math.radians(settings.rain_angle_deg)
        centers = np.column_stack([params[:, 0] * (aspect + .4) - .2 + travel * math.tan(slant), travel])
        _quad_update(rain, RAIN_SLOTS, centers, .0011 + .0008 * params[:, 3], length / 2, -slant, _Z['rain'],
                     aspect)
    else:
        _quad_update(rain, RAIN_SLOTS, np.zeros((0, 2)), 0, 0, 0, _Z['rain'], aspect)
    snow = obj(scene, 'Snow')
    count = int(round(SNOW_SLOTS * settings.snow))
    if count:
        params = np.random.default_rng(seed + 1).random((SNOW_SLOTS, 5))[:count]
        speed = .12 + .2 * params[:, 2]
        travel = (params[:, 1] * 1.05 + speed * time_s) % 1.05 - .025
        drift = .02 * np.sin(2 * np.pi * (params[:, 3] + .3 * time_s * (1 + params[:, 4])))
        size = .003 + .006 * params[:, 4] ** 2
        centers = np.column_stack([params[:, 0] * aspect + drift, travel])
        _quad_update(snow, SNOW_SLOTS, centers, size, size, 0.0, _Z['snow'], aspect)
    else:
        _quad_update(snow, SNOW_SLOTS, np.zeros((0, 2)), 0, 0, 0, _Z['snow'], aspect)
    drops = obj(scene, 'Drops')
    count = int(round(DROP_SLOTS * settings.lens_drops))
    if count:
        params = np.random.default_rng(seed + 2).random((DROP_SLOTS, 3))[:count]
        size = .01 + .03 * params[:, 2] ** 2
        centers = np.column_stack([params[:, 0] * aspect, params[:, 1]])
        _quad_update(drops, DROP_SLOTS, centers, size, size * .9, 0.0, _Z['drops'], aspect)
    else:
        _quad_update(drops, DROP_SLOTS, np.zeros((0, 2)), 0, 0, 0, _Z['drops'], aspect)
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


def apply_frame(scene, frame):
    plan = current_plan(scene)
    if plan is None or not validate(scene)[0]:
        return None
    aspect = aspect_of(scene)
    time_s = planning.frame_time(plan, frame)
    state = planning.state_at(plan, time_s)
    _blade_update(scene, state, aspect)
    _weather_update(scene, time_s, aspect)
    _text_update(scene, time_s, aspect)
    return state


# ----------------------------------------------------------------------------- look

PRESETS = {
    'CLEAR': dict(shutter=0.5, gain=1.0, contrast=0.0, saturation=1.0, tint=(1, 1, 1), fog=0.0, rain=0.0, snow=0.0,
                  lens_drops=0.0, noise=.02, blur_px=1.5, vignette=.1, motion_blur=False),
    'OVERCAST': dict(shutter=0.5, gain=.78, contrast=-.12, saturation=.75, tint=(.95, .98, 1.03), fog=.08, rain=0.0,
                     snow=0.0, lens_drops=0.0, noise=.03, blur_px=1.8, vignette=.15, motion_blur=False),
    'RAIN': dict(shutter=0.25, gain=.68, contrast=-.15, saturation=.65, tint=(.93, .97, 1.04), fog=.18, rain=.45, snow=0.0,
                 lens_drops=.35, noise=.04, blur_px=2.4, vignette=.2, motion_blur=True),
    'HEAVY_RAIN': dict(shutter=0.35, gain=.55, contrast=-.25, saturation=.5, tint=(.92, .96, 1.05), fog=.32, rain=1.0,
                       snow=0.0, lens_drops=.8, noise=.06, blur_px=3.2, vignette=.25, motion_blur=True),
    'FOG': dict(shutter=0.5, gain=.9, contrast=-.3, saturation=.45, tint=(1, 1, 1), fog=.55, rain=0.0, snow=0.0,
                lens_drops=0.0, noise=.03, blur_px=3.0, vignette=.1, motion_blur=False),
    'DUST': dict(shutter=0.5, gain=.85, contrast=-.25, saturation=.7, tint=(1.08, .98, .82), fog=.4, rain=0.0, snow=0.0,
                 lens_drops=0.0, noise=.04, blur_px=2.6, vignette=.15, motion_blur=False),
    'SNOW': dict(shutter=0.5, gain=.92, contrast=-.18, saturation=.6, tint=(.96, .99, 1.04), fog=.22, rain=0.0, snow=.6,
                 lens_drops=.1, noise=.03, blur_px=2.2, vignette=.15, motion_blur=False),
    'DUSK': dict(shutter=0.35, gain=.42, contrast=-.1, saturation=.55, tint=(1.05, .9, .8), fog=.05, rain=0.0, snow=0.0,
                 lens_drops=0.0, noise=.08, blur_px=2.0, vignette=.3, motion_blur=True),
    'NIGHT': dict(shutter=0.5, gain=.16, contrast=-.05, saturation=.3, tint=(.85, .92, 1.1), fog=.0, rain=0.0, snow=0.0,
                  lens_drops=0.0, noise=.16, blur_px=2.6, vignette=.4, motion_blur=True),
    'NIGHT_IR': dict(shutter=0.4, gain=.55, contrast=.1, saturation=0.0, tint=(1, 1, 1), fog=.06, rain=0.0, snow=0.0,
                     lens_drops=0.0, noise=.12, blur_px=2.4, vignette=.45, motion_blur=True),
}


def apply_preset(settings, preset):
    values = PRESETS.get(preset)
    if values is None:
        return
    settings['_applying_preset'] = True
    try:
        for key, value in values.items():
            setattr(settings, key, value)
    finally:
        settings['_applying_preset'] = False


def apply_look(scene):
    if not validate(scene)[0]:
        return
    settings = scene.wfrl_synth
    group = _look_group()
    group.nodes['Saturation'].outputs[0].default_value = settings.saturation
    group.nodes['Contrast'].outputs[0].default_value = settings.contrast
    group.nodes['Gain'].outputs[0].default_value = settings.gain
    group.nodes['Tint'].outputs[0].default_value = tuple(settings.tint) + (1.0,)
    fog = obj(scene, 'Fog').active_material
    _set_value(fog, 'Amount', settings.fog)
    fog.node_tree.nodes['FogColor'].outputs[0].default_value = tuple(settings.fog_color) + (1.0,)
    _set_value(obj(scene, 'Rain').active_material, 'Amount', .55)
    _set_value(obj(scene, 'Snow').active_material, 'Amount', .9)
    _set_value(obj(scene, 'Drops').active_material, 'Amount', .45)
    _set_value(obj(scene, 'Noise').active_material, 'Amount', settings.noise)
    _set_value(obj(scene, 'Vignette').active_material, 'Amount', settings.vignette)
    for key, on in (('Fog', settings.fog > 0), ('Rain', settings.rain > 0), ('Snow', settings.snow > 0),
                    ('Drops', settings.lens_drops > 0), ('Noise', settings.noise > 0),
                    ('Vignette', settings.vignette > 0), ('Tower', settings.show_tower),
                    ('TowerRim', settings.show_tower)):
        item = obj(scene, key)
        if item.hide_render == on or item.hide_viewport == on:
            item.hide_render = item.hide_viewport = not on
    render = scene.render
    render.filter_size = settings.blur_px
    render.use_motion_blur = settings.motion_blur
    render.motion_blur_shutter = settings.shutter
    apply_frame(scene, scene.frame_current)


@bpy.app.handlers.persistent
def on_frame_change(scene, depsgraph=None):
    if not is_synth(scene):
        return
    try:
        apply_frame(scene, scene.frame_current + scene.frame_subframe)
    except (ReferenceError, AttributeError, KeyError) as exc:
        scene['wfrl_down_synth_error'] = f'更新画面失败：{exc}'
