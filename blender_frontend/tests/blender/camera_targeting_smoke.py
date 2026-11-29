"""Background check: native camera targeting and capture RNA registration."""
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wfrl_blender.cameras import aim_gimbal, select_camera
from wfrl_blender.panels import presentation

for cls in presentation.CLASSES:
    bpy.utils.register_class(cls)
presentation.register_properties()
try:
    root = bpy.data.objects.new('WFRL.Turbine.custom.YawRoot', None)
    bpy.context.scene.collection.objects.link(root)
    root.location = (100, 50, 90)
    camera = bpy.data.objects.new('WFRL.Camera.Test', bpy.data.cameras.new('WFRL.Test.Data'))
    bpy.context.scene.collection.objects.link(camera)
    camera.location = root.location + Vector((0, -100 * math.sqrt(3), 100))
    bpy.context.view_layer.update()
    aim_gimbal(camera, 90, -30, 75)
    select_camera(bpy.context.scene, camera.name, focus='custom')
    assert bpy.context.scene.camera == camera
    assert abs(math.degrees(camera.data.angle) - 75) < .001
    direction = camera.rotation_euler.to_quaternion() @ Vector((0, 0, -1))
    target = (root.matrix_world.translation - camera.location).normalized()
    assert direction.dot(target) > .99999
    assert not presentation.WFRL_OT_CaptureRecording.poll(bpy.context)
    print('CAMERA_TARGETING_SMOKE=PASS')
finally:
    presentation.unregister_properties()
    for cls in reversed(presentation.CLASSES):
        bpy.utils.unregister_class(cls)
