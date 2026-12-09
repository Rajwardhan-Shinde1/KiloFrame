"""Runs INSIDE Blender (passed with --python). Kiloframe's control script.

  blender -b scene.blend --python blender_ctl.py -s A -e B -a -- '<json>' --kiloframe-task=N
      sets device, output, samples, camera before Blender renders frames A..B itself.
  blender -b --factory-startup --python blender_ctl.py -- --list-devices
      prints one line: KILOFRAME_DEVICES {"version": "5.1.1", "devices": ["OPTIX", "CPU"]}
"""
import json
import sys

import bpy

GPU_ORDER = ["OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"]


def _args() -> list[str]:
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def _cycles_prefs():
    try:
        return bpy.context.preferences.addons["cycles"].preferences
    except Exception:  # noqa: BLE001
        return None


def gpu_types() -> list[str]:
    prefs = _cycles_prefs()
    found = []
    if prefs is None:
        return found
    for t in GPU_ORDER:
        try:
            prefs.compute_device_type = t
        except TypeError:  # type not supported by this Blender build
            continue
        try:
            prefs.get_devices()
        except Exception:  # noqa: BLE001
            continue
        if any(d.type == t for d in prefs.devices):
            found.append(t)
    return found


def use_gpu() -> str | None:
    """Turn on the best GPU backend; returns its name, or None if there is no GPU."""
    prefs = _cycles_prefs()
    for t in gpu_types():
        prefs.compute_device_type = t
        prefs.get_devices()
        for d in prefs.devices:
            d.use = d.type == t
        return t
    return None


def main():
    args = _args()
    if "--list-devices" in args:
        v = ".".join(str(x) for x in bpy.app.version)
        print("KILOFRAME_DEVICES " + json.dumps({"version": v, "devices": gpu_types() + ["CPU"]}),
              flush=True)
        return
    cfg = json.loads(args[0])
    scene = bpy.context.scene  # a scene override comes from Blender's own -S switch
    if cfg.get("camera") and cfg["camera"] in bpy.data.objects:
        scene.camera = bpy.data.objects[cfg["camera"]]
    if cfg.get("output"):
        scene.render.filepath = cfg["output"]
    if cfg.get("resolution_percent"):
        scene.render.resolution_percentage = int(cfg["resolution_percent"])
    if scene.render.engine == "CYCLES":
        if cfg.get("samples"):
            scene.cycles.samples = int(cfg["samples"])
        device = cfg.get("device", "auto")
        chosen = use_gpu() if device in ("gpu", "auto") else None
        if device == "gpu" and not chosen:
            print("KILOFRAME_ERROR no usable GPU for Cycles on this PC", flush=True)
            sys.exit(3)
        scene.cycles.device = "GPU" if chosen else "CPU"
        print(f"KILOFRAME_DEVICE {chosen or 'CPU'}", flush=True)
    else:
        print(f"KILOFRAME_DEVICE engine {scene.render.engine}", flush=True)


main()
