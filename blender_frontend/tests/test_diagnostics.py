from wfrl_blender.diagnostics import report, recovery_hint
from wfrl_blender.health import HealthChecker


def test_full_report_preserves_tail_unicode_and_source():
    detail = '错误路径\n' + 'x' * 5000 + '\nROOT CAUSE'
    result = report('Connection', detail, provenance={'file': '/路径/日志'})
    assert detail in result
    assert '/路径/日志' in result
    assert 'Suggested action' in result


def test_recovery_hints():
    assert '3.11+' in recovery_hint('python', 'UNSUPPORTED')
    assert 'port' in recovery_hint(detail='Connection refused')
    assert 'permissions' in recovery_hint(detail='Permission denied')
    assert recovery_hint('python', 'READY') == ''


def test_probe_preserves_error_after_old_limit(tmp_path, python_tool):
    tool = python_tool(tmp_path / 'probe tool', "import sys\nprint('x' * 4000 + 'ROOT CAUSE')\nsys.exit(1)\n")
    result = HealthChecker()._probe('mpi', str(tool))
    assert result.status == 'ERROR'
    assert result.detail.endswith('ROOT CAUSE')


def test_probe_marks_output_limit(tmp_path, python_tool):
    tool = python_tool(tmp_path / 'probe tool', "print('x' * 70000)\n")
    result = HealthChecker()._probe('mpi', str(tool))
    assert 'remaining output omitted' in result.detail


def test_full_details_preserves_user_text_and_reuses_owned_report(frontend_module, monkeypatch):
    from types import SimpleNamespace as NS
    from test_cs_resource_ownership import Block, Pool

    class Text(Block):
        body = ''

        def clear(self):
            self.body = ''

        def write(self, text):
            self.body += text

    panel = frontend_module('wfrl_blender.panels.diagnostics')
    texts = Pool(Text)
    notes = texts.new('WFRL Diagnostic Details')
    notes.write('my independent notes')
    monkeypatch.setattr(panel.bpy.data, 'texts', texts)
    area = NS(type='VIEW_3D', spaces=NS(active=NS()))
    operator = panel.WFRL_OT_DiagnosticDetails()
    operator.report_text = 'first instrument report'
    assert operator.execute(NS(area=area)) == {'FINISHED'}
    assert notes.body == 'my independent notes'
    document = area.spaces.active.text
    assert document is not notes and document.body.endswith(operator.report_text)
    assert area.type == 'TEXT_EDITOR' and area.spaces.active.show_word_wrap

    document.name = 'Renamed report'
    operator.report_text = 'second instrument report'
    assert operator.execute(NS(area=area)) == {'FINISHED'}
    assert area.spaces.active.text is document and len(texts) == 2
    assert document.body.endswith(operator.report_text) and 'first instrument report' not in document.body
    assert notes.body == 'my independent notes'
