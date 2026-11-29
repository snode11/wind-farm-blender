"""Sidebar, settings and operators of the T1 Down synthetic view."""
import os

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import export
from . import plan as planning
from . import recorder
from . import scene as synth

CATEGORY = 'Down 仿真画面'
PRESET_ITEMS = (
    ('CLEAR', '晴天', '光照充足，画面清晰'),
    ('OVERCAST', '阴天', '亮度与对比度降低'),
    ('RAIN', '雨天', '雨丝、镜头水滴、轻雾与运动模糊'),
    ('HEAVY_RAIN', '暴雨', '密集雨丝、大量水滴与雾化'),
    ('FOG', '雾天', '低对比度浓雾'),
    ('DUST', '沙尘', '偏黄的浑浊雾化'),
    ('SNOW', '雪天', '飘雪与轻雾'),
    ('DUSK', '傍晚', '暗光、偏暖与噪声'),
    ('NIGHT', '夜间', '极暗光、强噪声与运动模糊'),
    ('NIGHT_IR', '夜间红外', '黑白补光画面与噪声'),
    ('NIGHT_FILL', '夜间补光灯', '黑白红外画面，矩形光束照亮范围内的地面、叶片和塔筒，叶片在地面投影'),
    ('CUSTOM', '自定义', '手动调整的成像参数'),
)
_PREVIOUS_SCENE = {}


def _scene_of(settings):
    return settings.id_data


def _plan_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_quiet():
        return
    if synth.is_synth(scene) and not export.busy():
        synth.rebuild_plan(scene)


def _look_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_quiet():
        return
    if not settings.get('_applying_preset') and settings.preset != 'CUSTOM':
        settings['_applying_preset'] = True
        settings.preset = 'CUSTOM'
        settings['_applying_preset'] = False
    if synth.is_synth(scene):
        synth.apply_look(scene)


def _preset_changed(settings, context):
    if settings.get('_applying_preset') or synth.is_quiet():
        return
    synth.apply_preset(settings, settings.preset)
    scene = _scene_of(settings)
    if synth.is_synth(scene):
        synth.apply_look(scene)


def _light_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_synth(scene) and not synth.is_quiet():
        synth.apply_look(scene)


def _frame_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_synth(scene) and not synth.is_quiet():
        synth.apply_frame(scene, scene.frame_current)


def _show_selected_background(scene, *, refresh=False):
    try:
        synth.generate_ground(scene, refresh=refresh)
    except (ValueError, RuntimeError) as exc:
        scene['wfrl_down_synth_error'] = str(exc)
        return str(exc)
    finally:
        synth.prune_background_images()
    scene.pop('wfrl_down_synth_error', None)
    return None


def _background_changed(item, context):
    """Show the selected background when its settings or the selection changes."""
    scene = item.id_data
    if synth.is_synth(scene) and not synth.is_quiet() and not export.busy():
        _show_selected_background(scene)


def _background_mode_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_synth(scene) and not synth.is_quiet() and not export.busy():
        synth.apply_frame(scene, scene.frame_current)
        synth.apply_look(scene)


def _plan(**kwargs):
    kwargs.setdefault('update', _plan_changed)
    return kwargs


def _look(**kwargs):
    kwargs.setdefault('update', _look_changed)
    return kwargs


def _light(**kwargs):
    kwargs.setdefault('update', _light_changed)
    return kwargs


class WFRL_SynthBackground(bpy.types.PropertyGroup):
    """A procedural ground texture or an image mapped across the frame."""
    name: StringProperty(name='名称', default='背景')
    kind: EnumProperty(name='类型', items=(('PROCEDURAL', '程序地面', '按纹理种子生成地面与塔筒纹理'),
                                         ('IMAGE', '图片', '使用图片作为背景')),
                       default='PROCEDURAL', update=_background_changed)
    image_path: StringProperty(name='图片', subtype='FILE_PATH', default='', update=_background_changed)
    fit: EnumProperty(name='图片适配', items=(('COVER', '居中裁切', '保持图片比例，居中裁切至铺满画面'),
                                            ('STRETCH', '拉伸铺满', '拉伸整张图片至画面大小')),
                      default='COVER', update=_background_changed)
    texture_seed: IntProperty(name='纹理种子', default=1, min=0, update=_background_changed)
    show_tower: BoolProperty(name='显示塔筒', default=True, update=_background_changed,
                             description='图片已含塔筒时关闭合成塔筒')


class WFRL_SynthSpot(bpy.types.PropertyGroup):
    """One local strong light; position as fractions of the frame, size in frame heights."""
    enabled: BoolProperty(**_light(name='启用', default=True))
    x: FloatProperty(**_light(name='水平位置', description='0 为画面左缘，1 为右缘', default=.5, min=0.0, max=1.0,
                              subtype='FACTOR'))
    y: FloatProperty(**_light(name='纵向位置', description='0 为画面上缘，1 为下缘', default=.6, min=0.0, max=1.0,
                              subtype='FACTOR'))
    size: FloatVectorProperty(**_light(name='半轴', description='椭圆光斑的两个半轴，以画面高度为单位', size=2,
                                       default=(.06, .035), min=.002, max=1.0, precision=3, step=.5))
    angle_deg: FloatProperty(**_light(name='旋转', default=-30.0, min=-180.0, max=180.0))
    intensity: FloatProperty(**_light(name='强度', description='叠加到地面、叶片和塔筒上的照度，以晴天亮度为 1',
                                      default=3.0, min=0.0, max=30.0, soft_max=10.0))
    core: FloatProperty(**_light(name='光斑硬度', description='0 为由中心起逐渐衰减，接近 1 为边缘锐利',
                                 default=.25, min=0.0, max=.95, subtype='FACTOR'))
    halo: FloatProperty(**_light(name='光晕', description='镜头眩光光晕的不透明度', default=.12, min=0.0, max=1.0,
                                 subtype='FACTOR'))


class WFRL_SynthSettings(bpy.types.PropertyGroup):
    # Blade schedule.
    fps: IntProperty(**_plan(name='帧率', default=25, min=1, max=120))
    length_mode: EnumProperty(**_plan(name='长度', items=(('PASSES', '按划过次数', ''), ('DURATION', '按时长', '')),
                                      default='PASSES'))
    passes: IntProperty(**_plan(name='划过次数', default=6, min=1, max=10000))
    duration_s: FloatProperty(**_plan(name='时长', default=10.0, min=.2, max=3600.0, unit='TIME_ABSOLUTE'))
    rpm_mode: EnumProperty(**_plan(name='转速', items=(('FIXED', '固定', ''), ('RANDOM', '随机', '')),
                                   default='FIXED'))
    rpm: FloatProperty(**_plan(name='转速 rpm', default=12.0, min=.5, max=40.0))
    rpm_min: FloatProperty(**_plan(name='最小 rpm', default=8.0, min=.5, max=40.0))
    rpm_max: FloatProperty(**_plan(name='最大 rpm', default=14.0, min=.5, max=40.0))
    span_deg: FloatProperty(**_plan(name='画面覆盖角度', description='画面宽度对应的叶轮转角，决定划过速度',
                                    default=30.0, min=1.0, max=90.0))
    shape_mode: EnumProperty(**_plan(name='形态', items=(
        ('FIXED', '固定', '每次划过使用同一挠度等级'),
        ('SEQUENCE', '序列', '按序列逐次指定'),
        ('RANDOM', '随机', '每次划过随机挠度等级')), default='SEQUENCE'))
    level: FloatProperty(**_plan(name='挠度等级', description='0～4，小数为两档参考形态之间的过渡',
                                 default=0.0, min=0.0, max=4.0, step=10))
    sequence: StringProperty(**_plan(
        name='形态序列', default='0, 3, 2',
        description='逐次划过的挠度等级，逗号分隔并循环使用，每次划过在入画前确定形态；'
                    '可附加 @轨迹高度、/斜率、r转速，如 2@0.5/-0.05r10'))
    level_min: FloatProperty(**_plan(name='最小等级', default=0.0, min=0.0, max=4.0, step=10))
    level_max: FloatProperty(**_plan(name='最大等级', default=4.0, min=0.0, max=4.0, step=10))
    discrete_levels: BoolProperty(**_plan(name='仅用参考等级', description='只取 0、0.5、1、2、3、4',
                                          default=False))
    tip_sway: FloatProperty(**_plan(name='叶尖摆动', description='叶片在画面中时叶尖的横向摆动幅度，以画面高度为单位；'
                                                              '只影响叶尖附近，整体形态不变',
                                    default=.004, min=0.0, max=planning.MAX_TIP_SWAY, step=.05, precision=4))
    tip_sway_hz: FloatProperty(**_plan(name='摆动频率', default=1.5, min=0.0, max=10.0))
    track_mode: EnumProperty(**_plan(name='轨迹', items=(('FIXED', '指定', ''), ('RANDOM', '随机', '')),
                                     default='FIXED'))
    track_y: FloatProperty(**_plan(name='轨迹高度', description='画面中心处叶尖轨迹的纵向位置（0 顶部，1 底部）',
                                   default=.55, min=0.0, max=1.0, subtype='FACTOR'))
    track_slope: FloatProperty(**_plan(name='轨迹斜率', description='向右为正时右端偏下；绝对值不超过 0.1',
                                       default=0.0, min=-planning.MAX_SLOPE, max=planning.MAX_SLOPE, step=1,
                                       precision=3))
    track_y_min: FloatProperty(**_plan(name='最小高度', default=.35, min=0.0, max=1.0, subtype='FACTOR'))
    track_y_max: FloatProperty(**_plan(name='最大高度', default=.75, min=0.0, max=1.0, subtype='FACTOR'))
    slope_max: FloatProperty(**_plan(name='最大斜率', default=.05, min=0.0, max=planning.MAX_SLOPE, step=1,
                                     precision=3))
    climb: BoolProperty(**_plan(name='叶尖爬升', default=False,
                                description='叶尖经过画面水平中线附近时离开直线轨迹，向上或向下凸出'))
    climb_shape: EnumProperty(**_plan(name='爬升轨迹', items=(
        ('STEP', '台阶', '逐级抬升到最高再逐级回落；1 级为一段平台'),
        ('SAWTOOTH', '锯齿', '线性爬升后立即回落，重复齿数次')), default='STEP'))
    climb_direction: EnumProperty(**_plan(name='凸出方向', items=(
        ('UP', '上凸', ''), ('DOWN', '下凸', ''), ('RANDOM', '随机', '每次划过随机上凸或下凸')),
        default='RANDOM'))
    climb_px_min: FloatProperty(**_plan(name='最小高度 px', description='以 2688 × 1520 画面像素计，其他导出尺寸按比例缩放',
                                        default=10.0, min=0.0, max=planning.MAX_CLIMB_PX))
    climb_px_max: FloatProperty(**_plan(name='最大高度 px', description='每次划过在最小与最大高度之间随机取值',
                                        default=40.0, min=0.0, max=planning.MAX_CLIMB_PX))
    climb_width: FloatProperty(**_plan(name='爬升区间', description='以画面水平中线为中心的区间宽度，占画面宽度的比例',
                                       default=.4, min=.02, max=1.0, subtype='FACTOR'))
    climb_count: IntProperty(**_plan(name='级数／齿数', default=1, min=1, max=planning.MAX_CLIMB_COUNT))
    climb_probability: FloatProperty(**_plan(name='爬升概率', description='发生爬升的划过所占比例',
                                             default=1.0, min=0.0, max=1.0, subtype='FACTOR'))
    seed: IntProperty(**_plan(name='序列种子', default=1, min=0))

    # Backgrounds.
    backgrounds: CollectionProperty(type=WFRL_SynthBackground)
    background_index: IntProperty(name='背景', default=0, min=0, update=_background_changed)
    background_mode: EnumProperty(name='背景切换', items=(
        ('FIXED', '固定', '始终使用选中的背景'),
        ('SEQUENCE', '序列', '按列表顺序轮换，在叶片不在画面时切换'),
        ('RANDOM', '随机', '每组划过随机选一个背景，在叶片不在画面时切换')),
        default='FIXED', update=_background_mode_changed)
    background_passes: IntProperty(name='每个背景划过次数', default=1, min=1, max=1000,
                                   update=_background_mode_changed)
    background_seed: IntProperty(name='背景随机种子', default=1, min=0, update=_background_mode_changed)

    # Imaging conditions.
    preset: EnumProperty(name='成像条件', items=PRESET_ITEMS, default='CLEAR', update=_preset_changed)
    gain: FloatProperty(**_look(name='亮度', description='地面、塔筒与叠加层的亮度；叶片亮度单独设置',
                                default=1.0, min=0.0, max=2.0))
    blade_gain: FloatProperty(**_look(name='叶片亮度', description='叶片本身的亮度，不随画面亮度变化；'
                                                               '补光与强光仍叠加在叶片上',
                                      default=1.0, min=0.0, max=3.0, soft_max=2.0, precision=2))
    contrast: FloatProperty(**_look(name='对比度', description='以线性 18% 灰为枢轴，整幅场景的斜率为 1 加对比度', default=0.0, min=-.8, max=.8))
    saturation: FloatProperty(**_look(name='饱和度', description='按整幅场景的线性 Rec.709 亮度去饱和，大于 1 时外推', default=1.0, min=0.0, max=2.0))
    ir_mode: BoolProperty(**_look(name='红外叶尖色带', description='按近红外反射亮度显示红色叶尖带', default=False))
    ir_red_level: FloatProperty(**_look(name='红带相对白带亮度', default=.85, min=0.0, max=1.2,
                                        description='红外画面中红带相对白带的亮度；默认值为假设，待现场红外画面确认'))
    tint: FloatVectorProperty(**_look(name='色调', description='曝光和对比度之后整幅场景的 RGB 乘数', subtype='COLOR', size=3, default=(1.0, 1.0, 1.0), min=0.0,
                                      max=2.0, soft_max=1.5))
    fog: FloatProperty(**_look(name='雾', default=0.0, min=0.0, max=1.0, subtype='FACTOR'))
    fog_near: FloatProperty(**_look(name='近处雾量比例', default=.5, min=0.0, max=1.0, subtype='FACTOR',
                                    description='叶片与塔筒所受雾量相对地面的比例；默认值为假设，待现场画面确认'))
    fog_light: FloatProperty(**_light(name='雾受光比例', default=1.0, min=0.0, max=2.0,
                                     description='远雾与近雾所受地面补光和局部强光的倍数。默认值为假设，待现场画面确认'))
    fog_color: FloatVectorProperty(**_look(name='雾颜色', subtype='COLOR', size=3, default=(.52, .52, .52),
                                           min=0.0, max=1.0))
    rain: FloatProperty(**_look(name='雨', default=0.0, min=0.0, max=1.0, subtype='FACTOR',
                                description='控制雨丝数量，长度随投影速度和快门曝光时长变化'))
    rain_angle_deg: FloatProperty(**_look(name='雨丝倾角', default=12.0, min=-45.0, max=45.0))
    precip_mode: EnumProperty(**_look(name='雨雪方向', description='降水的画面投影方式，待现场雨天画面确认', items=(
        ('SCREEN', '画面向下', '雨丝按倾角下落，雪花向下飘动'),
        ('NADIR', '汇向天底', '雨丝与雪花向消失点移动，越接近消失点越短')), default='SCREEN'))
    nadir_u: FloatProperty(**_look(name='消失点 U', default=1.34, soft_min=-2.0, soft_max=3.0, precision=3,
                                   description='距画面左缘的画面高度数，向右为正，默认取参考画幅塔筒底缘中点'))
    nadir_v: FloatProperty(**_look(name='消失点 V', default=.21, soft_min=-2.0, soft_max=3.0, precision=3,
                                   description='距画面上缘的画面高度数，向下为正，可位于画外'))
    snow: FloatProperty(**_look(name='雪', default=0.0, min=0.0, max=1.0, subtype='FACTOR'))
    lens_drops: FloatProperty(**_look(name='镜头水滴', default=0.0, min=0.0, max=1.0, subtype='FACTOR',
                                      description='控制下滑水滴的数量。水滴折射并模糊其后方的完整画面，边缘受天气光照。'
                                                  '折射与失焦的默认值为假设，待现场画面确认'))
    noise: FloatProperty(**_look(name='18% 灰相对噪声', default=.0225167, min=0.0, max=.6, precision=4,
                                 description='线性 18% 灰处含读出项的标准差除以 0.18，0 关闭感测器噪声'))
    read_noise: FloatProperty(**_look(name='读出底噪', default=.0008, min=0.0, max=.04, precision=4, step=.01,
                                      description='线性绝对标准差，上限为 0.18 × 相对噪声。默认值为假设，待现场画面确认'))
    blur_px: FloatProperty(**_look(name='光学模糊', description='按 2688 像素宽标定，随输出宽度缩放，仅模糊场景', default=1.5,
                                   min=.5, max=12.0))
    vignette: FloatProperty(**_look(name='暗角', default=.1, min=0.0, max=1.0, subtype='FACTOR'))
    motion_blur: BoolProperty(**_look(name='运动模糊', default=False))
    shutter: FloatProperty(**_look(name='快门', description='每帧曝光时长（帧）。雨丝长度与雪花拖影始终按此时长计算',
                                   default=.5, min=.05, max=2.0))
    rolling_shutter_ms: FloatProperty(**_look(name='卷帘读出时间 (ms)', default=0.0, min=0.0, max=50.0,
                                              description='读出时间，待现场相机规格确认。0 为全局快门。帧时刻对应裁切后输出首行中心，'
                                                          '自上而下读至末行。录制时按段生效。默认值为假设，待现场画面确认'))
    weather_seed: IntProperty(**_look(name='天气种子', default=1, min=0))

    # Lights.
    fill_light: BoolProperty(**_look(name='矩形补光灯', default=False,
                                     description='补光灯在地面上照出带软边的矩形亮区，并照亮近处叶片与塔筒'))
    fill_x: FloatProperty(**_light(name='中心水平位置', description='0 为画面左缘，1 为右缘', default=.68,
                                   min=-.5, max=1.5, subtype='FACTOR'))
    fill_y: FloatProperty(**_light(name='中心纵向位置', description='0 为画面上缘，1 为下缘', default=.42,
                                   min=-.5, max=1.5, subtype='FACTOR'))
    fill_width: FloatProperty(**_light(name='宽度', description='占画面宽度的比例', default=.72, min=.02, max=3.0))
    fill_height: FloatProperty(**_light(name='高度', description='占画面高度的比例', default=.62, min=.02, max=3.0))
    fill_angle_deg: FloatProperty(**_light(name='旋转', default=-4.0, min=-90.0, max=90.0))
    fill_softness: FloatProperty(**_light(name='边缘柔和', description='亮区边缘过渡宽度，以画面高度为单位',
                                          default=.07, min=0.0, max=.5))
    fill_falloff: FloatProperty(**_light(name='中心至边缘衰减', default=.3, min=0.0, max=1.0, subtype='FACTOR',
                                        description='按距灯心的归一化距离平方衰减，0 为均匀。默认值为假设，待现场画面确认'))
    fill_intensity: FloatProperty(**_light(name='地面照度', description='以晴天亮度为 1', default=.6, min=0.0,
                                           max=10.0))
    blade_light: FloatProperty(**_light(name='叶片受光', description='近处叶片的照度，较大时过曝发白',
                                        default=2.0, min=0.0, max=20.0))
    tower_light: FloatProperty(**_light(name='塔筒受光', default=.7, min=0.0, max=20.0))
    weather_light: FloatProperty(**_light(name='雨雪与水滴受光比例', default=1.0, min=0.0, max=2.0,
                                          description='雨丝、雪花和镜头水滴所受补光与局部强光相对叶片的比例'))
    shadow_strength: FloatProperty(**_light(name='叶片阴影', description='叶片在补光亮区中投下的阴影浓度',
                                            default=.85, min=0.0, max=1.0, subtype='FACTOR'))
    shadow_offset: FloatVectorProperty(**_light(name='阴影偏移', description='阴影相对叶片的偏移（右、下为正），以画面高度为单位',
                                                size=2, default=(-.05, .01), min=-.5, max=.5, precision=3,
                                                step=.5))
    spots: CollectionProperty(type=WFRL_SynthSpot)
    spot_index: IntProperty(name='强光', default=0, min=0)

    # On-screen text.
    stamp: BoolProperty(name='显示叠加文字', default=True, update=_frame_changed)
    stamp_start: StringProperty(name='起始时间', default='2026-09-17 17:41:51', update=_frame_changed,
                                description='格式 YYYY-MM-DD HH:MM:SS，随画面时间递增')
    camera_label: StringProperty(name='相机标签', default='ZC-14', update=_frame_changed)

    # Export.
    record_passes: IntProperty(name='每条划过次数', default=3, min=1, max=50)
    export_format: EnumProperty(name='格式', items=(('MP4', 'MP4 (H.264)', ''), ('PNG', 'PNG 序列', '')),
                                default='MP4')
    export_scale: EnumProperty(name='分辨率', items=(
        ('100', '2688 × 1520', '正式分辨率'),
        ('720', '1280 × 720', '720p；宽度铺满整幅画面，上下各裁去约 0.3%'),
        ('50', '1344 × 760', '快速预览')), default='100')


def _view_camera(context):
    screen = context.window.screen if context.window else None
    for area in screen.areas if screen else ():
        if area.type != 'VIEW_3D':
            continue
        space = area.spaces.active
        space.shading.type = 'MATERIAL'
        space.shading.use_compositor = 'CAMERA'
        space.overlay.show_overlays = False
        space.region_3d.view_perspective = 'CAMERA'
        space.lock_camera = False


def _previous_scene():
    previous = bpy.data.scenes.get(_PREVIOUS_SCENE.get('name', ''))
    if previous is not None and not synth.is_synth(previous):
        return previous
    return next((item for item in bpy.data.scenes if not synth.is_synth(item)), None)


def _entry_scene():
    candidates = [scene for scene in bpy.data.scenes if synth.is_synth(scene)]
    candidates.sort(key=lambda scene: scene.session_uid != _PREVIOUS_SCENE.get('synth_uid'))
    return next((scene for scene in candidates if synth.validate(scene)[0]), candidates[0] if candidates else None)


class WFRL_OT_SynthEnter(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_enter'
    bl_label = '创建 / 进入 Down 仿真场景'
    bl_description = '在独立场景中生成 T1 Down 视角的合成叶片画面'
    bl_options = {'REGISTER'}

    recreate: BoolProperty(name='重新创建场景', default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        current = context.scene
        if synth.is_synth(current):
            existing, previous = current, _previous_scene()
        else:
            existing, previous = _entry_scene(), current
        if previous is not None:
            _PREVIOUS_SCENE['name'] = previous.name
        else:
            _PREVIOUS_SCENE.clear()
        created = existing is None or (self.recreate and existing == current)
        scene = synth.build_scene() if created else existing
        if context.window:
            context.window.scene = scene
        _PREVIOUS_SCENE['synth_uid'] = scene.session_uid
        if created and existing is not None:
            name = existing.name
            synth.remove_scene(existing)
            scene.name = name
        if not created and not synth.validate(scene)[0]:
            return {'FINISHED'}
        synth.ensure_backgrounds(scene.wfrl_synth)
        if created:
            synth.apply_preset(scene.wfrl_synth, scene.wfrl_synth.preset)
            try:
                synth.generate_ground(scene)
            except (ValueError, RuntimeError) as exc:
                self.report({'WARNING'}, str(exc))
        synth.rebuild_plan(scene)
        synth.apply_look(scene)
        _view_camera(context)
        return {'FINISHED'}


class WFRL_OT_SynthLeave(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_leave'
    bl_label = '返回原场景'
    bl_options = {'REGISTER'}

    def execute(self, context):
        target = _previous_scene()
        if target is None:
            self.report({'WARNING'}, '没有可返回的场景')
            return {'CANCELLED'}
        if synth.is_synth(context.scene):
            _PREVIOUS_SCENE['synth_uid'] = context.scene.session_uid
        context.window.scene = target
        return {'FINISHED'}


class WFRL_OT_SynthBackground(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_background'
    bl_label = '更新背景'
    bl_description = '重新载入选中背景的图片或纹理'
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def execute(self, context):
        error = _show_selected_background(context.scene, refresh=True)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class WFRL_OT_SynthBackgroundAdd(bpy.types.Operator, ImportHelper):
    bl_idname = 'wfrl.down_synth_background_add'
    bl_label = '添加背景图片'
    bl_description = '选择一张或多张图片加入背景列表'
    bl_options = {'REGISTER', 'UNDO'}
    filter_glob: StringProperty(default='*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.exr', options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def execute(self, context):
        settings = context.scene.wfrl_synth
        synth.ensure_backgrounds(settings)
        names = [item.name for item in self.files if item.name] or [os.path.basename(self.filepath)]
        folder = self.directory or os.path.dirname(self.filepath)
        with synth.quiet():
            for name in names:
                item = settings.backgrounds.add()
                item.kind, item.image_path, item.name = 'IMAGE', os.path.join(folder, name), name
        settings.background_index = len(settings.backgrounds) - 1
        return {'FINISHED'}


class WFRL_OT_SynthBackgroundAddProcedural(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_background_add_procedural'
    bl_label = '添加程序地面'
    bl_description = '加入一个按纹理种子生成的地面背景'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def execute(self, context):
        settings = context.scene.wfrl_synth
        synth.ensure_backgrounds(settings)
        seeds = [item.texture_seed for item in settings.backgrounds if item.kind == 'PROCEDURAL']
        with synth.quiet():
            item = settings.backgrounds.add()
            item.kind, item.texture_seed = 'PROCEDURAL', max(seeds, default=0) + 1
            item.name = f'程序地面 {item.texture_seed}'
        settings.background_index = len(settings.backgrounds) - 1
        return {'FINISHED'}


class WFRL_OT_SynthBackgroundRemove(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_background_remove'
    bl_label = '删除背景'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        settings = context.scene.wfrl_synth
        return synth.is_synth(context.scene) and not export.busy() and len(settings.backgrounds) > 1

    def execute(self, context):
        settings = context.scene.wfrl_synth
        with synth.quiet():
            settings.backgrounds.remove(settings.background_index)
            settings.background_index = min(settings.background_index, len(settings.backgrounds) - 1)
        _background_changed(settings, context)
        return {'FINISHED'}


class WFRL_OT_SynthBackgroundMove(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_background_move'
    bl_label = '移动背景'
    bl_options = {'REGISTER', 'UNDO'}
    direction: IntProperty(default=-1)

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def execute(self, context):
        settings = context.scene.wfrl_synth
        index = settings.background_index
        target = index + self.direction
        if not 0 <= target < len(settings.backgrounds):
            return {'CANCELLED'}
        with synth.quiet():
            settings.backgrounds.move(index, target)
        settings.background_index = target
        return {'FINISHED'}


class WFRL_UL_SynthBackgrounds(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        shown = context.scene.get(synth.SHOWN_BACKGROUND_KEY) == index
        layout.prop(item, 'name', text='', emboss=False,
                    icon='IMAGE_DATA' if item.kind == 'IMAGE' else 'TEXTURE')
        if shown:
            layout.label(text='', icon='HIDE_OFF')


class WFRL_OT_SynthRandomize(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_randomize'
    bl_label = '换一组随机'
    bl_description = '更换序列种子与天气种子'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def execute(self, context):
        settings = context.scene.wfrl_synth
        settings.weather_seed += 1
        settings.seed += 1
        return {'FINISHED'}


class WFRL_OT_SynthExport(bpy.types.Operator, ExportHelper):
    bl_idname = 'wfrl.down_synth_export'
    bl_label = '导出仿真画面'
    bl_description = '用 EEVEE（GPU）同步渲染整段画面并写出 JSON 说明文件；不弹渲染窗口，导出期间界面等待渲染完成'
    bl_options = {'REGISTER'}
    filename_ext = '.mp4'
    filter_glob: StringProperty(default='*.mp4', options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def invoke(self, context, event):
        if not self.filepath:
            folder = bpy.path.abspath('//') if bpy.data.filepath else os.path.expanduser('~')
            self.filepath = os.path.join(folder, 'T1_Down_仿真画面.mp4')
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        scene = context.scene
        settings = scene.wfrl_synth
        ok, message = export.start(context, scene, self.filepath, settings.export_format, settings.export_scale)
        self.report({'INFO'} if ok else {'ERROR'}, message)
        return {'FINISHED'} if ok else {'CANCELLED'}


class WFRL_PT_DownSynth(bpy.types.Panel):
    bl_label = 'T1 Down 仿真画面'
    bl_idname = 'WFRL_PT_down_synth'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY
    bl_order = -290

    def draw(self, context):
        layout, scene = self.layout, context.scene
        layout.use_property_split = True
        layout.use_property_decorate = False
        if not synth.is_synth(scene):
            layout.label(text='合成 T1 Down 视角叶片划过画面')
            layout.operator('wfrl.down_synth_enter', icon='CAMERA_DATA')
            layout.label(text='独立场景 · 合成示意，非仿真结果', icon='INFO')
            return
        layout.operator('wfrl.down_synth_leave', icon='BACK')
        valid, reason = synth.validate(scene)
        if not valid:
            layout.label(text=reason, icon='ERROR')
            layout.operator('wfrl.down_synth_enter', text='重新创建场景', icon='FILE_REFRESH').recreate = True
            return
        error = scene.get('wfrl_down_synth_error')
        if error:
            layout.label(text=error, icon='ERROR')
        plan = synth.current_plan(scene)
        if plan:
            layout.label(text=f'{len(plan["passes"])} 次划过 · {plan["frames"]} 帧 · {plan["duration_s"]:.1f} s',
                         icon='TIME')
        layout.operator('wfrl.down_synth_randomize', icon='FILE_REFRESH')


class _Sub(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY
    bl_parent_id = 'WFRL_PT_down_synth'

    @classmethod
    def poll(cls, context):
        return synth.validate(context.scene)[0]

    def _layout(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        return layout, context.scene.wfrl_synth


class WFRL_PT_DownSynthBlade(_Sub):
    bl_label = '叶片序列'
    bl_idname = 'WFRL_PT_down_synth_blade'

    def draw(self, context):
        layout, settings = self._layout(context)
        layout.prop(settings, 'shape_mode', expand=True)
        if settings.shape_mode == 'FIXED':
            layout.prop(settings, 'level', slider=True)
        elif settings.shape_mode == 'SEQUENCE':
            layout.prop(settings, 'sequence')
            layout.label(text='例：0, 3, 2@0.4/-0.05r10')
        else:
            column = layout.column(align=True)
            column.prop(settings, 'level_min')
            column.prop(settings, 'level_max')
            layout.prop(settings, 'discrete_levels')
        layout.label(text='形态在入画前确定，画面中只有叶尖微动', icon='INFO')
        row = layout.row(align=True)
        row.prop(settings, 'tip_sway')
        row.prop(settings, 'tip_sway_hz', text='Hz')
        layout.separator()
        layout.prop(settings, 'rpm_mode', expand=True)
        if settings.rpm_mode == 'FIXED':
            layout.prop(settings, 'rpm')
        else:
            column = layout.column(align=True)
            column.prop(settings, 'rpm_min')
            column.prop(settings, 'rpm_max')
        layout.prop(settings, 'span_deg')
        layout.separator()
        layout.prop(settings, 'track_mode', expand=True)
        if settings.track_mode == 'FIXED':
            layout.prop(settings, 'track_y', slider=True)
            layout.prop(settings, 'track_slope')
        else:
            column = layout.column(align=True)
            column.prop(settings, 'track_y_min', slider=True)
            column.prop(settings, 'track_y_max', slider=True)
            layout.prop(settings, 'slope_max')
        layout.label(text='轨迹限制在塔筒底部以下', icon='INFO')
        layout.separator()
        layout.prop(settings, 'climb')
        column = layout.column()
        column.enabled = settings.climb
        column.prop(settings, 'climb_shape', expand=True)
        column.prop(settings, 'climb_direction', expand=True)
        sub = column.column(align=True)
        sub.prop(settings, 'climb_px_min')
        sub.prop(settings, 'climb_px_max')
        column.prop(settings, 'climb_count')
        column.prop(settings, 'climb_width', slider=True)
        column.prop(settings, 'climb_probability', slider=True)
        layout.separator()
        layout.prop(settings, 'length_mode', expand=True)
        layout.prop(settings, 'passes' if settings.length_mode == 'PASSES' else 'duration_s')
        layout.prop(settings, 'fps')
        layout.prop(settings, 'seed')
        plan = synth.current_plan(context.scene)
        if plan:
            box = layout.box()
            for entry in plan['passes'][:8]:
                box.label(text=f'#{entry["index"] + 1}  形态 {entry["level"]:g}  {entry["rpm"]:g} rpm  '
                               f'高度 {entry["track_y"]:.2f}  斜率 {entry["slope"]:+.3f}'
                               + (f'  爬升 {-entry["climb"] * planning.CLIMB_REFERENCE_PX:+.0f}px'
                                  if entry.get('climb') else ''))
            if len(plan['passes']) > 8:
                box.label(text=f'… 共 {len(plan["passes"])} 次')


class WFRL_PT_DownSynthScene(_Sub):
    bl_label = '背景'
    bl_idname = 'WFRL_PT_down_synth_scene'

    def draw(self, context):
        layout, settings = self._layout(context)
        row = layout.row()
        row.template_list('WFRL_UL_SynthBackgrounds', '', settings, 'backgrounds', settings, 'background_index',
                          rows=3)
        buttons = row.column(align=True)
        buttons.operator('wfrl.down_synth_background_add', text='', icon='FILE_IMAGE')
        buttons.operator('wfrl.down_synth_background_add_procedural', text='', icon='TEXTURE')
        buttons.operator('wfrl.down_synth_background_remove', text='', icon='REMOVE')
        buttons.separator()
        buttons.operator('wfrl.down_synth_background_move', text='', icon='TRIA_UP').direction = -1
        buttons.operator('wfrl.down_synth_background_move', text='', icon='TRIA_DOWN').direction = 1
        if 0 <= settings.background_index < len(settings.backgrounds):
            item = settings.backgrounds[settings.background_index]
            box = layout.box()
            box.prop(item, 'kind')
            box.prop(item, 'image_path' if item.kind == 'IMAGE' else 'texture_seed')
            if item.kind == 'IMAGE':
                box.prop(item, 'fit')
            box.prop(item, 'show_tower')
            box.operator('wfrl.down_synth_background', icon='FILE_REFRESH')
        layout.separator()
        layout.prop(settings, 'background_mode', expand=True)
        if settings.background_mode != 'FIXED':
            layout.prop(settings, 'background_passes')
            if settings.background_mode == 'RANDOM':
                layout.prop(settings, 'background_seed')
            layout.label(text='背景在两次划过之间切换', icon='INFO')


class WFRL_PT_DownSynthLook(_Sub):
    bl_label = '成像条件'
    bl_idname = 'WFRL_PT_down_synth_look'

    def draw(self, context):
        layout, settings = self._layout(context)
        layout.prop(settings, 'preset')
        column = layout.column(align=True)
        for name in ('gain', 'contrast', 'saturation'):
            column.prop(settings, name, slider=True)
        layout.prop(settings, 'tint')
        layout.prop(settings, 'ir_mode')
        if settings.ir_mode:
            layout.prop(settings, 'ir_red_level', slider=True)
        column = layout.column(align=True)
        column.prop(settings, 'fog', slider=True)
        column.prop(settings, 'fog_near', slider=True)
        column.prop(settings, 'fog_light', slider=True)
        layout.prop(settings, 'fog_color')
        column = layout.column(align=True)
        for name in ('rain', 'snow', 'lens_drops', 'vignette', 'noise', 'read_noise'):
            column.prop(settings, name, slider=True)
        layout.prop(settings, 'precip_mode')
        if settings.precip_mode == 'SCREEN':
            layout.prop(settings, 'rain_angle_deg')
        else:
            row = layout.row(align=True)
            row.prop(settings, 'nadir_u')
            row.prop(settings, 'nadir_v')
            layout.label(text='消失点待现场雨天画面确认', icon='INFO')
        layout.prop(settings, 'blur_px')
        row = layout.row()
        row.prop(settings, 'motion_blur')
        row.prop(settings, 'shutter', text='快门')
        layout.prop(settings, 'rolling_shutter_ms')
        layout.prop(settings, 'weather_seed')


class WFRL_PT_DownSynthBladeLook(_Sub):
    bl_label = '叶片亮度'
    bl_idname = 'WFRL_PT_down_synth_blade_look'

    def draw(self, context):
        layout, settings = self._layout(context)
        layout.prop(settings, 'blade_gain', slider=True)
        layout.label(text='不随画面亮度变化；补光与强光仍照亮叶片', icon='INFO')


class WFRL_UL_SynthSpots(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, 'enabled', text='')
        row.label(text=f'强光 {index + 1}', icon='LIGHT_SUN')
        row.prop(item, 'intensity', text='', emboss=False)


class WFRL_OT_SynthSpotAdd(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_spot_add'
    bl_label = '添加强光'
    bl_description = f'添加一处局部强光（最多 {synth.SPOT_SLOTS} 处）'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and len(context.scene.wfrl_synth.spots) < synth.SPOT_SLOTS

    def execute(self, context):
        settings = context.scene.wfrl_synth
        settings.spots.add()
        settings.spot_index = len(settings.spots) - 1
        synth.apply_look(context.scene)
        return {'FINISHED'}


class WFRL_OT_SynthSpotRemove(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_spot_remove'
    bl_label = '删除强光'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        settings = context.scene.wfrl_synth
        return synth.is_synth(context.scene) and 0 <= settings.spot_index < len(settings.spots)

    def execute(self, context):
        settings = context.scene.wfrl_synth
        settings.spots.remove(settings.spot_index)
        settings.spot_index = max(0, min(settings.spot_index, len(settings.spots) - 1))
        synth.apply_look(context.scene)
        return {'FINISHED'}


class WFRL_PT_DownSynthLights(_Sub):
    bl_label = '补光与强光'
    bl_idname = 'WFRL_PT_down_synth_lights'

    def draw(self, context):
        layout, settings = self._layout(context)
        layout.prop(settings, 'fill_light')
        column = layout.column()
        column.enabled = settings.fill_light
        sub = column.column(align=True)
        sub.prop(settings, 'fill_x', slider=True)
        sub.prop(settings, 'fill_y', slider=True)
        sub = column.column(align=True)
        sub.prop(settings, 'fill_width')
        sub.prop(settings, 'fill_height')
        column.prop(settings, 'fill_angle_deg')
        column.prop(settings, 'fill_softness')
        column.prop(settings, 'fill_falloff', slider=True)
        sub = column.column(align=True)
        sub.prop(settings, 'fill_intensity')
        sub.prop(settings, 'blade_light')
        sub.prop(settings, 'tower_light')
        column.prop(settings, 'shadow_strength', slider=True)
        column.prop(settings, 'shadow_offset')
        layout.prop(settings, 'weather_light', slider=True)
        layout.separator()
        layout.label(text='局部强光', icon='LIGHT_SUN')
        row = layout.row()
        row.template_list('WFRL_UL_SynthSpots', '', settings, 'spots', settings, 'spot_index', rows=2,
                          maxrows=synth.SPOT_SLOTS)
        buttons = row.column(align=True)
        buttons.operator('wfrl.down_synth_spot_add', text='', icon='ADD')
        buttons.operator('wfrl.down_synth_spot_remove', text='', icon='REMOVE')
        if 0 <= settings.spot_index < len(settings.spots):
            spot = settings.spots[settings.spot_index]
            column = layout.column()
            column.enabled = spot.enabled
            sub = column.column(align=True)
            sub.prop(spot, 'x', slider=True)
            sub.prop(spot, 'y', slider=True)
            column.prop(spot, 'size')
            column.prop(spot, 'angle_deg')
            column.prop(spot, 'intensity')
            column.prop(spot, 'core', slider=True)
            column.prop(spot, 'halo', slider=True)


class WFRL_PT_DownSynthText(_Sub):
    bl_label = '叠加文字'
    bl_idname = 'WFRL_PT_down_synth_text'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout, settings = self._layout(context)
        layout.prop(settings, 'stamp')
        column = layout.column()
        column.enabled = settings.stamp
        column.prop(settings, 'stamp_start')
        column.prop(settings, 'camera_label')


class WFRL_PT_DownSynthRecord(_Sub):
    bl_label = '录制多段设置'
    bl_idname = 'WFRL_PT_down_synth_record'

    def draw(self, context):
        layout, scene = self.layout, context.scene
        layout.use_property_split = True
        layout.use_property_decorate = False
        recording = recorder.is_recording(scene)
        n = recorder.snapshot_count(scene)
        settings = scene.wfrl_synth
        layout.prop(settings, 'record_passes')
        if hasattr(recorder, 'render_level_differences'):
            differences = recorder.render_level_differences(scene)
            if differences:
                alert = layout.row()
                alert.alert = True
                alert.label(text='、'.join(differences) + '整段沿用第一条记录', icon='ERROR')
        if recording:
            row = layout.row()
            row.alert = True
            row.label(text=f'记录中：已记录 {n} 条设置', icon='REC')
            layout.operator('wfrl.down_synth_record_stop', icon='SNAP_FACE')
        else:
            layout.operator('wfrl.down_synth_record_start', icon='REC')
            if n:
                layout.label(text=f'已记录 {n} 条设置，导出共 {n * settings.record_passes} 次划过')
                layout.operator('wfrl.down_synth_record_export', icon='RENDER_ANIMATION')
                layout.operator('wfrl.down_synth_record_clear', icon='TRASH')
            else:
                layout.label(text=f'设置保持 2 秒后记一条，每条 {settings.record_passes} 次划过', icon='INFO')


class WFRL_PT_DownSynthExport(_Sub):
    bl_label = '导出'
    bl_idname = 'WFRL_PT_down_synth_export'

    def draw(self, context):
        layout, settings = self._layout(context)
        scene = context.scene
        layout.prop(settings, 'export_format')
        layout.prop(settings, 'export_scale')
        try:
            import gpu
            renderer = gpu.platform.renderer_get()
        except Exception:
            renderer = '未知'
        layout.label(text=f'EEVEE · GPU：{renderer}', icon='SHADING_RENDERED')
        if export.busy():
            layout.label(text=scene.get('wfrl_down_synth_export', '正在导出…'), icon='RENDER_ANIMATION')
        else:
            layout.operator('wfrl.down_synth_export', icon='RENDER_ANIMATION')
            message = scene.get('wfrl_down_synth_export')
            if message:
                layout.label(text=message, icon='CHECKMARK' if scene.get('wfrl_down_synth_export_ok') else 'ERROR')


CLASSES = (WFRL_SynthBackground, WFRL_SynthSpot, WFRL_SynthSettings, *recorder.CLASSES, WFRL_OT_SynthEnter,
           WFRL_OT_SynthLeave, WFRL_OT_SynthBackground, WFRL_OT_SynthBackgroundAdd,
           WFRL_OT_SynthBackgroundAddProcedural, WFRL_OT_SynthBackgroundRemove, WFRL_OT_SynthBackgroundMove,
           WFRL_OT_SynthRandomize, WFRL_OT_SynthExport, WFRL_OT_SynthSpotAdd, WFRL_OT_SynthSpotRemove,
           WFRL_UL_SynthBackgrounds, WFRL_UL_SynthSpots, WFRL_PT_DownSynth, WFRL_PT_DownSynthBlade,
           WFRL_PT_DownSynthScene, WFRL_PT_DownSynthLook, WFRL_PT_DownSynthBladeLook, WFRL_PT_DownSynthLights,
           WFRL_PT_DownSynthText, WFRL_PT_DownSynthRecord, WFRL_PT_DownSynthExport)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.wfrl_synth = PointerProperty(type=WFRL_SynthSettings)
    synth.register_handlers()
    if hasattr(recorder, 'register'):
        recorder.register()


def unregister():
    _PREVIOUS_SCENE.clear()
    recorder.stop_all()
    if hasattr(recorder, 'unregister'):
        recorder.unregister()
    export.unregister()
    synth.unregister_handlers()
    if hasattr(bpy.types.Scene, 'wfrl_synth'):
        del bpy.types.Scene.wfrl_synth
    for cls in reversed(CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
