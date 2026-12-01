"""Enqueue controls; the backend alone confirms lifecycle transitions."""
import bpy
from .. import runtime
from ..home_state import can_start


class WFRL_OT_BackendRun(bpy.types.Operator):
    bl_idname = 'wfrl.backend_run'
    bl_label = 'Backend Control'
    action: bpy.props.StringProperty(default='start')

    def execute(self, context):
        arguments = {}
        try:
            if self.action == 'start':
                allowed, reason = can_start('replace_scene', context.scene)
                if not allowed:
                    raise ValueError(reason)
                from .workflow import launch_options
                arguments = {'mode': runtime.desired_mode(),
                             'options': launch_options(context, runtime.desired_mode())}
            runtime.send_command(self.action, arguments)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


CLASSES = (WFRL_OT_BackendRun,)
