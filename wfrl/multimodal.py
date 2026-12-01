"""
多模态信号合成（FLORIS 后端）：把每台机组的振动/载荷代理量 + 局部 wake 图像
合成出来，供多模态 MAPPO 观测和后续 VLM 特征提取使用。

- 振动：steady-state FLORIS 没有时间轴，用物理量合成"载荷/振动签名"特征向量：
    TI（湍流强度，疲劳主因）、Ct≈4a(1-a)（推力载荷）、|yaw| 失准（1P 非对称载荷）、
    归一化功率，以及由这些量导出的 1P/3P 谐波幅值代理。
- 视觉：每步算一张低分辨率全场水平切面，再在每台机组周围切一块局部风速图像
    （"这台机组正对着的来流/尾流长什么样"），可直接喂 CNN / 视觉编码器。

对外主接口：
    vibration_features(fi)            -> (n_turb, VIB_DIM)  float32
    wake_images(fi, hub_h)            -> (n_turb, 1, H, W)  float32  (0..1.5)
    vibration_waveform(fi, i, n=128)  -> (n,)  合成时序，仅用于可视化/VLM demo
"""
from numbers import Integral, Real

import numpy as np
from scipy.interpolate import RegularGridInterpolator

from wfrl.floris_field import _plane_grid, _wind_xy

VIB_DIM = 6                 # 振动特征向量维度
IMG_HW = (48, 48)           # 每台机组 wake 图像分辨率
PATCH_M = 500.0             # 局部图像覆盖的物理半宽（米），中心为机组位置
PLANE_RES = (128, 72)       # 全场平面 (x_res, y_res)，一步算一次再切
P_RATED = 5.0e6            # 额定功率（W），用于功率归一化
YAW_MAX = 40.0             # yaw 归一化基准（度）


# ---------------------------------------------------------------------------
# 振动 / 载荷代理量
# ---------------------------------------------------------------------------
def _turbine_scalars(fi):
    """取单风况下每台机组的有限 (TI, a, power, yaw)，TI 不得为负。"""
    ti = np.ravel(fi.get_turbine_TIs()).astype(np.float64)
    a = np.ravel(fi.get_turbine_ais()).astype(np.float64)
    power = np.ravel(fi.get_turbine_powers()).astype(np.float64)
    yaw = np.ravel(fi.floris.farm.yaw_angles).astype(np.float64)
    n_turb = np.asarray(fi.layout_x).size
    if not n_turb or any(values.shape != (n_turb,) for values in (ti, a, power, yaw)):
        raise ValueError("FLORIS 每个标量须在单风况下为每台机组提供一个值")
    if not all(np.isfinite(values).all() for values in (ti, a, power, yaw)):
        raise ValueError("FLORIS TI、a、power、yaw 必须有限")
    if np.any(ti < 0):
        raise ValueError("FLORIS TI 不得为负")
    return ti, a, power, yaw


def vibration_features(fi):
    """返回 (n_turb, VIB_DIM) 的振动/载荷签名，各分量已粗归一化到 ~[0,1]。

    列含义：[TI, Ct, |yaw|/YAW_MAX, P/P_RATED, load_1P, load_3P]
      Ct      = 4a(1-a)                 推力系数（轴向载荷）
      load_1P ∝ Ct·(TI + |sin yaw|)     1P 非对称载荷（yaw 失准 + 湍流）
      load_3P ∝ Ct·TI                   3P/叶片通过载荷（湍流驱动）
    输入须为单风况的有限机组标量，TI 不得为负；float32 溢出时抛出 ValueError。
    """
    ti, a, power, yaw = _turbine_scalars(fi)
    try:
        with np.errstate(over="raise", invalid="raise"):
            ct = 4.0 * a * (1.0 - a)
            yaw_abs = np.abs(yaw) / YAW_MAX
            p_norm = np.clip(power / P_RATED, 0.0, 1.5)
            load_1p = ct * (ti + np.abs(np.sin(np.deg2rad(yaw))))
            load_3p = ct * ti
            feats = np.stack([ti, ct, yaw_abs, p_norm, load_1p, load_3p], axis=1)
            return feats.astype(np.float32)
    except FloatingPointError as exc:
        raise ValueError("FLORIS 振动观测必须为有限 float32 数值") from exc


def vibration_waveform(fi, i, n=128, fs=50.0, rotor_hz=0.2):
    """为第 i 台机组合成一段"振动传感器"时序（仅可视化/VLM demo 用，不进 RL 观测）。

    1P = 转子频率，3P = 叶片通过频率；幅值由该机组的载荷签名调制。
    fs 为有限正采样率，rotor_hz 须有限，单位均为 Hz；n 为非负整数。
    """
    if isinstance(n, (bool, np.bool_)) or not isinstance(n, Integral) or n < 0:
        raise ValueError("n 必须为非负整数样本数")
    if isinstance(fs, (bool, np.bool_)) or not isinstance(fs, Real):
        raise ValueError("fs 必须为有限正采样率，单位 Hz")
    try:
        fs = float(fs)
    except (ValueError, OverflowError) as exc:
        raise ValueError("fs 必须为有限正采样率，单位 Hz") from exc
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError("fs 必须为有限正采样率，单位 Hz")
    if isinstance(rotor_hz, (bool, np.bool_)) or not isinstance(rotor_hz, Real):
        raise ValueError("rotor_hz 必须为有限频率，单位 Hz")
    try:
        rotor_hz = float(rotor_hz)
    except (ValueError, OverflowError) as exc:
        raise ValueError("rotor_hz 必须为有限频率，单位 Hz") from exc
    if not np.isfinite(rotor_hz):
        raise ValueError("rotor_hz 必须为有限频率，单位 Hz")
    feats = vibration_features(fi)[i]
    ti, ct, yaw_abs, p_norm, load_1p, load_3p = feats
    t = np.arange(n) / fs
    sig = (load_1p * np.sin(2 * np.pi * rotor_hz * t)
           + load_3p * np.sin(2 * np.pi * 3 * rotor_hz * t + 0.3)
           + 0.15 * ti * _det_noise(n, i))
    return sig.astype(np.float32)


def _det_noise(n, seed_idx):
    """确定性伪噪声（不依赖全局 RNG，避免破坏可复现性）。"""
    k = np.arange(n)
    return np.sin(k * (7.1 + seed_idx) + 1.3 * seed_idx) * np.cos(k * 0.37 + seed_idx)


# ---------------------------------------------------------------------------
# 视觉：局部 wake 图像
# ---------------------------------------------------------------------------
def _layout_coordinates(fi):
    lx, ly = np.asarray(fi.layout_x), np.asarray(fi.layout_y)
    if (lx.ndim != 1 or ly.shape != lx.shape or not lx.size
            or not np.isfinite(lx).all() or not np.isfinite(ly).all()):
        raise ValueError("FLORIS 机组 X/Y 坐标须为等长、非空、有限的一维数组")
    return lx, ly


def farm_wake_plane(fi, hub_h, res=PLANE_RES, margin=PATCH_M):
    """算一张覆盖全场（+margin）的低分辨率水平风速切面。

    返回 (U, x0, x1, y0, y1)。U[iy, ix] 对应场地固定的等距 X/Y 格点，
    风速来自当前偏航下覆盖该区域的原生水平切面，沿原生格网作双线性插值。
    """
    lx, ly = _layout_coordinates(fi)
    x0, x1 = lx.min() - margin, lx.max() + margin
    y0, y1 = ly.min() - margin, ly.max() + margin
    xr, yr = res
    direction = np.asarray(fi.floris.flow_field.wind_directions).item()
    x, y = np.meshgrid(np.linspace(x0, x1, xr), np.linspace(y0, y1, yr))
    along, cross = _wind_xy(x, y, direction, (lx.min() + lx.max()) / 2.,
                            (ly.min() + ly.max()) / 2.)
    x_bounds = (along.min(), along.max())
    y_bounds = (cross.min(), cross.max())
    plane = fi.calculate_horizontal_plane(
        height=hub_h, x_resolution=xr, y_resolution=yr,
        x_bounds=x_bounds, y_bounds=y_bounds, yaw_angles=fi.floris.farm.yaw_angles,
    )
    _, _, native = _plane_grid(plane, direction)
    if not np.isfinite(native).all():
        raise ValueError("FLORIS 尾流观测风速必须有限")
    try:
        with np.errstate(over="raise", invalid="raise"):
            axes = (np.linspace(*x_bounds, xr), np.linspace(*y_bounds, yr))
            U = RegularGridInterpolator(axes, native)((along, cross)).astype(np.float32)
    except FloatingPointError as exc:
        raise ValueError("FLORIS 尾流观测必须为有限 float32 数值") from exc
    return U, float(x0), float(x1), float(y0), float(y1)


def wake_images(fi, hub_h, res=PLANE_RES, patch_m=PATCH_M, out_hw=IMG_HW):
    """返回 (n_turb, 1, H, W)：每台机组 ±patch_m 的局部风速图像，按自由来流归一化 ~[0,1]。

    每台图像以机组场地坐标为中心，在等距 XY 像素位置对全场切面作双线性插值。
    自由来流须为有限正风速，切面须能表示为有限 float32 数值。
    """
    u_free = float(np.ravel(fi.floris.flow_field.wind_speeds)[0])
    if not np.isfinite(u_free) or u_free <= 0:
        raise ValueError("FLORIS 自由来流风速必须为有限正数")
    U, x0, x1, y0, y1 = farm_wake_plane(fi, hub_h, res=res, margin=max(PATCH_M, patch_m))
    ny, nx = U.shape
    lx, ly = _layout_coordinates(fi)
    sample = RegularGridInterpolator((np.linspace(y0, y1, ny), np.linspace(x0, x1, nx)), U)
    h, w = out_hw
    dx, dy = np.meshgrid(np.linspace(-patch_m, patch_m, w) if w != 1 else [0.],
                         np.linspace(-patch_m, patch_m, h) if h != 1 else [0.])
    imgs = np.empty((len(lx), 1, h, w), dtype=np.float32)
    for k, (xc, yc) in enumerate(zip(lx, ly)):
        patch = sample((yc + dy, xc + dx)) / max(u_free, 1e-6)
        imgs[k, 0] = np.clip(patch, 0.0, 1.5)
    return imgs
