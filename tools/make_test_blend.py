"""Writes a tiny Blender test scene: a cube turning over 4 frames, Cycles on the CPU,
8 samples, 160x90 PNG. Used by the tests and the end-to-end render.

Run with Blender:  blender -b --factory-startup --python tools/make_test_blend.py -- OUT.blend
"""
import math
import sys

import bpy

out = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.frame_start, scene.frame_end = 1, 4

bpy.ops.mesh.primitive_cube_add(size=2)
cube = bpy.context.active_object
for f, angle in ((1, 0.0), (4, 90.0)):
    cube.rotation_euler = (0.0, 0.0, math.radians(angle))
    cube.keyframe_insert("rotation_euler", frame=f)

bpy.ops.object.light_add(type="SUN", location=(4, -4, 6))
bpy.ops.object.camera_add(location=(6, -6, 4.5), rotation=(math.radians(63), 0, math.radians(45)))
scene.camera = bpy.context.active_object

world = bpy.data.worlds.new("World")
scene.world = world
try:
    scene.render.engine = "CYCLES"
except TypeError:
    pass
scene.cycles.device = "CPU"
scene.cycles.samples = 8
scene.cycles.use_denoising = False
scene.render.resolution_x, scene.render.resolution_y = 160, 90
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = "//render/frame_####"
bpy.ops.wm.save_as_mainfile(filepath=out, compress=False)
print("KILOFRAME_TEST_BLEND", out)
