"""Comparison selects independent completed runs with matching experiment inputs."""
import copy
import json
from pathlib import Path
import shutil
import sys

import pytest
import torch

from scripts.analysis import compare_stage3 as comparison
from scripts.train import train_fastfarm as trainer
from test_fastfarm_training_integrity import fake_training
from wfrl.training_integrity import experiment_identity, file_digest


def run_fixture(tmp_path, name, policy, source='source-a', power=100., **changes):
    config = trainer.experiment_config('fixture', 2 if policy == 'zero' else 3, 4, policy=policy)
    config.update(changes)
    checkpoint = tmp_path / (name + '.pt')
    run = dict(schema=1, run_id=name, source_identity=source, status='completed',
               experiment_id=experiment_identity(config, source), recovery_mode='fresh',
               parent_run_id=None,
               control_steps=config['iters'] * config['n_steps'] * config.get('n_envs', 1),
               checkpoint=str(checkpoint))
    hist = dict(cfg=config, run=run, power_norm=[power] * config['iters'])
    torch.save(dict(cfg=config, run=run, history=hist, iteration=config['iters']), checkpoint)
    data = dict(tag='fixture', hist=hist, checkpoint_sha256=file_digest(checkpoint))
    path = tmp_path / (name + '_hist.json')
    path.write_text(json.dumps(data), encoding='utf-8')
    return dict(path=str(path), tag=data['tag'], hist=data['hist'], cfg=config,
                checkpoint_sha256=data['checkpoint_sha256'])


def test_zero_gain_sources_cannot_be_combined_into_a_positive_gain(tmp_path, monkeypatch, capsys):
    run_fixture(tmp_path, 'z_zero', 'zero')
    run_fixture(tmp_path, 'a_learn', 'learn')
    run_fixture(tmp_path, 'a_zero', 'zero', source='source-b', power=200.)
    run_fixture(tmp_path, 'z_learn', 'learn', source='source-b', power=200.)
    monkeypatch.setattr(comparison.paths, 'RUNS', str(tmp_path))
    monkeypatch.setattr(sys, 'argv', ['compare_stage3', '--tag', 'fixture', '--last', '1'])
    assert comparison.main() == 0
    output = capsys.readouterr().out
    assert '+100.00%' not in output
    assert output.count('→  +0.00%') == 2


@pytest.mark.parametrize('explicit', [False, True], ids=['automatic', 'explicit'])
def test_comparison_refuses_modified_power_history(tmp_path, monkeypatch, capsys, explicit):
    fake_training(monkeypatch, tmp_path)
    args = dict(env_id='fake', iters=1, n_steps=4, n_epochs=1, tag_extra='fixture')
    zero = trainer.train(**args, policy='zero')
    learn = trainer.train(**args, policy='learn')
    runs = tmp_path / 'runs'
    copied = shutil.copytree(runs, tmp_path / 'copied')
    argv = ['compare_stage3', '--tag', 'fixture']
    if explicit:
        argv += ['--pair', f"{zero['run']['run_id']}:{learn['run']['run_id']}"]
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(comparison.paths, 'RUNS', str(runs))
    assert comparison.main() == 0
    assert '→  +0.00%' in capsys.readouterr().out
    assert (runs / 'stage3_fixture_curves.png').is_file()

    path = next(copied.glob(f"*{learn['run']['run_id']}_hist.json"))
    record = json.loads(path.read_text(encoding='utf-8'))
    record['hist']['power_norm'][0] *= 2
    path.write_text(json.dumps(record), encoding='utf-8')
    assert file_digest(learn['run']['checkpoint']) == record['checkpoint_sha256']
    monkeypatch.setattr(comparison.paths, 'RUNS', str(copied))
    assert comparison.main() == 1
    error = capsys.readouterr().err
    assert str(path) in error and 'checkpoint history' in error
    assert not (copied / 'stage3_fixture_curves.png').exists()


@pytest.mark.parametrize('field,value,message', [
    ('cfg', {}, 'checkpoint configuration'),
    ('run', {}, 'checkpoint run'),
    ('iteration', 1, 'checkpoint iteration'),
])
def test_pair_rejects_checkpoint_metadata_mismatch(tmp_path, field, value, message):
    zero = run_fixture(tmp_path, 'zero', 'zero')
    learn = run_fixture(tmp_path, 'learn', 'learn')
    path = Path(learn['hist']['run']['checkpoint'])
    checkpoint = torch.load(path, map_location='cpu', weights_only=True)
    checkpoint[field] = value
    torch.save(checkpoint, path)
    learn['checkpoint_sha256'] = file_digest(path)
    with pytest.raises(ValueError, match=message):
        comparison.pair_runs([zero, learn], [('zero', 'learn')])


def test_repeated_runs_require_explicit_pair_selection(tmp_path):
    zero = run_fixture(tmp_path, 'zero', 'zero')
    learn = run_fixture(tmp_path, 'learn', 'learn')
    repeated = run_fixture(tmp_path, 'repeat', 'learn')
    with pytest.raises(ValueError, match='ambiguous'):
        comparison.pair_runs([zero, learn, repeated])
    assert comparison.pair_runs([zero, learn, repeated], [('zero', 'learn')]) == [(zero, learn)]


@pytest.mark.parametrize('change', [dict(env_id='other'), dict(reward_alpha=.2),
                                   dict(lr=.02), dict(obs_duty=True), dict(seed=1),
                                   dict(scene={'backend': 'other'})])
def test_explicit_pair_rejects_any_common_config_mismatch(tmp_path, change):
    zero = run_fixture(tmp_path, 'zero', 'zero')
    learn = run_fixture(tmp_path, 'learn', 'learn', **change)
    with pytest.raises(ValueError, match='configuration'):
        comparison.pair_runs([zero, learn], [('zero', 'learn')])


@pytest.mark.parametrize('damage', ['source', 'incomplete', 'recovery', 'identity', 'nan',
                                   'empty', 'zero-baseline', 'checkpoint', 'unreadable-checkpoint',
                                   'other-history', 'duplicate-id',
                                   'overflow-baseline', 'overflow-policy'])
def test_invalid_or_unrelated_artifacts_are_refused(tmp_path, damage):
    zero = run_fixture(tmp_path, 'zero', 'zero')
    learn = run_fixture(tmp_path, 'learn', 'learn', source='other' if damage == 'source' else 'source-a')
    run = learn['hist']['run']
    runs = [zero, learn]
    if damage == 'incomplete': run['status'] = 'running'
    elif damage == 'recovery': run['recovery_mode'] = 'new_episode_segment'
    elif damage == 'identity': learn['cfg']['gamma'] = .5
    elif damage == 'nan': learn['hist']['power_norm'][0] = float('nan')
    elif damage == 'empty': learn['hist']['power_norm'] = []
    elif damage == 'zero-baseline': zero['hist']['power_norm'] = [0., 0.]
    elif damage == 'checkpoint': (tmp_path / 'learn.pt').write_bytes(b'changed')
    elif damage == 'unreadable-checkpoint':
        checkpoint = tmp_path / 'learn.pt'
        checkpoint.write_bytes(b'invalid checkpoint')
        learn['checkpoint_sha256'] = file_digest(checkpoint)
    elif damage == 'other-history': learn['hist']['n_spawns'] = 1
    elif damage == 'duplicate-id': runs.append(copy.deepcopy(learn))
    elif damage == 'overflow-baseline': zero['hist']['power_norm'] = [1e308, 1e308]
    elif damage == 'overflow-policy': learn['hist']['power_norm'] = [1e308] * 3
    with pytest.raises(ValueError):
        comparison.pair_runs(runs, [('zero', 'learn')])
