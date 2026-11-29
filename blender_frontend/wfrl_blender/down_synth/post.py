"""Scene-linear camera processing in the Blender compositor."""
import math


DROP_OPTICS = 'Lens optics'
DROP_RIM = 'Lens rim'
REFERENCE_WIDTH = 2688
GREY = .18
# EEVEE's narrow default reconstruction footprint integrates the 16 geometry AA samples.
AA_FILTER_PX = 1.5
# Blender's separable Gaussian is truncated at roughly three standard deviations.
GAUSSIAN_RADIUS_PER_PX = .845


def new_tree(groups, name, tree_type='CompositorNodeTree'):
    """The compositor and projected lens field belong to one scene; release unused camera graphs on rebuild."""
    tag = 'wfrl_down_synth_camera_post'
    for tree in list(groups):
        if tree.get(tag) and tree.users == 0 and tree.library is None and not tree.use_fake_user:
            groups.remove(tree)
    tree = groups.new(name, tree_type)
    tree[tag] = True
    return tree


def sensor_variance(noise, read_noise):
    """Shot coefficient and read variance for a total relative RMS at 18% grey."""
    total = GREY * noise
    read = min(read_noise, total)
    return (total * total - read * read) / GREY, read * read


def _vector(n, operation, a, b):
    node = n.node('ShaderNodeVectorMath', operation=operation)
    n.link(a, node.inputs[0])
    socket = node.inputs['Scale'] if operation == 'SCALE' else node.inputs[1]
    if isinstance(b, (tuple, float)):
        socket.default_value = b
    else:
        n.link(b, socket)
    return node.outputs['Value' if operation == 'DOT_PRODUCT' else 'Vector']


def _lens_drops(n, layers, image, frame_unit):
    optics = n.node('ShaderNodeSeparateXYZ')
    n.link(layers.outputs[DROP_OPTICS], optics.inputs[0])
    coverage = optics.outputs['Z']
    # The signed offsets are premultiplied by coverage. Both image axes are in frame heights.
    displacement = n.node('ShaderNodeCombineXYZ')
    for axis, scale in (('X', .005), ('Y', .0055)):
        signed = n.math('SUBTRACT', n.math('MULTIPLY', 2., optics.outputs[axis]), coverage)
        n.link(n.math('MULTIPLY', signed, n.math('MULTIPLY', scale, frame_unit)), displacement.inputs[axis])
    blur = n.node('CompositorNodeBlur', 'Drop defocus')
    n.link(image, blur.inputs['Image'])
    n.link(n.math('MULTIPLY', frame_unit, .013), blur.inputs['Size'])
    refract = n.node('CompositorNodeDisplace', 'Drop refraction')
    refract.inputs['Extension X'].default_value = refract.inputs['Extension Y'].default_value = 'Extend'
    n.link(blur.outputs['Image'], refract.inputs['Image'])
    n.link(displacement.outputs[0], refract.inputs['Displacement'])
    rim = n.node('ShaderNodeSeparateXYZ')
    n.link(layers.outputs[DROP_RIM], rim.inputs[0])
    # The rim replaces the corresponding share of refracted light; red stores its premultiplied radiance.
    clear = _vector(n, 'SCALE', image, n.math('SUBTRACT', 1., coverage))
    wet = _vector(n, 'SCALE', refract.outputs[0], n.math('SUBTRACT', coverage, rim.outputs['Y']))
    return _vector(n, 'ADD', _vector(n, 'ADD', clear, wet), rim.outputs['X'])


def _vignette(n, image, coords, size, aspect):
    # Match the sensor aperture's 0.01 frame-height margin and the camera's vertical crop.
    crop = n.math('DIVIDE', size['Y'], size['X'])
    uv = n.node('ShaderNodeSeparateXYZ')
    n.link(coords.outputs['Normalized'], uv.inputs[0])
    dx = n.math('MULTIPLY', n.math('SUBTRACT', uv.outputs['X'], .5), 1.77 * aspect / (aspect + .02))
    dy = n.math('MULTIPLY', n.math('SUBTRACT', uv.outputs['Y'], .5), n.math('MULTIPLY', crop, aspect / 1.02))
    radius = n.math('SQRT', n.math('ADD', n.math('MULTIPLY', dx, dx), n.math('MULTIPLY', dy, dy)))
    falloff = n.math('DIVIDE', n.math('MAXIMUM', n.math('SUBTRACT', radius, .35), 0.0), .75)
    amount = n.math('MULTIPLY', n.math('MULTIPLY', falloff, falloff), n.value('Vignette', 0), clamp=True)
    return _vector(n, 'SCALE', image, n.math('SUBTRACT', 1.0, amount))


def _grade(n, image):
    luma = _vector(n, 'DOT_PRODUCT', image, (.2126, .7152, .0722))
    chroma = _vector(n, 'SUBTRACT', image, luma)
    saturated = _vector(n, 'ADD', _vector(n, 'SCALE', chroma, n.value('Saturation', 1)), luma)
    pivot = (GREY,) * 3
    centered = _vector(n, 'SUBTRACT', saturated, pivot)
    contrast = _vector(n, 'ADD', _vector(n, 'SCALE', centered, n.value('Contrast slope', 1)), pivot)
    tint = n.node('CompositorNodeRGB', 'Tint')
    tint.outputs[0].default_value = (1, 1, 1, 1)
    return _vector(n, 'MULTIPLY', contrast, tint.outputs[0])


def _sensor(n, image, coords):
    # A common unit-variance sample preserves monochrome infrared. Each channel uses its own signal level.
    random = n.node('ShaderNodeTexWhiteNoise', 'Sensor white noise', noise_dimensions='4D')
    address = n.node('ShaderNodeVectorMath', 'Sensor sequence', operation='ADD')
    n.link(coords.outputs['Pixel'], address.inputs[0])
    n.link(address.outputs[0], random.inputs['Vector'])
    n.link(n.value('Exposure time', 0), random.inputs['W'])
    draws = n.node('ShaderNodeSeparateXYZ')
    n.link(random.outputs['Color'], draws.inputs[0])
    # Two independent uniforms give a symmetric triangular variate with finite tails and variance 1.
    sample = n.math('MULTIPLY', n.math('SUBTRACT', draws.outputs['X'], draws.outputs['Y']), math.sqrt(6))
    signal = _vector(n, 'MAXIMUM', image, (0, 0, 0))
    shot = _vector(n, 'SCALE', signal, n.value('Shot coefficient', 0))
    variance = _vector(n, 'ADD', shot, n.value('Read variance', 0))
    channels = n.node('ShaderNodeSeparateXYZ')
    n.link(variance, channels.inputs[0])
    deviation = n.node('ShaderNodeCombineXYZ')
    for src, dest in zip(channels.outputs, deviation.inputs):
        n.link(n.math('SQRT', src), dest)
    return _vector(n, 'ADD', image, _vector(n, 'SCALE', deviation.outputs[0], sample))


def _osd(n, background, frame_width, aspect, stamp, label, ink):
    # Text is rasterized at the compositing resolution, anchored to the camera layout in frame heights.
    unit = n.math('DIVIDE', frame_width, aspect)
    for item, name in ((stamp, 'Stamp'), (label, 'Label')):
        text = n.node('CompositorNodeStringToImage', name)
        text.inputs['Font'].default_value = item.data.font
        text.inputs['Wrap'].default_value = False
        text.inputs['Horizontal Alignment'].default_value = item.data.align_x.title()
        text.inputs['Vertical Alignment'].default_value = 'Top Baseline'
        n.link(n.math('MULTIPLY', unit, item.data.size), text.inputs['Size'])
        position = n.node('CompositorNodeTranslate')
        # The font rasterizer already supplies subpixel coverage at the destination pixel size.
        position.inputs['Interpolation'].default_value = 'Nearest'
        n.link(text.outputs['Image'], position.inputs['Image'])
        n.link(n.math('MULTIPLY', unit, item.location.x), position.inputs['X'])
        n.link(n.math('MULTIPLY', unit, item.location.y), position.inputs['Y'])
        # The background determines the output domain even when the coverage mask is a small text tile.
        overlay = n.node('CompositorNodeAlphaOver', name + ' overlay')
        n.link(background, overlay.inputs['Background'])
        overlay.inputs['Foreground'].default_value = ink
        n.link(position.outputs['Image'], overlay.inputs['Factor'])
        background = overlay.outputs[0]
    return background


def _arrange(tree):
    columns, rows = {}, {}

    def column(node):
        if node not in columns:
            sources = (link.from_node for socket in node.inputs for link in socket.links)
            columns[node] = 1 + max((column(source) for source in sources), default=-1)
        return columns[node]

    for node in tree.nodes:
        x = column(node)
        row = rows.get(x, 0)
        node.location = (220 * x, -270 * row)
        rows[x] = row + 1


def build(scene, n, aspect, stamp, label, ink):
    tree = n.tree
    tree.interface.new_socket('Image', in_out='OUTPUT', socket_type='NodeSocketColor')
    layers = n.node('CompositorNodeRLayers')
    layers.scene, layers.layer = scene, scene.view_layers[0].name
    image = layers.outputs['Image']
    coords = n.node('CompositorNodeImageCoordinates')
    n.link(image, coords.inputs['Image'])
    info = n.node('CompositorNodeImageInfo')
    n.link(image, info.inputs['Image'])
    size = n.node('ShaderNodeSeparateXYZ')
    n.link(info.outputs['Dimensions'], size.inputs[0])
    frame_width = size.outputs['X']
    radius = n.math('MULTIPLY', frame_width, n.value('Relative blur radius', 0))
    blur = n.node('CompositorNodeBlur', 'Optical Gaussian')
    n.link(_lens_drops(n, layers, image, n.math('DIVIDE', frame_width, aspect)), blur.inputs['Image'])
    n.link(radius, blur.inputs['Size'])
    vignetted = _vignette(n, blur.outputs['Image'], coords, size.outputs, aspect)
    noisy = _sensor(n, _grade(n, vignetted), coords)
    output = _osd(n, noisy, frame_width, aspect, stamp, label, ink)
    n.link(output, n.node('NodeGroupOutput').inputs['Image'])
    _arrange(tree)
    scene.compositing_node_group = tree
    scene.render.use_compositing = True
    scene.render.compositor_precision = 'FULL'


def configure(scene, settings=None):
    if settings is None:
        settings = scene.wfrl_synth
    nodes = scene.compositing_node_group.nodes
    k, variance = sensor_variance(settings.noise, settings.read_noise)
    for name, value in (('Relative blur radius', settings.blur_px * GAUSSIAN_RADIUS_PER_PX / REFERENCE_WIDTH),
                        ('Vignette', settings.vignette), ('Saturation', settings.saturation),
                        ('Contrast slope', 1 + settings.contrast), ('Shot coefficient', k), ('Read variance', variance)):
        socket = nodes[name].outputs[0]
        if not math.isclose(socket.default_value, value, rel_tol=1e-7):
            socket.default_value = value
    tint = nodes['Tint'].outputs[0]
    if any(a != b for a, b in zip(tint.default_value, settings.tint)):
        tint.default_value = (*settings.tint, 1.0)


def set_overlay(scene, seed, stamp, label):
    nodes = scene.compositing_node_group.nodes
    clock = nodes['Exposure time'].outputs[0]
    if not math.isclose(clock.default_value, seed, rel_tol=1e-7):
        clock.default_value = seed
    for key, body in (('Stamp', stamp), ('Label', label)):
        string = nodes[key].inputs['String']
        if string.default_value != body:
            string.default_value = body
