"""
contour_refine.py —— 轮廓解之后的亚像素边缘精修（recon.py --refine-edges 启用）。

轮廓距离变换取自二值掩码，轮廓带约 2 px 宽，带内距离为 0，因此分辨不出 1 px 以内的偏差。
本模块用已收敛的轮廓解限定搜索范围，在原灰度图上直接测边缘：
  1. 沿预测轮廓的法线取 ±HALF_PX 的灰度剖面，取叶片与背景的半高交叉点作为亚像素边缘；
  2. 固定这些对应，以"模型轮廓点到边缘的法向距离"替换同一轮廓点的距离变换残差，再求解一次；
     没有测到边缘的轮廓点、观测到模型的反向距离和全部先验保持不变；
  3. 精修后残差仍偏大时保留轮廓解：这表示固定外形解释不了亚像素边缘，
     强行贴合会让挥舞、桨距吸收外形误差，并经周期先验传到看不见的叶片。

剖面两端按掩码判定内外，不假定叶片比背景暗或亮。
"""
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

HALF_PX = 4.0          # 法线方向的搜索半宽(像素，拟合分辨率)
STEP_PX = 0.25         # 剖面采样间隔(像素)
PLATEAU_PX = 1.0       # 剖面两端各取这么长求叶片/背景灰度
MIN_CONTRAST = 12.0    # 叶片与背景的最低灰度差
MIN_EDGES = 20         # 三路合计少于这么多边缘时不精修
EDGE_GAIN = 2.0        # 边缘残差相对距离变换残差的倍数(对应 1σ = 1 px)
MAX_SCALE_PX = 1.0     # 接受精修的残差稳健尺度上限(像素)，经验门槛
HISTORY = 15           # 稳健尺度取中位数的最近候选数
PARAMS = {'half_px': HALF_PX, 'step_px': STEP_PX, 'plateau_px': PLATEAU_PX, 'min_contrast': MIN_CONTRAST,
          'min_edges': MIN_EDGES, 'edge_gain': EDGE_GAIN, 'max_scale_px': MAX_SCALE_PX, 'history': HISTORY}


@dataclass
class Edges:
    """一路相机一帧的亚像素边缘。index 指向展平后的加密轮廓点 (3,S',2)。"""
    index: np.ndarray      # (K,)
    point: np.ndarray      # (K,2) 边缘位置
    normal: np.ndarray     # (K,2) 单位法线，由叶片指向背景

    def distance(self, sil):
        """模型轮廓点到边缘的有向法向距离(像素)；投影失效的点为 nan。"""
        return ((sil.reshape(-1, 2)[self.index] - self.point) * self.normal).sum(1)


def no_edges():
    return Edges(np.zeros(0, int), np.zeros((0, 2)), np.zeros((0, 2)))


def outward_normals(sil):
    """加密轮廓 (3,S',2,2) 每点的单位法线，方向背离同一截面左右轮廓点的中点。"""
    d = np.gradient(sil, axis=1)
    n = np.stack([-d[..., 1], d[..., 0]], -1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True) + 1e-9
    side = ((sil - sil.mean(2, keepdims=True)) * n).sum(-1, keepdims=True)
    return np.where(side < 0, -n, n)


def measure_edges(gray, mask, sil, known=None):
    """在灰度图上测量预测轮廓附近的亚像素边缘。

    只接受剖面内端在掩码内、外端在掩码外、全程位于已知区域、对比度足够且
    恰有一次半高交叉的点；叶片互相遮挡、贴近画幅边框或背景有杂边的点因此被排除。
    """
    H, W = gray.shape
    if mask.shape != gray.shape or (known is not None and known.shape != gray.shape):
        raise ValueError('edge refinement requires matching image, mask and support sizes')
    points, normals = sil.reshape(-1, 2), outward_normals(sil).reshape(-1, 2)
    margin = HALF_PX + 2.0
    with np.errstate(invalid='ignore'):
        inside = ((points >= margin) & (points <= np.array([W, H]) - 1 - margin)).all(1)
    index = np.flatnonzero(inside & np.isfinite(normals).all(1))
    if len(index) == 0:
        return no_edges()
    offset = np.arange(-HALF_PX, HALF_PX + STEP_PX / 2, STEP_PX)
    xy = (points[index, None] + offset[None, :, None] * normals[index, None]).astype(np.float32)
    profile = cv2.remap(gray.astype(np.float32), xy[..., 0], xy[..., 1], cv2.INTER_LINEAR)
    k = int(round(PLATEAU_PX / STEP_PX))
    blade, sky = profile[:, :k].mean(1), profile[:, -k:].mean(1)
    # 归一化后叶片端为 -0.5、背景端为 +0.5，与明暗极性无关
    contrast = sky - blade
    enough = np.abs(contrast) >= MIN_CONTRAST
    level = (profile - 0.5 * (blade + sky)[:, None]) / np.where(enough, contrast, 1.0)[:, None]
    outside = level > 0
    change = outside[:, 1:] != outside[:, :-1]
    ix, iy = np.round(xy[..., 0]).astype(int), np.round(xy[..., 1]).astype(int)
    ok = (enough & (change.sum(1) == 1) & ~outside[:, 0]
          & (mask[iy[:, 0], ix[:, 0]] > 0) & (mask[iy[:, -1], ix[:, -1]] == 0))
    if known is not None:       # 双线性取样用到的像素必须全部已知
        support = cv2.remap(np.asarray(known, np.float32), xy[..., 0], xy[..., 1], cv2.INTER_LINEAR)
        ok &= (support > 1 - 1e-6).all(1)
    row = np.flatnonzero(ok)
    j = change[row].argmax(1)
    a, b = level[row, j], level[row, j + 1]
    d = offset[j] + STEP_PX * (-a) / (b - a)
    index = index[row]
    return Edges(index, points[index] + d[:, None] * normals[index], normals[index])


def robust_scale(residual):
    """1.4826·median|r|。"""
    return 1.4826 * float(np.median(np.abs(residual)))


class EdgeRefiner:
    """对每帧轮廓解尝试一次精修。历史只累计残差尺度，包含被拒绝的候选。"""

    def __init__(self):
        self.scales = deque(maxlen=HISTORY)

    def refine(self, fitter, obs, grays, solution, x_pred, w_prior, active, max_nfev):
        """solution = (x, std, res)。返回 (采用的解, 诊断)；不接受时原样返回 solution。"""
        x, _, coarse = solution
        edges = [measure_edges(g, o.mask, sil, None if o.support_dt is None else o.known)
                 if o.has else no_edges()
                 for g, o, sil in zip(grays, obs, fitter.dense_silhouettes(x))]
        info = {'accepted': False, 'reason': None, 'edges': int(sum(len(e.index) for e in edges)),
                'scale_px': None, 'median_scale_px': None}
        if info['edges'] < MIN_EDGES:
            info['reason'] = 'too_few_edges'
            return solution, info
        fitter.edges = edges
        try:
            candidate = fitter.solve(obs, x, x_pred, w_prior=w_prior, max_nfev=max_nfev, active=active)
        finally:
            fitter.edges = None
        res = candidate[2]
        info['nfev'] = int(res.nfev)
        if not res.success or not np.isfinite(candidate[0]).all():
            info['reason'] = 'not_converged'
            return solution, info
        distance = np.concatenate(
            [e.distance(sil) for e, sil in zip(edges, fitter.dense_silhouettes(candidate[0]))])
        if not np.isfinite(distance).all():             # 有轮廓点不再有有效投影
            info['reason'] = 'lost_edges'
            return solution, info
        scale = robust_scale(distance)
        self.scales.append(scale)
        info['scale_px'], info['median_scale_px'] = scale, float(np.median(self.scales))
        if max(info['scale_px'], info['median_scale_px']) > MAX_SCALE_PX:
            info['reason'] = 'residual_scale'
            return solution, info
        if res.observation_rank < coarse.observation_rank:
            info['reason'] = 'rank_loss'
            return solution, info
        info['accepted'] = True
        return candidate, info
