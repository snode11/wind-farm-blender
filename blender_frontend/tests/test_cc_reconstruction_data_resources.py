"""Saved reconstruction validation and import-resource ownership contracts."""
import hashlib
import json
from types import SimpleNamespace as NS

import pytest

from blender_frontend.tests.test_cc_reconstruction_lifecycle import runtime, Scene
from blender_frontend.tests.test_blade_recon_data import sample_data, uniform_sample_data
from wfrl_blender.blade_recon_data import MODEL_SHA256, ReconSequence


@pytest.mark.parametrize('companion', ['truth', 'cameras'])
@pytest.mark.parametrize('explicit', [False, True])
def test_present_null_companion_is_not_missing_data(tmp_path, companion, explicit):
    path = tmp_path / 'recon.json'
    path.write_text(json.dumps(sample_data()), encoding='utf-8')
    sidecar = path.with_name(companion + '.json')
    sidecar.write_text('null', encoding='utf-8')
    with pytest.raises(ValueError, match=companion):
        ReconSequence(path, **({companion + '_path': sidecar} if explicit else {}))


class Block(dict):
    def __init__(self, **attrs):
        super().__init__()
        self.use_fake_user = False
        self.users = 0
        self.__dict__.update(attrs)

    def as_pointer(self):
        return id(self)

    __hash__ = object.__hash__


@pytest.fixture
def import_scene(runtime):
    scene = Scene('blade_recon')
    scene.name = 'Review'
    scene.collection = NS(children_recursive=[], as_pointer=lambda: id(scene) + 1)
    scene.camera = scene.world = None
    original = NS(name='Original')
    window = NS(scene=original)
    context = NS(scene=original, window=window, screen=None)
    texts, removed_scenes = [], []
    failures = set()

    def new_text(name):
        def write(raw):
            raise RuntimeError('text write failed')
        text = Block(name=name, write=write)
        texts.append(text)
        return text

    def remove_text(text):
        if 'text_remove' in failures:
            raise RuntimeError('text removal failed')
        texts.remove(text)

    def remove_scene(target):
        if 'scene_remove' in failures:
            raise RuntimeError('scene removal failed')
        removed_scenes.append(target)

    class Scenes(list):
        def new(self, name):
            return scene

        def remove(self, target):
            remove_scene(target)

    runtime.bpy.data.scenes = Scenes([scene])
    runtime.bpy.data.texts = NS(new=new_text, remove=remove_text,
        get=lambda name: next((text for text in texts if text.name == name), None))
    runtime.bpy.data.materials = []
    runtime.bpy.data.images = []
    return NS(scene=scene, context=context, texts=texts, removed=removed_scenes, failures=failures)


def test_review_failed_import_reclaims_unlinked_text(runtime, import_scene, tmp_path):
    review = runtime.load('blade_recon_review')
    path = tmp_path / 'recon.json'
    path.write_text(json.dumps(uniform_sample_data()), encoding='utf-8')
    with pytest.raises(RuntimeError, match='text write failed'):
        review.load(import_scene.context, path)
    assert not import_scene.texts
    assert import_scene.removed == [import_scene.scene]
    assert import_scene.context.window.scene is import_scene.context.scene


@pytest.mark.parametrize('failure', ['text_remove', 'scene_remove'])
def test_review_import_cleanup_failure_keeps_original_error_and_retries(runtime, import_scene, tmp_path, failure):
    review = runtime.load('blade_recon_review')
    path = tmp_path / 'recon.json'
    path.write_text(json.dumps(uniform_sample_data()), encoding='utf-8')
    import_scene.failures.add(failure)
    with pytest.raises(RuntimeError, match='text write failed') as caught:
        review.load(import_scene.context, path)
    assert caught.value.__notes__
    assert review._PENDING_IMPORTS
    import_scene.failures.clear()
    review._retry_pending()
    assert not review._PENDING_IMPORTS and not import_scene.texts
    assert import_scene.removed == [import_scene.scene]


def test_review_remove_preserves_external_scene_object_and_unrelated_material(runtime, import_scene):
    review = runtime.load('blade_recon_review')
    scene = import_scene.scene
    mesh = Block(users=1, shape_keys=None, materials=[])
    obj = Block(data=mesh, users_scene=[scene, object()])
    obj['blade_recon_owned'] = True
    scene.objects.append(obj)
    removed = []
    runtime.bpy.data.objects = NS(remove=lambda obj, **kwargs: removed.append(obj))
    runtime.bpy.types.Mesh = type(mesh)
    unrelated = Block()
    unrelated['blade_recon_owned'] = True
    runtime.bpy.data.materials = [unrelated]
    review.remove(scene)
    assert removed == []
    assert runtime.bpy.data.materials == [unrelated]


def surface_files(tmp_path, data):
    raw = json.dumps(data).encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    recon = tmp_path / 'selected.json'
    recon.write_bytes(raw)
    metadata = dict(model_sha256=MODEL_SHA256, recon_sha256=digest, appearance_scope='captured RGB',
                    recon=dict(path=recon.name, bytes=len(raw), sha256=digest))
    path = tmp_path / 'surface.json'
    path.write_text(json.dumps(metadata), encoding='utf-8')
    return path, metadata


def test_surface_scene_cleanup_failure_keeps_original_error_and_retries(runtime, import_scene, monkeypatch, tmp_path):
    from blade_recon import surface_io
    surface = runtime.load('blade_recon_surface')
    path, metadata = surface_files(tmp_path, uniform_sample_data())
    monkeypatch.setattr(surface_io, 'load_surface_package', lambda *args, **kwargs: dict(metadata=metadata))
    import_scene.failures.add('scene_remove')
    with pytest.raises(RuntimeError, match='text write failed') as caught:
        surface.load_surface(import_scene.context, path)
    assert caught.value.__notes__ and surface._PENDING_IMPORTS
    import_scene.failures.clear()
    surface._retry_pending()
    assert not surface._PENDING_IMPORTS and not import_scene.texts
    assert import_scene.removed == [import_scene.scene]


class Nodes(list):
    def get(self, name):
        return next((node for node in self if node.name == name), None)


@pytest.fixture
def saved_surface(runtime, monkeypatch):
    surface = runtime.load('blade_recon_surface')
    scene = Scene('blade_recon_surface')
    scene['surface_model_sha256'] = MODEL_SHA256
    scene['surface_recon_sha256'] = 'saved original source hash'
    contents = b'saved packed image bytes'
    metadata = dict(model_sha256=MODEL_SHA256, recon_sha256=scene['surface_recon_sha256'],
        atlas_shape=[3, 4], textures=[dict(sha256=hashlib.sha256(contents).hexdigest()) for _ in range(3)])
    monkeypatch.setattr(surface, '_embedded', lambda scene, key: metadata if key == 'sidecar' else uniform_sample_data())
    for blade in range(3):
        image = NS(packed_file=NS(data=contents), size=(4, 3))
        nodes = Nodes([NS(type='TEX_IMAGE', name='图像纹理', image=image)])
        obj = Block(data=NS(vertices=[None] * 32, uv_layers={'template_material_q': object()},
            materials=[NS(node_tree=NS(nodes=nodes))]))
        obj.update(surface_role='estimate', surface_blade_id=blade)
        scene.objects.append(obj)
    return NS(module=surface, scene=scene, metadata=metadata)


@pytest.mark.parametrize('fault', ['duplicate_blade', 'wrong_image', 'wrong_size', 'wrong_source_hash'])
def test_saved_surface_rejects_inconsistent_binding(saved_surface, fault):
    surface, scene = saved_surface.module, saved_surface.scene
    image = scene.objects[1].data.materials[0].node_tree.nodes[0].image
    if fault == 'duplicate_blade':
        scene.objects[1]['surface_blade_id'] = 0
    elif fault == 'wrong_image':
        image.packed_file.data = b'other texture'
    elif fault == 'wrong_size':
        image.size = (3, 4)
    else:
        scene['surface_recon_sha256'] = 'different source'
    with pytest.raises(ValueError):
        surface.restore(scene)
    assert not surface.SESSIONS


@pytest.mark.parametrize('name', ['Image Texture', '图像纹理', 'Atlas.001'])
def test_saved_surface_valid_binding_restores(saved_surface, name):
    for blade in saved_surface.scene.objects:
        blade.data.materials[0].node_tree.nodes[0].name = name
    saved_surface.module.restore(saved_surface.scene)
    assert saved_surface.scene.as_pointer() in saved_surface.module.SESSIONS


def test_embedded_surface_json_preserves_original_source_binding(saved_surface, runtime):
    surface, scene = runtime.load('blade_recon_surface'), saved_surface.scene
    texts = {}

    def new_text(name):
        text = texts[name] = Block(name=name)
        text.write = lambda raw: setattr(text, 'raw', raw)
        text.as_string = lambda: text.raw
        return text

    runtime.bpy.data.texts = NS(new=new_text, get=texts.get)
    surface._embed(scene, 'recon', json.dumps(uniform_sample_data()), 'sample')
    surface._embed(scene, 'sidecar', json.dumps(saved_surface.metadata), 'sample')
    surface.restore(scene)
    assert surface.SESSIONS[scene.as_pointer()]['sequence'].source_frames.tolist() == [2, 7]


@pytest.mark.parametrize('estimates, ghosts', [((0, 0, 2), ()), ((0, 1, 2), (0, 2))])
def test_review_restore_rejects_duplicate_or_missing_blades(runtime, monkeypatch, estimates, ghosts):
    review = runtime.load('blade_recon_review')
    scene = Scene('blade_recon')
    raw = json.dumps(uniform_sample_data())
    scene['blade_recon_sha256'] = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    scene['blade_recon_model_sha256'] = MODEL_SHA256
    embedded = {'recon': raw}
    if ghosts:
        embedded['truth'] = raw
        scene['blade_recon_truth_sha256'] = scene['blade_recon_sha256']
    monkeypatch.setattr(review, '_read_embedded', lambda scene, key: embedded.get(key))
    for role, ids in (('estimate', estimates), ('truth', ghosts)):
        for blade in ids:
            obj = Block(data=NS(vertices=[None] * 32))
            obj.update(blade_recon_role=role, blade_recon_blade=blade)
            scene.objects.append(obj)
    with pytest.raises(ValueError, match='叶片'):
        review._restore(scene)
    assert not review.SESSIONS


@pytest.mark.parametrize('viewer', ['review', 'surface'])
def test_gapped_times_stop_import_before_scene_or_image_allocation(runtime, monkeypatch, tmp_path, viewer):
    from blade_recon import surface_io
    runtime.bpy.data.scenes = NS(new=lambda *args: pytest.fail('allocated a scene'))
    monkeypatch.setattr(surface_io, 'load_surface_package',
                        lambda *args, **kwargs: pytest.fail('started image validation'))
    path, _ = surface_files(tmp_path, sample_data())
    module = runtime.load('blade_recon_' + viewer)
    with pytest.raises(ValueError, match='uniform sample times'):
        if viewer == 'review':
            module.load(None, path.with_name('selected.json'))
        else:
            module.load_surface(None, path)
    assert not module.SESSIONS


@pytest.mark.parametrize('viewer', ['review', 'surface'])
def test_gapped_times_stop_embedded_restore(runtime, monkeypatch, viewer):
    module = runtime.load('blade_recon_' + viewer)
    data = sample_data()
    raw = json.dumps(data)
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    if viewer == 'review':
        scene = Scene('blade_recon')
        scene.update(blade_recon_sha256=digest, blade_recon_model_sha256=MODEL_SHA256)
        monkeypatch.setattr(module, '_read_embedded', lambda scene, key: raw if key == 'recon' else None)
        restore = module._restore
    else:
        scene = Scene('blade_recon_surface')
        scene.update(surface_recon_sha256=digest, surface_model_sha256=MODEL_SHA256)
        metadata = dict(model_sha256=MODEL_SHA256, recon_sha256=digest)
        monkeypatch.setattr(module, '_embedded', lambda scene, key: data if key == 'recon' else metadata)
        restore = module.restore
    with pytest.raises(ValueError, match='uniform sample times'):
        restore(scene)
    assert not module.SESSIONS
