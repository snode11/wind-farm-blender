"""
eval_texture.py —— 有真值时给纹理重建打分(合成数据用)，并出对比图。

由 texture.json 的 fusion_frames、重建与真值确定叶片的循环对应。对每个真值缺陷，
覆盖率按实际物理尺寸内已观测及应评的纹素中心计数。局部对比保留率和展向分辨率的最小统计宽度为 5 cm。
完整覆盖率超过 50% 时可在该窗口比较异常质心的展向和弦向位置（米）。
对比图的上排为真值，下排为对应的重建纹理或无法判定的标记。

    python eval_texture.py --recon out/synth_tex/recon.json --truth data/synth_tex/truth.json \
                           --truth-tex data/synth_tex/truth_texture.npz [--tex out/synth_tex/texture]
"""
import argparse
import json
import os

import cv2
import numpy as np

try:
    from .atlas import Atlas, validate_atlas_meta
    from .evaluate import align, frame_index
    from .model import Rotor, TurbineConfig, load_json, save_json
    from .raster import sample
except ImportError:
    from atlas import Atlas, validate_atlas_meta
    from evaluate import align, frame_index
    from model import Rotor, TurbineConfig, load_json, save_json
    from raster import sample


def truth_atlas_metadata(texture_archive, truth, rotor):
    """优先使用已保存真值坐标；仅原默认尺寸的旧包允许明确推定默认合同。"""
    albedo, height = texture_archive['albedo'], texture_archive['height']
    if albedo.ndim != 3 or albedo.shape[0] != 3 or height.shape != albedo.shape:
        raise ValueError('truth texture requires equal (3,H,W) albedo and height arrays')
    embedded = None
    if 'atlas_meta' in texture_archive:
        try:
            embedded = json.loads(texture_archive['atlas_meta'].item())
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError('truth_texture.npz atlas_meta is invalid JSON') from exc
    sidecar = truth.get('atlas')
    if embedded is not None and sidecar is not None and embedded != sidecar:
        raise ValueError('truth atlas metadata differs between NPZ and truth.json')
    meta = embedded if embedded is not None else sidecar
    origin = 'embedded_npz' if embedded is not None else 'truth_json'
    if meta is None:
        # 旧 synth 交付使用默认模板；不能从另一个重建模型推定真值表面。
        source_rotor = Rotor(TurbineConfig.from_dict(truth.get('turbine')))
        meta = Atlas(source_rotor.tpl).meta()
        origin = 'legacy_default_inferred'
        if tuple(albedo.shape[-2:]) != (meta['H'], meta['W']):
            raise ValueError('non-default truth atlas requires saved atlas metadata')
    meta = validate_atlas_meta(meta, albedo.shape)
    if 'radii_m' not in meta:
        # 初期元数据只记录 r/dr；与同一模板范围匹配后补齐其周线坐标。
        source_rotor = Rotor(TurbineConfig.from_dict(truth.get('turbine')))
        known = Atlas(source_rotor.tpl).meta()
        if not np.allclose([meta['r0'], meta['r1']], [known['r0'], known['r1']]):
            raise ValueError('truth atlas needs saved physical surface mapping for this span')
        meta.update({k: known[k] for k in ('radii_m', 'perimeter_m', 'tau_le')})
    return meta, origin


def resample_truth_to_atlas(field, source_meta, target):
    """真值在重建纹素的物理 (r,c 米) 位置采样，尺寸不同也不复用行列下标。"""
    source_meta = validate_atlas_meta(source_meta, field.shape)
    if field.ndim != 3 or field.shape[0] != 3:
        raise ValueError('truth field must have shape (3,H,W)')
    if target.r0 < source_meta['r0'] - 1e-8 or target.r1 > source_meta['r1'] + 1e-8:
        raise ValueError('reconstruction atlas extends outside truth physical span')
    if 'radii_m' not in source_meta:
        raise ValueError('truth atlas physical surface mapping is required')
    radii = np.asarray(source_meta['radii_m'])
    per = np.interp(target.r_rows, radii, source_meta['perimeter_m'])
    le = np.interp(target.r_rows, radii, source_meta['tau_le'])
    rows = np.broadcast_to(((target.r_rows - source_meta['r0']) / source_meta['dr'] - 0.5)[:, None],
                           (target.H, target.W))
    tau = le[:, None] + target.c_grid / per[:, None]
    cols = tau * source_meta['W'] - 0.5
    return np.stack([sample(a.astype(np.float32), rows, cols) for a in field])


def window(atlas, r, c, half_r=1.0, half_c=0.8):
    row, col = atlas.row_of_r(r), atlas.col_of_c(r, c)
    per = float(np.interp(r, atlas.tpl.r, atlas.perim_v))
    hr, hc = int(half_r / atlas.dr), int(half_c / per * atlas.W)
    r0, r1 = int(max(row - hr, 0)), int(min(row + hr + 1, atlas.H))
    cols = np.arange(int(col) - hc, int(col) + hc + 1) % atlas.W
    return slice(r0, r1), cols, per


def anomaly(img, has, d, atlas, rows, cols):
    """缺陷响应：相对局部中位数的偏差；鼓包看梯度(明暗)而不是亮度。"""
    x = img[rows][:, cols].astype(np.float32)
    h = has[rows][:, cols]
    med = np.median(x[h]) if h.any() else 1.0
    a = np.where(h, x - med, 0.0)
    if d['type'] == 'bump':
        a = np.where(h, cv2.GaussianBlur(x, (0, 0), 3) - med, 0.0)
    return a, med


def centroid(a, sign, atlas, rows, cols, per):
    s = np.clip(sign * a, 0, None)
    thr = 0.5 * s.max() if s.max() > 0 else 1
    s = np.where(s >= thr, s, 0)
    if s.sum() <= 0:
        return None
    yy, xx = np.mgrid[0:s.shape[0], 0:s.shape[1]]
    cy, cx = (s * yy).sum() / s.sum(), (s * xx).sum() / s.sum()
    r = atlas.r0 + (rows.start + cy + 0.5) * atlas.dr
    c = (cx - (len(cols) - 1) / 2) * per / atlas.W
    return r, c


def _unique_frames(rows):
    """重复的编号不能用来识别某一帧。"""
    result = {}
    if isinstance(rows, list):
        for row in rows:
            index = row.get('frame') if isinstance(row, dict) else None
            if type(index) is int and index >= 0:
                result[index] = row if index not in result else None
    return result


def blade_mapping(contributors, recon, truth, n_sections):
    """核对参与融合的帧、已提供的时刻和有效状态，所有可辨认的位移须一致。"""
    rec_frames = _unique_frames(recon.get('frames'))
    truth_frames = _unique_frames(truth.get('frames'))
    evidence = []
    for index, source in _unique_frames(contributors).items():
        rec, target = rec_frames.get(index), truth_frames.get(index)
        if source is None or rec is None or target is None:
            continue
        if (rec.get('reconstruction_valid', True) is not True or rec.get('reconstruction_status') in
                ('no_observations', 'prior_prediction', 'unidentifiable', 'unavailable', 'nonfinite_solution')):
            continue
        times = [source.get('t'), rec.get('t')]
        if 't' in target:
            times.append(target['t'])
        if (any(type(t) not in (int, float) or not np.isfinite(t) for t in times)
                or max(times) - min(times) > 1e-9):
            continue
        try:
            sections = n_sections if 'observed_sections' in rec else None
            state, seen = frame_index({'frames': [rec]}, 'reconstruction', sections)[index]
            true_state, _ = frame_index({'frames': [target]}, 'truth')[index]
        except ValueError:
            continue
        if (seen is None and rec.get('reconstruction_valid') is not True) or (seen is not None and not seen.any()):
            continue
        shift, residual = align(state, true_state)
        if np.isclose(abs(residual), 60.0, atol=1e-9, rtol=0):
            continue  # 相邻两个 120° 位移的角距离相同。
        evidence.append({'frame': index, 't': source['t'], 'shift': shift})
    shifts = {item['shift'] for item in evidence}
    shift = next(iter(shifts)) if len(shifts) == 1 else None
    if shift is not None:
        reason = 'consistent_fusion_frames'
    elif shifts:
        reason = 'conflicting_fusion_shifts'
    elif contributors is None:
        reason = 'fusion_frames_not_recorded'
    elif not contributors:
        reason = 'no_fusion_frames'
    else:
        reason = 'no_eligible_matching_frames'
    return {'blade_shift': shift, 'mapping_status': 'mapped' if shift is not None else 'unmapped',
            'mapping_reason': reason, 'mapping_frames': evidence}


def score_defect(d, shift, atlas, albedo, val, has, res_s):
    """在真值尺寸内按纹素中心计数。局部窗口提供亮度基线与质心搜索范围。"""
    bt = d['blade']
    core = ((np.abs(atlas.r_rows[:, None] - d['r']) <= d['span'] / 2) &
            (np.abs(atlas.c_grid - d['c']) <= d['chord'] / 2))
    total = int(core.sum())
    out = {'id': d['id'], 'name': d['name'], 'blade_true': bt + 1, 'blade_recon': None,
           'total_core_texels': total, 'observed_core_texels': None, 'cover': None,
           'contrast_keep': None, 'err_span_m': None, 'err_chord_m': None, 'res_span_cm': None}
    if shift is None:
        return out
    br = (bt - shift) % 3
    observed = core & has[br]
    count = int(observed.sum())
    out.update(blade_recon=br + 1, observed_core_texels=count)
    cover = count / total if total else None
    out['cover'] = None if cover is None else round(cover, 3)

    rows, cols, per = window(atlas, d['r'], d['c'])
    local = ((np.abs(atlas.r_rows[rows, None] - d['r']) <= max(d['span'], 0.05) / 2) &
             (np.abs(atlas.c_grid[rows][:, cols] - d['c']) <= max(d['chord'], 0.05) / 2))
    if not local.any():
        return out
    if has[br][rows][:, cols][local].any():
        resolution = res_s[br][rows][:, cols][local]
        if not np.isnan(resolution).all():
            median = float(np.nanmedian(resolution))
            if np.isfinite(median):
                out['res_span_cm'] = round(median * 100, 1)
    if d['type'] == 'bump':
        return out  # 鼓包只有高度真值。

    ta, _ = anomaly(albedo[bt] / 0.95, np.ones_like(has[br]), d, atlas, rows, cols)
    ra, _ = anomaly(val[br], has[br], d, atlas, rows, cols)
    true_contrast = float(ta[local].mean())
    if abs(true_contrast) > 1e-6:
        out['contrast_keep'] = round(float(ra[local].mean()) / true_contrast, 3)
    sign = np.sign(d.get('albedo', 1.0) - 0.95)
    if cover is not None and cover > 0.5 and sign:
        c_rec = centroid(ra, sign, atlas, rows, cols, per)
        c_true = centroid(ta, sign, atlas, rows, cols, per)
        if c_rec and c_true:
            out['err_span_m'] = round(c_rec[0] - c_true[0], 3)
            out['err_chord_m'] = round(c_rec[1] - c_true[1], 3)
    return out


def save_figure(path, defects, scores, atlas, albedo, height, val, has):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    def show_tile(ax, data):
        tile = cv2.resize(data.astype(np.uint8), None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        ax.imshow(tile, cmap='gray', vmin=0, vmax=255)

    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DengXian', 'PingFang HK',
                                     'Noto Sans CJK SC', 'Arial Unicode MS', 'DejaVu Sans']
    if not defects:
        fig = plt.figure(figsize=(4, 2))
        fig.text(0.5, 0.5, '真值未列缺陷', ha='center', va='center')
    else:
        fig, axs = plt.subplots(2, len(defects), figsize=(2.6 * len(defects), 6.2), squeeze=False)
        for j, (d, score) in enumerate(zip(defects, scores)):
            bt = d['blade']
            rows, cols, per = window(atlas, d['r'], d['c'])
            if d['type'] == 'bump':
                patch = height[bt][rows][:, cols]
                if len(cols) == 1:
                    gradient = height[bt][rows][:, (cols + 1) % atlas.W] - patch
                else:
                    gradient = np.gradient(patch, axis=1)
                tv = np.clip(150 + 1500 * gradient / (per / atlas.W), 0, 255)
            else:
                tv = np.clip(150 * albedo[bt][rows][:, cols] / 0.95, 0, 255)
            show_tile(axs[0, j], tv)
            axs[0, j].set_title('%s 真值\n%s' % (d['id'], d['name']), fontsize=8)
            if score['blade_recon'] is None:
                axs[1, j].text(0.5, 0.5, '叶片对应无法判定', ha='center', va='center')
            else:
                br = score['blade_recon'] - 1
                rv = np.where(has[br][rows][:, cols], np.clip(150 * val[br][rows][:, cols], 0, 255), 128)
                show_tile(axs[1, j], rv)
                sub = '核心无纹素' if score['cover'] is None else '覆盖 %.0f%%' % (100 * score['cover'])
                if score['err_span_m'] is not None:
                    sub += '\n定位误差 展%+.0f / 弦%+.0f cm' % (100 * score['err_span_m'], 100 * score['err_chord_m'])
                axs[1, j].set_title('重建纹理  ' + sub, fontsize=8)
            for ax in axs[:, j]:
                ax.set_xticks([])
                ax.set_yticks([])
        axs[0, 0].set_ylabel('↑叶根  展向 2 m  叶尖↓', fontsize=8)
        fig.suptitle('叶片表面图集窗口(展向 2 m × 沿表面弦向 1.6 m)：上 = 真值，下 = 由视频反投影融合', fontsize=10)
    try:
        fig.savefig(path, bbox_inches='tight', dpi=130)
    finally:
        plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--recon', required=True)
    ap.add_argument('--truth', required=True)
    ap.add_argument('--truth-tex', required=True)
    ap.add_argument('--tex', default=None)
    ap.add_argument('--fig', default=None)
    args = ap.parse_args()
    tex_dir = args.tex or os.path.join(os.path.dirname(os.path.abspath(args.recon)), 'texture')
    R, T = load_json(args.recon), load_json(args.truth)
    rotor = Rotor(TurbineConfig.from_dict(R['turbine']))
    tj = load_json(os.path.join(tex_dir, 'texture.json'))
    atlas = Atlas(rotor.tpl, dr=tj['atlas']['dr'], n_cols=tj['atlas']['W'])
    D = np.load(os.path.join(tex_dir, 'texture_data.npz'))
    val, has, res_s = D['val'].astype(np.float32), D['has'], D['res_s'].astype(np.float32)
    validate_atlas_meta(tj['atlas'], val.shape)
    if val.shape != (3, atlas.H, atlas.W) or has.shape != val.shape or res_s.shape != val.shape:
        raise ValueError('reconstruction texture arrays differ from atlas metadata')
    if not np.allclose([tj['atlas']['r0'], tj['atlas']['r1']], [atlas.r0, atlas.r1]):
        raise ValueError('reconstruction atlas metadata differs from turbine physical span')
    for key in ('radii_m', 'perimeter_m', 'tau_le'):
        if key in tj['atlas']:
            declared, actual = np.asarray(tj['atlas'][key], float), np.asarray(atlas.meta()[key], float)
            if declared.shape != actual.shape or not np.allclose(declared, actual, rtol=0, atol=1e-8):
                raise ValueError('reconstruction atlas physical surface mapping differs from turbine: ' + key)
    TT = np.load(args.truth_tex)
    truth_meta, truth_meta_origin = truth_atlas_metadata(TT, T, rotor)
    alb = resample_truth_to_atlas(TT['albedo'], truth_meta, atlas)
    hgt = resample_truth_to_atlas(TT['height'], truth_meta, atlas)
    mapping = blade_mapping(tj.get('fusion_frames'), R, T, rotor.cfg.n_sections)
    rows_out = []
    if mapping['blade_shift'] is None:
        print('叶片对应无法判定：', mapping['mapping_reason'])
    print('%-4s %-34s %6s %8s %10s %10s' % ('编号', '缺陷', '覆盖', '对比保留', '展向误差m', '弦向误差m'))
    for d in T['defects']:
        row = score_defect(d, mapping['blade_shift'], atlas, alb, val, has, res_s)
        rows_out.append(row)
        print('%-4s %-34s %6s %8s %10s %10s   展向分辨率 %s cm/px' % (
            d['id'], d['name'], '—' if row['cover'] is None else '%.0f%%' % (100 * row['cover']),
            '—' if row['contrast_keep'] is None else '%.2f' % row['contrast_keep'],
            '—' if row['err_span_m'] is None else '%+.3f' % row['err_span_m'],
            '—' if row['err_chord_m'] is None else '%+.3f' % row['err_chord_m'],
            '—' if row['res_span_cm'] is None else '%.1f' % row['res_span_cm']))
    save_json(os.path.join(tex_dir, 'eval_texture.json'), {
        **mapping, 'defects': rows_out,
        'truth_metadata_origin': truth_meta_origin, 'truth_atlas': truth_meta,
        'evaluation_atlas': atlas.meta(), 'alignment': 'resampled at reconstruction physical r,c coordinates (m)'})
    if args.fig:
        save_figure(args.fig, T['defects'], rows_out, atlas, alb, hgt, val, has)
        print('图 →', args.fig)


if __name__ == '__main__':
    main()
