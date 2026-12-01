"""FLORIS 接口与水平切面数值提取，供研究探针和静态绘图使用。"""
from numbers import Real

import numpy as np


def get_floris(env):
    """从 WFCRL 环境及其包装器取得 FLORIS interface。"""
    obj = env
    seen = set()
    while obj is not None and id(obj) not in seen:
        seen.add(id(obj))
        interface = getattr(getattr(obj, "mdp", None), "interface", None)
        fi = getattr(interface, "fi", None)
        if fi is not None:
            return fi
        obj = getattr(obj, "env", None)
    raise ValueError("找不到 mdp / FLORIS interface")


def extract_wake_plane(fi, hub_h, yaw_angles=None):
    """返回场地坐标 (X, Y, Z, U)，原生切面两维分别沿顺风、横风方向。"""
    if isinstance(hub_h, (bool, np.bool_)) or not isinstance(hub_h, Real):
        raise ValueError("hub_h 必须为有限高度，单位 m")
    try:
        hub_h = float(hub_h)
    except (ValueError, OverflowError) as exc:
        raise ValueError("hub_h 必须为有限高度，单位 m") from exc
    if not np.isfinite(hub_h):
        raise ValueError("hub_h 必须为有限高度，单位 m")
    if yaw_angles is None:
        try:
            yaw_angles = fi.floris.farm.yaw_angles
        except AttributeError as exc:
            raise ValueError("FLORIS 缺少默认 yaw_angles") from exc
    calculate = getattr(fi, "calculate_horizontal_plane", None)
    if not callable(calculate):
        raise ValueError("FLORIS 缺少水平切面接口")
    plane = calculate(height=hub_h, yaw_angles=yaw_angles)
    field = getattr(getattr(fi, "floris", None), "flow_field", None)
    directions = getattr(field, "wind_directions", None)
    direction = (np.asarray(directions).item()
                 if directions is not None and hasattr(plane, "resolution") else None)
    xx, yy, velocities = _plane_grid(plane, direction)
    return (xx[:, :, None], yy[:, :, None], np.full((*xx.shape, 1), hub_h),
            velocities[:, :, None])


def _wind_xy(x, y, direction, xc, yc):
    """将场地 XY 绕给定中心投影到 FLORIS 的顺风、横风轴。"""
    angle = np.deg2rad((direction - 270.) % 360.)
    c, s = np.cos(angle), np.sin(angle)
    return (xc + (x - xc) * c - (y - yc) * s,
            yc + (x - xc) * s + (y - yc) * c)


def _plane_grid(plane, direction):
    """按格点索引排列实际坐标与风速，保留原生切面的邻接关系。"""
    try:
        x, y, u = (np.asarray(plane.df[col].values, dtype=float) for col in ("x1", "x2", "u"))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("FLORIS 切面必须含数值列 x1、x2、u") from exc
    if x.ndim != 1 or y.shape != x.shape or u.shape != x.shape or not x.size:
        raise ValueError("FLORIS 切面列须为等长非空向量")
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("FLORIS 切面坐标必须有限")
    if direction is None:
        xs, ix = np.unique(x, return_inverse=True)
        ys, iy = np.unique(y, return_inverse=True)
        nx, ny = len(xs), len(ys)
    else:
        nx, ny = plane.resolution
        if nx < 1 or ny < 1 or nx * ny != x.size:
            raise ValueError("FLORIS 切面点数与分辨率不一致")
        along, cross = _wind_xy(x, y, direction, x.mean(), y.mean())
        tol = 64 * np.finfo(float).eps * max(1., np.abs(x).max(), np.abs(y).max())

        def indices(values, count):
            axis = np.linspace(values.min(), values.max(), count)
            if count == 1:
                index = np.zeros(values.size, dtype=int)
            else:
                span = axis[-1] - axis[0]
                if span <= tol:
                    raise ValueError("FLORIS 切面格点重合")
                index = np.rint((values - axis[0]) * (count - 1) / span).astype(int)
            if not np.allclose(values, axis[index], atol=tol, rtol=0.):
                raise ValueError("FLORIS 切面坐标与旋转格网不符")
            return index

        ix, iy = indices(along, nx), indices(cross, ny)
    flat_index = ix * ny + iy
    order = np.argsort(flat_index)
    if nx * ny != x.size or not np.array_equal(flat_index[order], np.arange(x.size)):
        raise ValueError("FLORIS 切面必须为无重复或缺失点的矩形网格")
    return tuple(column[order].reshape(nx, ny) for column in (x, y, u))
