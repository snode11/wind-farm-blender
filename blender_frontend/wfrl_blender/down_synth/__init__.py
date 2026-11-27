"""T1 Down synthetic footage: a 2D image-space blade sweep below a fixed tower.

The scene is not tied to turbine geometry, camera mounting or physics. Blade
outlines come from traced T1 Down reference frames at six deflection levels;
``shapes`` interpolates between them, ``plan`` schedules the passes, ``textures``
generates ground and tower images, ``scene`` builds and updates the Blender
scene, ``export`` renders it and ``ui`` provides the sidebar.

Only ``register``/``unregister`` touch ``bpy``; the pure modules import without it.
"""


def register():
    from . import ui
    ui.register()


def unregister():
    from . import ui
    ui.unregister()
