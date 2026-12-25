"""Procedural ground and tower images for the T1 Down synthetic view (NumPy only).

The ground resembles dry, vehicle-scarred soil seen from the nacelle: brown-grey
patches, fans of track scratches, a two-rut dirt road, pale salt patches and
pebbles. The tower is a pale shell with diagonal dirt streaks that thicken
away from its rounded corner. Images are ``uint8`` RGB arrays, top row first,
and depend only on the size and the seed.
"""
import numpy as np


def background_uv_transform(frame_aspect, image_size, fit):
    """Scale and offset the ground UVs to sample a centred rectangle of the image."""
    sx = sy = 1.0
    if fit == 'COVER':
        width, height = image_size
        if width <= 0 or height <= 0:
            raise ValueError('背景图片尺寸无效')
        ratio = frame_aspect * height / width
        sx, sy = min(1.0, ratio), min(1.0, 1.0 / ratio)
    return (sx, sy, 1.0), ((1.0 - sx) / 2, (1.0 - sy) / 2, 0.0)


def _smooth(x):
    return x * x * (3 - 2 * x)


def value_noise(height, width, cells_y, cells_x, rng):
    """Smoothly interpolated random lattice, values in [0, 1]."""
    grid = rng.random((cells_y + 2, cells_x + 2))
    ys = np.linspace(0, cells_y, height, endpoint=False)
    xs = np.linspace(0, cells_x, width, endpoint=False)
    y0, x0 = ys.astype(int), xs.astype(int)
    fy, fx = _smooth(ys - y0)[:, None], _smooth(xs - x0)[None, :]
    top = grid[y0][:, x0] * (1 - fx) + grid[y0][:, x0 + 1] * fx
    bottom = grid[y0 + 1][:, x0] * (1 - fx) + grid[y0 + 1][:, x0 + 1] * fx
    return top * (1 - fy) + bottom * fy


def fbm(height, width, cells, octaves, rng, gain=.5):
    total, amplitude, norm = np.zeros((height, width)), 1.0, 0.0
    aspect = width / height
    for octave in range(octaves):
        count = cells * 2 ** octave
        total += amplitude * value_noise(height, width, count, max(1, int(round(count * aspect))), rng)
        norm += amplitude
        amplitude *= gain
    return total / norm


def streaks(height, width, angle_deg, along_px, across_px, rng):
    """Zero-mean, unit-variance noise stretched along ``angle_deg`` (image x right, y down)."""
    white = rng.standard_normal((height, width))
    fy = np.fft.fftfreq(height)[:, None]
    fx = np.fft.rfftfreq(width)[None, :]
    angle = np.radians(angle_deg)
    along = fx * np.cos(angle) + fy * np.sin(angle)
    across = -fx * np.sin(angle) + fy * np.cos(angle)
    gain = np.exp(-2 * np.pi ** 2 * ((along_px * along) ** 2 + (across_px * across) ** 2))
    gain[0, 0] = 0  # the mean of the white noise
    out = np.fft.irfft2(np.fft.rfft2(white) * gain, s=(height, width))
    return out / max(out.std(), 1e-9)


def _blend(image, color, weight):
    weight = np.clip(weight, 0, 1)[..., None]
    return image * (1 - weight) + np.asarray(color, float) * weight


def ground(width, height, seed=1):
    rng = np.random.default_rng(seed)
    unit = float(height)                      # frame height in pixels
    scale = unit / 900.0                      # feature sizes are tuned at 900 px
    image = np.empty((height, width, 3))
    base = fbm(height, width, 3, 4, rng)
    image[:] = np.asarray((134, 127, 112), float)
    image = _blend(image, (116, 119, 115), _smooth(np.clip((base - .35) / .35, 0, 1)))
    dark = fbm(height, width, 2, 3, rng)
    image = _blend(image, (96, 97, 90), .55 * _smooth(np.clip((dark - .55) / .2, 0, 1)))

    # Track scratches: a few fans with their own direction, blended by soft regions.
    regions = [fbm(height, width, 2, 2, rng) for _ in range(4)]
    weights = np.exp(6 * np.stack(regions))
    weights /= weights.sum(0)
    for weight in weights:
        angle = rng.uniform(-80, 80)
        line = streaks(height, width, angle, 22 * scale, .9 * scale, rng)
        scratch = np.clip(-line - 1.0, 0, 2) - .6 * np.clip(line - 1.3, 0, 2)
        image -= (weight * 26 * scratch)[..., None]
    mottle = value_noise(height, width, int(60 * scale), int(60 * scale * width / height), rng)
    image += (16 * (mottle - .5))[..., None]
    grain = rng.standard_normal((height, width))
    grain = (grain + np.roll(grain, 1, 0) + np.roll(grain, 1, 1) + np.roll(grain, (1, 1), (0, 1))) / 2
    image += (7 * grain)[..., None]

    # Dirt road: a lighter compacted strip with two dark ruts.
    points_v = np.array([0.0, .35, .65, 1.0])
    points_u = np.array([.64, .80, .95, 1.19]) + rng.uniform(-.25, .25)
    rows = (np.arange(height) + .5) / unit
    center = np.interp(rows, points_v, points_u) * unit
    slope = np.gradient(center) if height > 1 else np.zeros(height)
    cosine = 1 / np.sqrt(1 + slope ** 2)
    distance = (np.arange(width)[None, :] - center[:, None]) * cosine[:, None] / unit
    image += (12 * np.exp(-(distance / .03) ** 2))[..., None]
    for offset in (-.012, .012):
        rut = np.exp(-((distance - offset) / .004) ** 2)
        image = _blend(image, (92, 90, 82), .45 * rut)

    # Pale salt patches.
    pale = fbm(height, width, 10, 3, rng)
    vv, uu = np.mgrid[0:height, 0:width] / unit
    for _ in range(int(rng.integers(2, 5))):
        cu, cv = rng.uniform(.05, width / unit - .05), rng.uniform(.25, .95)
        angle = rng.uniform(0, np.pi)
        du, dv = uu - cu, vv - cv
        along = du * np.cos(angle) + dv * np.sin(angle)
        across = -du * np.sin(angle) + dv * np.cos(angle)
        envelope = np.exp(-(along / rng.uniform(.04, .12)) ** 2 - (across / rng.uniform(.01, .025)) ** 2)
        image = _blend(image, (214, 210, 198), envelope * _smooth(np.clip((pale - .5) / .15, 0, 1)))

    # Pebbles and grain.
    count = int(width * height * 4e-4)
    py, px = rng.integers(0, height, count), rng.integers(0, width, count)
    tone = rng.choice((-45.0, 30.0), count, p=(.7, .3))
    pebble = np.zeros((height, width))
    radius = max(1, int(round(1.2 * scale)))
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dy * dy + dx * dx <= radius * radius:
                pebble[np.clip(py + dy, 0, height - 1), np.clip(px + dx, 0, width - 1)] = tone
    image += pebble[..., None]
    return np.clip(image, 0, 255).astype(np.uint8)


def tower(width, height, seed=1):
    rng = np.random.default_rng(seed + 7919)
    image = np.empty((height, width, 3))
    image[:] = np.asarray((228, 233, 236), float)
    xs = np.linspace(0, 1, width)[None, :]
    shade = fbm(height, width, 1, 2, rng)
    image = _blend(image, (168, 178, 182), .45 * _smooth(np.clip((shade - .5) / .25, 0, 1)) * xs)
    dirt = streaks(height, width, 18 + rng.uniform(-5, 5), height * .3, height * .035, rng)
    detail = streaks(height, width, 22, height * .08, height * .01, rng)
    density = np.clip(.15 + .9 * xs ** .8, 0, 1)
    amount = _smooth(np.clip((dirt + .4 * detail - (1.7 - 1.9 * density)) / 1.4, 0, 1))
    image = _blend(image, (118, 128, 130), .75 * amount)
    image += rng.normal(0, 3, (height, width, 1))
    return np.clip(image, 0, 255).astype(np.uint8)
