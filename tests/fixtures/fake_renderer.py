"""Stands in for Blender in the worker tests: prints Blender-style lines and writes PNGs.

fake_renderer.py START END OUT_PATTERN [--sleep S] [--oom] [--child] [--pids FILE]
"""
import argparse
import os
import subprocess
import sys
import time

from PIL import Image

ap = argparse.ArgumentParser()
ap.add_argument("start", type=int)
ap.add_argument("end", type=int)
ap.add_argument("out")
ap.add_argument("--sleep", type=float, default=0)
ap.add_argument("--oom", action="store_true")
ap.add_argument("--child", action="store_true")
ap.add_argument("--pids")
a = ap.parse_args()

pids = [os.getpid()]
if a.child:  # a grandchild that would outlive us if only the direct child were killed
    c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    pids.append(c.pid)
if a.pids:
    with open(a.pids, "w") as f:
        f.write(" ".join(map(str, pids)))

print("Blender 5.1.1 (fake)", flush=True)
if a.sleep:
    time.sleep(a.sleep)
if a.oom:
    print("Fra:1 Mem:12000M | Sample 1/16", flush=True)
    print("Error: CUDA error: Out of memory in cuMemAlloc", flush=True)
    sys.exit(1)
for fr in range(a.start, a.end + 1):
    for s in (1, 2):
        print(f"Fra:{fr} Mem:10.00M (Peak 12.00M) | Time:00:00.10 | Sample {s}/2", flush=True)
    path = a.out.replace("####", f"{fr:04d}") + ".png"
    Image.new("RGB", (640, 360), (fr * 40 % 255, 90, 160)).save(path)
    print(f"Saved: '{path}'", flush=True)
    print(" Time: 00:00.20 (Saving: 00:00.01)", flush=True)
print("Blender quit", flush=True)
