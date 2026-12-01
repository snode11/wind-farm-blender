"""Safety rule counts and requested/applied command details from backend events."""
from collections import Counter
import bpy
from .. import runtime
from .ui_helpers import owns_backend_scene


def _event_details(event):
    value = event.get('data', {}).get('value')
    return value if isinstance(value, dict) else {}


class WFRL_PT_WorkflowSafety(bpy.types.Panel):
    bl_label = 'WFRL / SAFETY HISTORY'
    bl_idname = 'WFRL_PT_workflow_safety'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Item'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        events = ([item.get('payload', item) for item in runtime.safety_events]
                  if owns_backend_scene(context.scene) else [])
        if not events:
            layout.label(text='No backend safety events for this scene')
            return
        counts = Counter()
        for event in events:
            rule = _event_details(event).get('rule')
            counts[rule if isinstance(rule, str) and rule.strip() else 'unknown'] += 1
        layout.label(text=f'Retained events: {len(events)} / 256')
        for rule, count in sorted(counts.items()): layout.label(text=f'{rule}: {count}')
        for event in events[-5:]:
            raw = _event_details(event)
            box = layout.box()
            box.label(text=f"Step {event.get('step')} / {event.get('turbine_id') or 'farm'} / {event.get('severity')}")
            box.label(text=event.get('message', ''))
            if any(key in raw for key in ('control', 'requested', 'applied')):
                box.label(text=f"{raw.get('control', 'Control')}: requested {raw.get('requested', 'unavailable')} / applied {raw.get('applied', 'unavailable')}")
            box.label(text=event.get('data', {}).get('fidelity', 'UNKNOWN'))


CLASSES = (WFRL_PT_WorkflowSafety,)
