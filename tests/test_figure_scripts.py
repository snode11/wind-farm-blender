"""Figure scripts read their declared inputs and label only data they actually loaded."""
import json

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pytest

from wfrl import paths
from wfrl.viz.fonts import CJK_SANS_SERIF, use_cjk_font
from scripts.figures import make_control_figures as control
from scripts.figures import make_slide_figures as slides


def test_cjk_font_list_covers_each_platform_and_keeps_latin_fallback():
    rc = use_cjk_font({})
    assert rc['font.family'] == 'sans-serif' and rc['axes.unicode_minus'] is False
    assert {'Microsoft YaHei', 'PingFang SC', 'Noto Sans CJK SC'} <= set(rc['font.sans-serif'])
    assert rc['font.sans-serif'][-1] == 'DejaVu Sans' == CJK_SANS_SERIF[-1]


def _annotations(figure):
    return [child for ax in figure.axes for child in ax.get_children()
            if isinstance(child, matplotlib.text.Annotation)]


@pytest.fixture
def captured(monkeypatch, tmp_path):
    figures = []
    monkeypatch.setattr(slides, 'FIGS', str(tmp_path / 'figs'))
    monkeypatch.setattr(control, 'FIGS', str(tmp_path / 'figs'))
    (tmp_path / 'figs').mkdir()
    original = plt.Figure.savefig
    monkeypatch.setattr(plt.Figure, 'savefig',
                        lambda self, *a, **k: (figures.append(self), original(self, *a, **k))[1])
    return figures


def test_training_curves_read_results_runs_and_mark_the_loaded_gap(monkeypatch, tmp_path, captured):
    assert slides.RUNS == paths.RUNS
    runs = tmp_path / 'runs'
    runs.mkdir()
    for name, level in (('fastfarm_Dec_Turb3_Row1_Floris_mappo_hist.json', 4.0),
                        ('fastfarm_Dec_Turb3_Row1_Fastfarm_mappo_hist.json', 2.0)):
        hist = dict(reward=[0.] * 6, explained_var=[0.] * 6, power_mw=[level] * 6)
        (runs / name).write_text(json.dumps(dict(hist=hist)), encoding='utf-8')
    monkeypatch.setattr(slides, 'RUNS', str(runs))
    slides.fig_training()
    arrow = next(a for a in _annotations(captured[-1]) if a.arrow_patch and not a.get_text())
    assert arrow.xy == (6, 4.0) and arrow.xyann == (6, 2.0)


def test_training_curves_without_histories_draw_no_gap_marker(monkeypatch, tmp_path, captured):
    monkeypatch.setattr(slides, 'RUNS', str(tmp_path / 'absent'))
    slides.fig_training()
    assert not [a for a in _annotations(captured[-1]) if a.arrow_patch]


def test_backend_ratio_pairs_rows_by_pinned_wind_speed(monkeypatch, tmp_path, captured):
    rows = [dict(backend='floris', u_inf=u, power_total_MW=p, P_over_u3=1.)
            for u, p in ((6., 6.), (7., 7.), (8., 8.))]
    rows += [dict(backend='fastfarm', u_inf=u, power_total_MW=p, P_over_u3=1.)
             for u, p in ((6., 3.), (8., 2.))]
    (tmp_path / 'matched_inflow.json').write_text(json.dumps(dict(rows=rows)), encoding='utf-8')
    monkeypatch.setattr(paths, 'RUNS', str(tmp_path))
    control.fig_matched()
    labels = sorted(a.get_text() for a in _annotations(captured[-1]) if a.get_text().endswith('×'))
    assert labels == ['2.00×', '4.00×']
