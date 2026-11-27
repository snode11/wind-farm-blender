"""Sidebar, settings and operators of the T1 Down synthetic view."""
import os

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy_extras.io_utils import ExportHelper

from . import export
from . import plan as planning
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
    ('CUSTOM', '自定义', '手动调整的成像参数'),
)
_PREVIOUS_SCENE = {}


def _scene_of(settings):
    return settings.id_data


def _plan_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_synth(scene) and not export.busy():
        synth.rebuild_plan(scene)


def _look_changed(settings, context):
    scene = _scene_of(settings)
    if not settings.get('_applying_preset') and settings.preset != 'CUSTOM':
        settings['_applying_preset'] = True
        settings.preset = 'CUSTOM'
        settings['_applying_preset'] = False
    if synth.is_synth(scene):
        synth.apply_look(scene)


def _preset_changed(settings, context):
    if settings.get('_applying_preset'):
        return
    synth.apply_preset(settings, settings.preset)
    scene = _scene_of(settings)
    if synth.is_synth(scene):
        synth.apply_look(scene)


def _frame_changed(settings, context):
    scene = _scene_of(settings)
    if synth.is_synth(scene):
        synth.apply_frame(scene, scene.frame_current)


def _plan(**kwargs):
    kwargs.setdefault('update', _plan_changed)
    return kwargs


def _look(**kwargs):
    kwargs.setdefault('update', _look_changed)
    return kwargs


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
        ('SEQUENCE', '序列', '按序列逐次指定，可在划过途中切换'),
        ('RANDOM', '随机', '每次随机挠度等级，可随机途中切换')), default='SEQUENCE'))
    level: FloatProperty(**_plan(name='挠度等级', description='0～4，小数为两档参考形态之间的过渡',
                                 default=0.0, min=0.0, max=4.0, step=10))
    sequence: StringProperty(**_plan(
        name='形态序列', default='0, 0>3, 2',
        description='逐次划过的挠度等级，逗号分隔并循环使用；a>b 表示划过途中由 a 过渡到 b；'
                    '可附加 @轨迹高度、/斜率、r转速，如 2@0.5/-0.05r10'))
    level_min: FloatProperty(**_plan(name='最小等级', default=0.0, min=0.0, max=4.0, step=10))
    level_max: FloatProperty(**_plan(name='最大等级', default=4.0, min=0.0, max=4.0, step=10))
    discrete_levels: BoolProperty(**_plan(name='仅用参考等级', description='只取 0、0.5、1、2、3、4',
                                          default=False))
    transition_probability: FloatProperty(**_plan(name='途中切换概率', default=.3, min=0.0, max=1.0,
                                                  subtype='FACTOR'))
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
    seed: IntProperty(**_plan(name='序列种子', default=1, min=0))

    # Background.
    background_image: StringProperty(name='背景图片', subtype='FILE_PATH', default='',
                                     description='留空时使用程序生成的地面纹理；图片拉伸铺满画面')
    texture_seed: IntProperty(name='纹理种子', default=1, min=0)
    show_tower: BoolProperty(**_look(name='显示塔筒', default=True))

    # Imaging conditions.
    preset: EnumProperty(name='成像条件', items=PRESET_ITEMS, default='CLEAR', update=_preset_changed)
    gain: FloatProperty(**_look(name='亮度', default=1.0, min=0.0, max=2.0))
    contrast: FloatProperty(**_look(name='对比度', default=0.0, min=-.8, max=.8))
    saturation: FloatProperty(**_look(name='饱和度', default=1.0, min=0.0, max=2.0))
    tint: FloatVectorProperty(**_look(name='色调', subtype='COLOR', size=3, default=(1.0, 1.0, 1.0), min=0.0,
                                      max=2.0, soft_max=1.5))
    fog: FloatProperty(**_look(name='雾', default=0.0, min=0.0, max=1.0, subtype='FACTOR'))
    fog_color: FloatVectorProperty(**_look(name='雾颜色', subtype='COLOR', size=3, default=(.52, .53, .52),
                                           min=0.0, max=1.0))
    rain: FloatProperty(**_look(name='雨', default=0.0, min=0.0, max=1.0, subtype='FACTOR'))
    rain_angle_deg: FloatProperty(**_look(name='雨丝倾角', default=12.0, min=-45.0, max=45.0))
    snow: FloatProperty(**_look(name='雪', default=0.0, min=0.0, max=1.0, subtype='FACTOR'))
    lens_drops: FloatProperty(**_look(name='镜头水滴', default=0.0, min=0.0, max=1.0, subtype='FACTOR'))
    noise: FloatProperty(**_look(name='噪声', default=.02, min=0.0, max=.6, subtype='FACTOR'))
    blur_px: FloatProperty(**_look(name='模糊', description='像素滤波宽度，模拟失焦与水汽', default=1.5,
                                   min=.5, max=12.0))
    vignette: FloatProperty(**_look(name='暗角', default=.1, min=0.0, max=1.0, subtype='FACTOR'))
    motion_blur: BoolProperty(**_look(name='运动模糊', default=False))
    shutter: FloatProperty(**_look(name='快门', description='运动模糊快门（帧）', default=.5, min=.05, max=2.0))
    weather_seed: IntProperty(**_look(name='天气种子', default=1, min=0))

    # On-screen text.
    stamp: BoolProperty(name='显示叠加文字', default=True, update=_frame_changed)
    stamp_start: StringProperty(name='起始时间', default='2026-09-17 17:41:51', update=_frame_changed,
                                description='格式 YYYY-MM-DD HH:MM:SS，随画面时间递增')
    camera_label: StringProperty(name='相机标签', default='ZC-14', update=_frame_changed)

    # Export.
    export_format: EnumProperty(name='格式', items=(('MP4', 'MP4 (H.264)', ''), ('PNG', 'PNG 序列', '')),
                                default='MP4')
    export_scale: EnumProperty(name='分辨率', items=(('100', '2688 × 1520', '正式分辨率'),
                                                    ('50', '1344 × 760', '快速预览')), default='100')


def _view_camera(context):
    screen = context.window.screen if context.window else None
    for area in screen.areas if screen else ():
        if area.type != 'VIEW_3D':
            continue
        space = area.spaces.active
        space.shading.type = 'MATERIAL'
        space.overlay.show_overlays = False
        space.region_3d.view_perspective = 'CAMERA'
        space.lock_camera = False


class WFRL_OT_SynthEnter(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_enter'
    bl_label = '创建 / 进入 Down 仿真场景'
    bl_description = '在独立场景中生成 T1 Down 视角的合成叶片画面'
    bl_options = {'REGISTER'}

    def execute(self, context):
        current = context.window.scene
        scene = next((item for item in bpy.data.scenes if synth.is_synth(item)), None)
        if scene is not None and not synth.validate(scene)[0]:
            bpy.data.scenes.remove(scene)
            scene = None
        created = scene is None
        if created:
            scene = synth.build_scene()
        if not synth.is_synth(current):
            _PREVIOUS_SCENE['name'] = current.name
        context.window.scene = scene
        if created:
            synth.apply_preset(scene.wfrl_synth, scene.wfrl_synth.preset)
            try:
                synth.generate_ground(scene)
            except ValueError as exc:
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
        target = bpy.data.scenes.get(_PREVIOUS_SCENE.get('name', ''))
        if target is None:
            target = next((item for item in bpy.data.scenes if not synth.is_synth(item)), None)
        if target is None:
            self.report({'WARNING'}, '没有可返回的场景')
            return {'CANCELLED'}
        context.window.scene = target
        return {'FINISHED'}


class WFRL_OT_SynthBackground(bpy.types.Operator):
    bl_idname = 'wfrl.down_synth_background'
    bl_label = '更新背景'
    bl_description = '按背景图片或纹理种子重新生成地面与塔筒纹理'
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return synth.is_synth(context.scene) and not export.busy()

    def execute(self, context):
        try:
            synth.generate_ground(context.scene)
        except (ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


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
    bl_description = '用 EEVEE（GPU）渲染整段画面并写出 JSON 说明文件'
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
        ok, message = export.start(context, scene, self.filepath, settings.export_format,
                                   int(settings.export_scale))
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
            layout.operator('wfrl.down_synth_enter', text='重新创建场景', icon='FILE_REFRESH')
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
            layout.label(text='例：0, 0>3, 2@0.4/-0.05r10')
        else:
            column = layout.column(align=True)
            column.prop(settings, 'level_min')
            column.prop(settings, 'level_max')
            layout.prop(settings, 'discrete_levels')
            layout.prop(settings, 'transition_probability', slider=True)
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
        layout.prop(settings, 'length_mode', expand=True)
        layout.prop(settings, 'passes' if settings.length_mode == 'PASSES' else 'duration_s')
        layout.prop(settings, 'fps')
        layout.prop(settings, 'seed')
        plan = synth.current_plan(context.scene)
        if plan:
            box = layout.box()
            for entry in plan['passes'][:8]:
                shape = (f'{entry["level_start"]:g}' if entry['level_start'] == entry['level_end']
                         else f'{entry["level_start"]:g}→{entry["level_end"]:g}')
                box.label(text=f'#{entry["index"] + 1}  形态 {shape}  {entry["rpm"]:g} rpm  '
                               f'高度 {entry["track_y"]:.2f}  斜率 {entry["slope"]:+.3f}')
            if len(plan['passes']) > 8:
                box.label(text=f'… 共 {len(plan["passes"])} 次')


class WFRL_PT_DownSynthScene(_Sub):
    bl_label = '背景'
    bl_idname = 'WFRL_PT_down_synth_scene'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout, settings = self._layout(context)
        layout.prop(settings, 'background_image')
        layout.prop(settings, 'texture_seed')
        layout.operator('wfrl.down_synth_background', icon='IMAGE_DATA')
        layout.prop(settings, 'show_tower')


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
        column = layout.column(align=True)
        column.prop(settings, 'fog', slider=True)
        layout.prop(settings, 'fog_color')
        column = layout.column(align=True)
        for name in ('rain', 'snow', 'lens_drops', 'noise', 'vignette'):
            column.prop(settings, name, slider=True)
        layout.prop(settings, 'rain_angle_deg')
        layout.prop(settings, 'blur_px')
        row = layout.row()
        row.prop(settings, 'motion_blur')
        sub = row.row()
        sub.enabled = settings.motion_blur
        sub.prop(settings, 'shutter', text='快门')
        layout.prop(settings, 'weather_seed')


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


CLASSES = (WFRL_SynthSettings, WFRL_OT_SynthEnter, WFRL_OT_SynthLeave, WFRL_OT_SynthBackground,
           WFRL_OT_SynthRandomize, WFRL_OT_SynthExport, WFRL_PT_DownSynth, WFRL_PT_DownSynthBlade,
           WFRL_PT_DownSynthScene, WFRL_PT_DownSynthLook, WFRL_PT_DownSynthText, WFRL_PT_DownSynthExport)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.wfrl_synth = PointerProperty(type=WFRL_SynthSettings)
    if synth.on_frame_change not in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.append(synth.on_frame_change)


def unregister():
    export.unregister()
    if synth.on_frame_change in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.remove(synth.on_frame_change)
    if hasattr(bpy.types.Scene, 'wfrl_synth'):
        del bpy.types.Scene.wfrl_synth
    for cls in reversed(CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
