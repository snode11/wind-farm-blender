"""Native translated shader nodes in demo, annotation and reconstruction materials."""
import json
import os
from pathlib import Path
import sys

import bpy

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'blender_frontend'), str(ROOT)]
from scripts.blender import add_nrel_b1_repair
import wfrl_blender as addon
from wfrl_blender import blade_flex_preview, blade_recon_review as review, blade_recon_surface as surface
from wfrl_blender import clearance_visual, farm_flex, manual_down_cameras, materials, repair_marks, stacked_camera_rig
from wfrl_blender.atomic_json import write_json
from wfrl_blender.blade_recon_data import ReconSequence, TexturePackage, detail_recon_path, detail_texture_path
from wfrl_blender.nrel_defects import defect_geometry

assert bpy.app.background
assert Path(addon.__file__).resolve().parent == ROOT / 'blender_frontend' / 'wfrl_blender'
output = Path(os.environ['WFRL_TEST_OUTPUT'])
output.mkdir(parents=True, exist_ok=False)


def node(material, kind='BSDF_PRINCIPLED'):
    return next(n for n in material.node_tree.nodes if n.type == kind)


def check_reconstruction(language):
    seq = ReconSequence(detail_recon_path())
    textures = TexturePackage(detail_texture_path(), seq.rotor)
    atlas = textures.data['atlas']
    textured = review._texture_material('Review.' + language, textures.images[0], atlas)
    assert node(textured).inputs['Base Color'].links[0].from_node.name == 'TexMix'

    # Use two saved samples to exercise native evidence without an atlas mix node.
    scene = bpy.data.scenes.new('Evidence.' + language)
    short = ReconSequence.from_data(dict(seq.data, frames=seq.frames[:2]))
    plain = review._material('Evidence', review.GREEN, evidence=True)
    vertices = short.geometry(0)[0][0].reshape(-1, 3)
    blade = review._mesh(scene, 'Evidence.B1', vertices, short.rotor.tpl.faces(), plain)
    review.SESSIONS[scene.as_pointer()] = dict(sequence=short, blades=[blade])
    try:
        review.bake_portable(scene)
        link = node(blade.data.materials[0]).inputs['Base Color'].links[0]
        assert link.from_node.name == 'PortableEvidence' and link.from_node.image.packed_file
    finally:
        review.SESSIONS.pop(scene.as_pointer())

    saved = bpy.data.scenes.new('Surface.' + language)
    metadata = dict(textures.manifest, atlas_shape=[atlas['H'], atlas['W']], textures=textures.manifest['files'])
    saved['surface_model_sha256'] = seq.model_sha256
    saved['surface_recon_sha256'] = seq.source_sha256
    surface._embed(saved, 'sidecar', json.dumps(metadata), saved.name)
    surface._embed(saved, 'recon', json.dumps(seq.data), saved.name)
    unknown = surface._material('Unknown')
    vertices, _ = seq.geometry(0)
    blades = []
    for index, path in enumerate(textures.images):
        image = bpy.data.images.load(str(path), check_existing=False)
        image.pack()
        material = surface._material('Packed', image)
        if index == 1:
            node(material, 'TEX_IMAGE').name = 'Atlas.001'
        blades.append(surface._mesh(saved, f'Packed.B{index+1}', vertices[index], seq.rotor,
                                    material, unknown, index))
    surface.restore(saved)
    assert surface.SESSIONS.pop(saved.as_pointer())['blades'] == blades
    return node(blades[0].data.materials[0], 'TEX_IMAGE').name


def check_language(language):
    view = bpy.context.preferences.view
    view.language = language
    view.use_translate_new_dataname = True
    assert view.language == language and view.use_translate_new_dataname
    addon.load_demo_scene()
    scene = bpy.context.scene
    active = farm_flex.ready_for(scene)
    assert active is not None and active.comparison is not None
    assert stacked_camera_rig.PREFIX in scene.objects
    assert node(bpy.data.materials['WFRL.Landscape.Gravel']).inputs['Normal'].is_linked
    assert node(active.comparison.ghost.data.materials[0]).inputs['Alpha'].default_value < 1
    assert node(repair_marks._material([])).inputs['Base Color'].is_linked
    assert node(clearance_visual.beam_material(True)).inputs['Emission Strength'].default_value == 3
    repair = node(add_nrel_b1_repair.make_material())
    assert abs(repair.inputs['Roughness'].default_value - .65) < 1e-6
    assert repair.inputs['Base Color'].links[0].from_node.type == 'VALTORGB'
    assert repair.inputs['Normal'].links[0].from_node.type == 'BUMP'
    trail = blade_flex_preview._trail_material(1, [])
    assert node(trail).inputs['Emission Strength'].default_value == 3

    tip = materials._configure_tip_material(bpy.data.materials.new('Tip.' + language))
    owner = dict(wfrl_manual_owner=language)
    label = manual_down_cameras._label_material(owner, 'B1', (1., 0., 0.))
    assert manual_down_cameras._label_material(owner, 'B1', (0., 1., 0.)) == label
    emission = node(label, 'EMISSION')
    assert tuple(emission.inputs['Color'].default_value) == (0., 1., 0., 1.)
    paint = defect_geometry._new_material('Paint', (.25, .5, .75), .5, [])
    masked = defect_geometry._mask_material(paint, [], 'Mask', [], [])
    assert node(masked).inputs['Roughness'].default_value == .5
    return dict(bsdf=node(tip).name, emission=emission.name, texture=check_reconstruction(language))


view = bpy.context.preferences.view
original = view.language, view.use_translate_new_dataname
addon.register()
try:
    names = {language: check_language(language) for language in ('zh_HANS', 'en_US')}
    for kind in names['zh_HANS']:
        assert names['zh_HANS'][kind] != names['en_US'][kind], (kind, names)
finally:
    view.language, view.use_translate_new_dataname = original
    addon.unregister()
write_json(output / 'result.json', dict(status='PASS', languages=names, blender=bpy.app.version_string))
print('TRANSLATED_NODE_NAMES_PASS')
