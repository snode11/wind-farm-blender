import csv

import pytest

from scripts.analysis.paired_yaw_validation import validate_yaw_controls


COMMANDS = [f'T{i}_command_deg' for i in (1, 2, 3)]
FEEDBACK = [f'T{i}_feedback_deg' for i in (1, 2, 3)]
TIMES = ['control_step_wall_s', 'control_step_realtime_clock_s']


def write_trace(path, header, rows):
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


@pytest.mark.parametrize('timing', [[], TIMES[:1], TIMES])
def test_yaw_controls_read_by_name_with_optional_timing(tmp_path, timing):
    path = tmp_path / 'yaw_control.csv'
    header = [*FEEDBACK, 'exchange', *timing, *COMMANDS]
    rows = [[.01, 19.9, -.2, i, *([2.5] * len(timing)), 0, 20, 0] for i in (1, 2)]
    write_trace(path, header, rows)
    validate_yaw_controls(path, 2, [0, 20, 0])


@pytest.mark.parametrize(('header', 'row', 'exchanges'), [
    (['exchange', *COMMANDS, *FEEDBACK[:2]], [1, 0, 20, 0, 0, 0], 1),
    (['exchange', *COMMANDS, *FEEDBACK, FEEDBACK[0]], [1, 0, 20, 0, 0, 0, 0, 0], 1),
    (['exchange', *COMMANDS, *FEEDBACK], [1, 0, 20, 0, 0, 0], 1),
    (['exchange', *COMMANDS, *FEEDBACK], [1, 0, 20, 0, 0, 0, 0, 0], 1),
    (['exchange', *COMMANDS, *FEEDBACK], [2, 0, 20, 0, 0, 0, 0], 1),
    (['exchange', *COMMANDS, *FEEDBACK], [1, 0, 0, 0, 0, 0, 0], 1),
    (['exchange', *COMMANDS, *FEEDBACK], [1, 0, 20, 0, 0, 0, 'nan'], 1),
    (['exchange', *COMMANDS, *FEEDBACK], [1, 0, 20, 0, 0, 0, 0], 2),
    (['exchange', *COMMANDS, *FEEDBACK, *TIMES], [1, 0, 20, 0, 0, 0, 0, 0, 2], 1),
    (['exchange', *COMMANDS, *FEEDBACK, *TIMES], [1, 0, 20, 0, 0, 0, 0, 2, 'inf'], 1),
])
def test_yaw_controls_reject_invalid_evidence(tmp_path, header, row, exchanges):
    path = tmp_path / 'yaw_control.csv'
    write_trace(path, header, [row])
    with pytest.raises(ValueError):
        validate_yaw_controls(path, exchanges, [0, 20, 0])
