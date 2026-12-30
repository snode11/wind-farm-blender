"""Farm replay scene bindings, mesh ownership and handler lifecycle."""
import math

import numpy as np

from . import farm_flex as _farm
from . import performance


_PENDING_BINDINGS = []


def _validate_scene_manifest(manifest, *, overlay=None):
    """Check the metadata used to place turbines and their measurement rigs."""
    try:
        layout = np.asarray(manifest['layout_m'])
        if (layout.shape != (len(manifest['turbine_ids']), 3) or layout.dtype.kind not in 'fiu'
                or not np.isfinite(layout).all()):
            raise ValueError('Invalid farm turbine layout_m')
        if overlay is None:
            calibration = manifest['calibration']
            for key, shape in (('origin_m', (3,)), ('beam_directions', (3, 3))):
                values = np.asarray(calibration[key])
                if values.shape != shape or values.dtype.kind not in 'fiu' or not np.isfinite(values).all():
                    raise ValueError('Invalid farm calibration: ' + key)
            if np.any(np.linalg.norm(calibration['beam_directions'], axis=1) == 0):
                raise ValueError('Invalid farm calibration: zero beam direction')
    except (KeyError, TypeError) as exc:
        raise ValueError('Missing or invalid farm scene metadata: ' + str(exc)) from exc


def active_for(scene):
    """Return the runtime bound to this scene, never another window's scene."""
    if scene is None:
        return None
    try:
        active = _farm._ACTIVES.get(scene.as_pointer())
        if active is not None and active.enabled and active.scene == scene:
            # Undo can preserve a pointer value while replacing the RNA wrapper.
            active.scene.as_pointer()
            return active
    except ReferenceError:
        pass
    return None


def ready_for(scene):
    """Return the scene's runtime when its replay reader is bound, else None."""
    from . import clearance_replay
    active = _farm.active_for(scene)
    if active is not None and clearance_replay.reader_for(scene) in active.readers.values():
        return active
    return None


def is_active(scene):
    return _farm.ready_for(scene) is not None


def _raise_cleanup_errors(errors):
    if errors:
        for error in errors[1:]:
            errors[0].add_note('Farm replay cleanup also failed: ' + str(error))
        raise errors[0]


def _keep_cleanup_handler():
    import bpy
    from bpy.app.handlers import persistent
    persistent(_farm.on_load_pre)
    if _farm.on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_farm.on_load_pre)


class _MeshBindings:
    """Own one replay binding's new meshes and reversible object assignments."""
    _OWNER = 'wfrl_farm_flex_owned'

    def __init__(self):
        self.created = []
        self.replaced = []

    def own(self, mesh):
        mesh[self._OWNER] = True
        self.created.append(mesh)
        return mesh

    def replace(self, obj, mesh):
        previous = obj.data
        obj.data = mesh
        self.replaced.append((obj, previous, mesh))

    def follow(self, obj):
        """Restore a managed sampling object's shared reference on rollback."""
        for target, previous, mesh in self.replaced:
            if obj != target and obj.data == mesh:
                self.replaced.append((obj, previous, mesh))
                return

    @classmethod
    def _release(cls, mesh):
        import bpy
        try:
            if (mesh.get(cls._OWNER) and mesh.library is None and mesh.users == 0
                    and not mesh.use_fake_user and mesh.shape_keys is None):
                bpy.data.meshes.remove(mesh)
        except ReferenceError:
            pass

    def commit(self):
        for _obj, previous, _mesh in self.replaced:
            self._release(previous)
        for mesh in self.created:
            self._release(mesh)
        self.created.clear()
        self.replaced.clear()

    def rollback(self):
        errors, pending = [], []
        for obj, previous, mesh in reversed(self.replaced):
            try:
                if obj.data == mesh:
                    obj.data = previous
            except ReferenceError:
                pass
            except Exception as exc:
                errors.append(exc)
                pending.append((obj, previous, mesh))
        self.replaced[:] = reversed(pending)
        retained = []
        for mesh in self.created:
            try:
                self._release(mesh)
            except Exception as exc:
                errors.append(exc)
                retained.append(mesh)
            else:
                if any(mesh is row[2] for row in pending):
                    retained.append(mesh)
        self.created[:] = retained
        _raise_cleanup_errors(errors)


class _BindingRollback:
    """Retain failed construction resources until their scene can retry cleanup."""
    def __init__(self, scene, meshes, comparison=None):
        self.scene, self.meshes, self.comparison = scene, meshes, comparison

    def run(self):
        errors = []
        if self.comparison is not None:
            try:
                self.comparison.close()
            except Exception as exc:
                errors.append(exc)
            else:
                self.comparison = None
        try:
            self.meshes.rollback()
        except Exception as exc:
            errors.append(exc)
        if errors:
            if self not in _PENDING_BINDINGS:
                _PENDING_BINDINGS.append(self)
            try:
                _keep_cleanup_handler()
            except Exception as exc:
                errors.append(exc)
        elif self in _PENDING_BINDINGS:
            _PENDING_BINDINGS.remove(self)
        _raise_cleanup_errors(errors)


class _SceneBinding:
    def __init__(self,scene,path,*,_package=None):
        self._meshes = _farm._MeshBindings()
        self.comparison = None
        self.export_turbines = None
        self.frame_error = ''
        try:
            self._bind(scene, path, _package=_package)
            self._meshes.commit()
        except Exception as exc:
            try:
                _BindingRollback(scene, self._meshes, self.comparison).run()
            except Exception as cleanup_error:
                exc.add_note('Farm binding cleanup pending: ' + str(cleanup_error))
            raise

    def _bind(self,scene,path,*,_package=None):
        import bpy
        from .farm_flex_geometry import _station_binding
        from .turbine_geometry import DEFAULT_MODEL, MODELS, TOWER_TOP_HEIGHT_M, blade_mesh, geometry_data
        from .materials import get_material,ensure_blade_tip_markings
        from . import clearance_replay
        self._world_matrices = None
        self._update_geometry = None
        self._deformation_batches = None
        package = _farm._load_package(path) if _package is None else _package
        _farm.validate_candidate(path, package)
        _validate_scene_manifest(package.manifest, overlay=package.overlay)
        self.manifest,self.times,self.transforms,self.poses,self.readers=package.playback
        result_path = package.result_path
        path, overlay = package.source_path, package.overlay
        self.tower_motion = package.tower_motion
        self.reference = package.reference
        self.towers = []
        self.fittings = []
        from .deflection import ComparisonView
        comparison_data = package.comparison
        verified_source = package.verified_source
        self.telemetry = _farm._read_telemetry(path, self.manifest, self.times, self.readers,
                                         _source=verified_source)
        from .imbalance import load_for_source
        self.imbalance, self.imbalance_error, self.imbalance_plots = None, '', {}
        try:
            self.imbalance = load_for_source(path, _source=verified_source)
        except (OSError, ValueError) as error:
            self.imbalance_error = str(error)
        self.scene=scene
        self.blades=[]
        self.groups={}
        self.cache={}
        self.enabled=True
        self.reference_matrices = {}
        self.visible_turbines=set(range(len(self.readers)))
        for tid in self.readers:
            scene.objects[f'WFRL.Turbine.{tid}.YawRoot'].rotation_euler=(0,0,0)
            scene.objects[f'WFRL.Turbine.{tid}.YawRoot'].location = (0, 0, TOWER_TOP_HEIGHT_M)
            scene.objects[f'WFRL.Turbine.{tid}.Rotor'].rotation_euler.x=0
            for b in (1,2,3):scene.objects[f'WFRL.Turbine.{tid}.Blade{b}'].rotation_euler.z=0
        phase_started = performance.begin()
        _farm._update_scene_transforms(scene)
        performance.end("flex.depsgraph_update", phase_started)
        self.model = scene.get('wfrl_blade_model', DEFAULT_MODEL)
        if self.model not in MODELS:
            self.model = DEFAULT_MODEL
        model_geometry = geometry_data(self.model)
        # Retain the same 19-station loft, with fewer presentation samples.
        # Physical transforms, amplitude and the stable tip apex are unchanged.
        vertices,faces=blade_mesh(subdiv=4,ring_points=48,model=self.model)
        # Preserve the cosmetic apex at -1 for existing coloured trails. The
        # extra loose vertex follows exactly the same deformation as the mesh.
        if comparison_data is not None:
            vertices = list(vertices)
            apex = len(vertices) - 1
            vertices.insert(apex, (0., 0., comparison_data['scalars']['TipRad']))
            faces = [tuple(v + 1 if v == apex else v for v in face) for face in faces]
        if self.reference is not None:
            from .prebend import bend_vertices
            vertices = bend_vertices(vertices, self.reference).tolist()
        display_mesh=self._meshes.own(bpy.data.meshes.new('WFRL.FarmFlex.SourceLoft'))
        display_mesh.from_pydata(vertices,[],faces)
        display_mesh.materials.append(get_material('blade'))
        for polygon in display_mesh.polygons:polygon.use_smooth=True
        display_mesh.update()
        for turbine,tid in enumerate(self.readers):
            offset=np.array(self.manifest['layout_m'][turbine])
            for b in (1,2,3):
                obj=scene.objects[f'WFRL.Turbine.{tid}.Blade{b}']
                self._meshes.replace(obj, self._meshes.own(display_mesh.copy()))
                ensure_blade_tip_markings([obj])
                # The source loft already has smooth normals. Avoid rebuilding
                # a 12 mm cosmetic bevel on nine moving meshes every frame.
                for modifier in obj.modifiers:
                    if modifier.type=='BEVEL':
                        modifier.show_viewport=False
                        modifier.show_render=False
                rest=np.empty(len(obj.data.vertices)*3,np.float32)
                obj.data.vertices.foreach_get('co',rest)
                rest=rest.reshape(-1,3).copy()
                matrix=np.array(obj.matrix_world)
                self.reference_matrices[obj.name] = matrix.copy()
                world=(rest@matrix[:3,:3].T+matrix[:3,3]-offset).astype(np.float32)
                index, weight = _station_binding(rest[:, 2], model_geometry)
                self.blades.append((obj,rest,world,index,weight.astype(np.float32),turbine,b-1,offset))
                self.groups[obj.name]=[(s,np.flatnonzero(index==s).copy()) for s in np.unique(index)]
                _farm._readonly_arrays((self.blades[-1][1:], self.groups[obj.name]))
        if self.tower_motion is not None:
            from .turbine_geometry import tower_mesh
            tower_vertices, tower_faces = tower_mesh()
            heights = self.tower_motion['heights']
            rest = np.asarray(tower_vertices, dtype=np.float32)
            index = np.clip(np.searchsorted(heights,rest[:,2],side='right')-1,0,len(heights)-2)
            weight = ((rest[:,2]-heights[index])/(heights[index+1]-heights[index]))[:,None].copy()
            for k,tid in enumerate(self.readers):
                prefix = f'WFRL.Turbine.{tid}'
                obj = scene.objects[prefix+'.Tower']
                # Rebuild from rest geometry so save/reload never compounds bending.
                mesh = self._meshes.own(bpy.data.meshes.new(prefix+'.FlexibleTower'))
                mesh.from_pydata(tower_vertices,[],tower_faces)
                mesh.materials.append(get_material('tower'))
                for polygon in mesh.polygons: polygon.use_smooth=True
                self._meshes.replace(obj, mesh)
                self.towers.append((obj,rest.copy(),index,weight,k))
                _farm._readonly_arrays(self.towers[-1][1:])
                # Primitive collars store height in object.location; decorative
                # rings store it in their vertices. Apply the same support
                # transform without adding the baked height a second time.
                for suffix, z, origin_z in (('.YawBearing', TOWER_TOP_HEIGHT_M, TOWER_TOP_HEIGHT_M),
                                            ('.TowerCollar87', 87.52, 87.52),
                                            ('.TowerCollar0', .28, .28),
                                            ('.YawSeal', TOWER_TOP_HEIGHT_M, 0.),
                                            ('.TowerWeld28', 28., 0.),
                                            ('.TowerWeld56', 56., 0.)):
                    fitting=scene.objects.get(prefix+suffix)
                    if fitting:
                        if suffix == '.YawSeal':
                            from .mechanical_details import recess_yaw_seal
                            recess_yaw_seal(fitting, TOWER_TOP_HEIGHT_M)
                        fitting.rotation_euler=(0,0,0)
                        rest_location=np.array([0.,0.,origin_z])
                        fitting.location=rest_location
                        self.fittings.append((fitting,k,z,rest_location))
        scene['wfrl_scene_kind']='clearance_replay'
        scene['wfrl_clearance_turbine']='T1'
        scene['wfrl_clearance_demo']='near_tower'
        scene['wfrl_clearance_timebase_fps']=60.
        scene['wfrl_clearance_status']='REVIEW_ONLY'
        scene['wfrl_flex_provisional']=True
        scene['wfrl_flex_active']=True
        scene['wfrl_flex_provenance']='三机 FAST.Farm · MAPPO 偏航 · 保守转速目标/变桨 · 随机阵风'
        if self.tower_motion is not None:
            scene['wfrl_flex_provenance'] += ' · 真实塔架柔性'
        if self.reference is not None:
            scene['wfrl_flex_provenance'] = self.manifest['provenance_label']
        scene['wfrl_tip_reference_note']=scene['wfrl_flex_provenance']
        scene['wfrl_farm_flex_path']=str(result_path)
        scene['wfrl_farm_manifest_sha256']=package.result_manifest_sha256
        from .clearance_visual import ensure_radar
        if overlay is not None:
            config = overlay['config']
            directions = [(-math.sin(math.radians(a)), 0., -math.cos(math.radians(a)))
                          for a in config['angles_deg']]
            origins = [[o[0], o[1], o[2] - TOWER_TOP_HEIGHT_M]
                       for o in config['origins_m']]
            for tid in self.readers:
                ensure_radar(scene, tid, origins[0], directions, beam_origins=origins)
        else:
            calibration = self.manifest['calibration']
            origin = list(calibration['origin_m'])
            origin[2] -= TOWER_TOP_HEIGHT_M
            for tid in self.readers:
                ensure_radar(scene, tid, origin, calibration['beam_directions'])
        scene.render.fps=60
        scene.render.fps_base=1
        scene.frame_start=1
        scene.frame_end=1+round((self.times[-1]-self.times[0])*60)
        scene.sync_mode='FRAME_DROP'
        scene.use_preview_range=False
        self.last_telemetry_frame=None
        scene['wfrl_fidelity']='FAST.Farm / REVIEW_ONLY'
        scene['wfrl_backend']='OpenFAST interface probe' if self.manifest.get('interface_only') else 'MAPPO recorded results'
        for key in ('wfrl_power_mw', 'wfrl_demo_phase', 'wfrl_demo_time_s'):
            if key in scene: del scene[key]
        scene['wfrl_power_available']=False
        clearance_replay._READERS[scene.as_pointer()]=self.readers['T1']
        if comparison_data is not None:
            self.comparison = ComparisonView(self, comparison_data, vertices, faces)
        from . import split_turbine_context
        split_turbine_context.rebind_meshes(scene, self._meshes)
        # Rebuild cosmetic anchors only after structural bindings succeed,
        # while the replacement loft is still at rest. Earlier binding failures
        # must leave the original attachment and sampling mesh intact.
        from . import repair_marks
        try:
            repair_marks.ensure(scene, force=True)
        finally:
            blade = scene.objects.get(repair_marks.TARGET_NAME)
            if blade is not None:
                for obj in scene.objects:
                    if obj.type == 'MESH' and repair_marks._owned(obj, blade):
                        self._meshes.follow(obj)


def update(scene,depsgraph=None):
    active = _farm.active_for(scene)
    if active is not None and not active.frame_error:
        active.update(scene)


def detach(scene=None, *, restore=True):
    """Release handlers and mesh references before scene destruction or unload."""
    import bpy
    from . import split_turbine_context
    from . import clearance_replay
    if scene is None:
        entries = list(_farm._ACTIVES.items())
    else:
        try:
            key = scene.as_pointer()
            entries = [(key, _farm._ACTIVES[key])] if key in _farm._ACTIVES else []
        except ReferenceError:
            entries = [(key, active) for key, active in _farm._ACTIVES.items()
                       if active.scene is scene]
    actives = [active for _key, active in entries]
    for key, active in entries:
        clearance_replay._READERS.pop(key, None)
        active.enabled = False
    errors = []
    try:
        split_turbine_context.clear_runtime(scene)
    except Exception as exc:
        errors.append(exc)
    from .nrel_defects import editor
    try:
        editor.detach(scene, restore=restore)
    except Exception as exc:
        errors.append(exc)
    # End camera drafts before invalidating their replay and parent references.
    import sys
    custom = sys.modules.get(__package__ + '.panels.custom_cameras')
    if custom is not None and (scene is None or
            getattr(getattr(custom, '_ACTIVE', None), 'scene', None) == scene):
        try:
            custom.cancel_on_load()
        except Exception as exc:
            errors.append(exc)
    for pending in list(_PENDING_BINDINGS):
        if scene is None or pending.scene == scene:
            try:
                pending.run()
            except Exception as exc:
                errors.append(exc)
    for key, active in entries:
        before = len(errors)
        if active.comparison is not None:
            try:
                active.comparison.close()
            except Exception as exc:
                errors.append(exc)
        if restore:
            for obj, rest, *_ in active.blades:
                try:
                    obj.data.vertices.foreach_set('co', rest.ravel())
                    obj.data.update()
                except ReferenceError:
                    pass
                except Exception as exc:
                    errors.append(exc)
        try:
            active.scene['wfrl_flex_active'] = False
        except ReferenceError:
            pass
        except Exception as exc:
            errors.append(exc)
        if restore:
            try:
                active.restore_support()
            except Exception as exc:
                errors.append(exc)
        active.cache.clear()
        active._world_matrices = None
        active._update_geometry = None
        active._deformation_batches = None
        # A failed cleanup retains a disabled owner so detach can retry it.
        if len(errors) == before and _farm._ACTIVES.get(key) is active:
            _farm._ACTIVES.pop(key)
    if _farm._ACTIVE in actives:
        _farm._ACTIVE = next((active for active in _farm._ACTIVES.values() if active.enabled), None)
    if not any(active.enabled for active in _farm._ACTIVES.values()):
        if _farm.update in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.remove(_farm.update)
        if _farm._ACTIVES or _PENDING_BINDINGS:
            try:
                _keep_cleanup_handler()
            except Exception as exc:
                errors.append(exc)
        elif _farm.on_load_pre in bpy.app.handlers.load_pre:
            bpy.app.handlers.load_pre.remove(_farm.on_load_pre)
    _raise_cleanup_errors(errors)


def on_load_pre(_unused):
    # Detach removes this handler; clear trails here before handler-list mutation
    # can skip the following load_pre callback.
    from . import tip_tracking
    errors = []
    for cleanup in (_farm.clear_package_cache, lambda: tip_tracking.on_load_pre(_unused),
                    lambda: _farm.detach(restore=False)):
        try:
            cleanup()
        except Exception as exc:
            errors.append(exc)
    _raise_cleanup_errors(errors)


def attach(scene,path,*,_package=None):
    import bpy
    from . import blade_root_display, tip_tracking
    replacing = False
    retained = _farm._MeshBindings()
    handler_state = []
    try:
        # Validate before releasing the old scene runtime. In particular a
        # FULL_COPY scene contains renamed objects and must not detach an
        # already-restored scene when those required bindings are absent.
        package = _farm._load_package(path) if _package is None else _package
        if _package is not None:
            _farm.validate_candidate(path, package)
        manifest = package.manifest
        if isinstance(package, _farm._LoadedPackage):
            _validate_scene_manifest(manifest, overlay=package.overlay)
        required = [f'WFRL.Turbine.{tid}.{suffix}'
                    for tid in manifest['turbine_ids']
                    for suffix in ('YawRoot', 'Rotor', 'Tower', 'Blade1', 'Blade2', 'Blade3')]
        missing = [name for name in required if scene.objects.get(name) is None]
        if missing:
            raise ValueError('Scene lacks required FarmFlex objects: ' + ', '.join(missing))
        # Linked scenes share the same object transforms/meshes; two separate
        # timeline clocks cannot safely drive them. Keep the first owner ready.
        for other in list(_farm._ACTIVES.values()):
            try:
                other.scene.as_pointer()
            except ReferenceError:
                _farm.detach(other.scene, restore=False)
                continue
            if other.scene != scene and any(obj in scene.objects.values() for obj, *_ in other.blades):
                raise ValueError('FarmFlex objects are already driven by scene: ' + other.scene.name)
        # The blades follow this scene's shape, so its shared root fittings must match it.
        blade_root_display.require_own_shape(scene)
        previous = _farm.active_for(scene)
        if previous is not None:
            # Restoring the outgoing pose must not write into externally shared
            # or deliberately retained meshes. The private copies belong to this
            # replacement and can be released after binding or rolled back.
            for obj, *_ in (*previous.blades, *previous.towers):
                mesh = obj.data
                if mesh.users > 1 or mesh.use_fake_user or mesh.shape_keys is not None or mesh.library:
                    private = retained.own(mesh.copy())
                    private.use_fake_user = False
                    retained.replace(obj, private)
                    if private.shape_keys is not None:
                        obj.shape_key_clear()
        replacing = True
        _farm.detach(scene, restore=True)
        from . import charts
        charts.clear(scene=scene)
        active=_farm.FarmFlex(scene,path,_package=package)
        _farm._ACTIVES[scene.as_pointer()] = active
        _farm._ACTIVE = active
        from .nrel_defects import editor
        for handlers, callbacks in (
                (bpy.app.handlers.frame_change_post, (_farm.update, tip_tracking.update, editor.frame_changed)),
                (bpy.app.handlers.load_pre, (_farm.on_load_pre, tip_tracking.on_load_pre))):
            handler_state.append((handlers, callbacks,
                                  [(i, fn) for i, fn in enumerate(handlers) if fn in callbacks]))
        # Tip sampling must follow mesh deformation at the same simulation time.
        if _farm.update in bpy.app.handlers.frame_change_post:bpy.app.handlers.frame_change_post.remove(_farm.update)
        if tip_tracking.update in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.remove(tip_tracking.update)
        bpy.app.handlers.frame_change_post.append(_farm.update)
        from bpy.app.handlers import persistent
        persistent(_farm.on_load_pre)
        if _farm.on_load_pre not in bpy.app.handlers.load_pre:
            bpy.app.handlers.load_pre.append(_farm.on_load_pre)
        tip_tracking.register()
        editor.restore_saved(scene)
        # Freeze editor drafts after the replay handler has sampled the new frame.
        if editor.frame_changed in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.remove(editor.frame_changed)
        bpy.app.handlers.frame_change_post.append(editor.frame_changed)
        scene.frame_set(1)
        if active.frame_error or _farm.ready_for(scene) is not active:
            raise ValueError('Replay initial frame unavailable: ' +
                             (active.frame_error or 'reader or runtime is no longer bound'))
        retained.commit()
    except Exception as exc:
        from . import clearance_replay
        errors = []
        try:
            _BindingRollback(scene, retained).run()
        except Exception as cleanup_error:
            errors.append(cleanup_error)
        if replacing:
            try:
                _farm.detach(scene, restore=False)
            except Exception as cleanup_error:
                errors.append(cleanup_error)
        for handlers, callbacks, positions in handler_state:
            try:
                for callback in callbacks:
                    if callback in handlers:
                        handlers.remove(callback)
                for index, callback in positions:
                    if callback in (_farm.update, _farm.on_load_pre) and not any(
                            active.enabled for active in _farm._ACTIVES.values()):
                        continue
                    handlers.insert(index, callback)
            except Exception as cleanup_error:
                errors.append(cleanup_error)
        if _farm._ACTIVES or _PENDING_BINDINGS:
            try:
                _keep_cleanup_handler()
            except Exception as cleanup_error:
                errors.append(cleanup_error)
        if replacing or _farm.active_for(scene) is None:
            try:
                scene['wfrl_flex_active'] = False
                scene['wfrl_flex_frame_valid'] = False
                clearance_replay.clear(scene,'三机形变包未就绪：' + str(exc))
            except Exception as cleanup_error:
                errors.append(cleanup_error)
        message = '形变包加载失败：' + str(exc)
        for cleanup_error in errors:
            exc.add_note('Farm binding cleanup pending: ' + str(cleanup_error))
            message += '; 清理待确认：' + str(cleanup_error)
        try:
            scene['wfrl_home_load_error'] = message
        except ReferenceError:
            pass
        raise
    scene.pop('wfrl_home_load_error', None)
    return active
