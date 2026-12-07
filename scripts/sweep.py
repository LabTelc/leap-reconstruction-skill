"""Reconstructs a thin slab for several values of one parameter and ranks them by sharpness.

    python sweep.py scan.json --param Geometry.h_offset --values 0 0.5 1 1.5 2 --slab 70 76
    python sweep.py scan.json --param Geometry.HelicalPitch --values 6 -6 --slab 70 76

Each value is reconstructed with reconstruction_cli.py (ROI z = --slab, everything else from the JSON) into
<workdir>/<value>/, scored, and an overview PNG of its middle slice is written next to it. Sharpness = mean squared
gradient of the slab divided by its squared mean absolute value (scale-free): a wrong centre of rotation, tilt or
pitch doubles and smears edges, which lowers it. The best value is printed last; with --write it is stored in the
JSON. Use it for the centre of rotation of helical scans (where LEAP's estimator is unreliable), to check an
estimate, or for any other parameter (pitch sign, tilt, Geometry.v_offset). Look at the PNGs too: the score only
ranks, it does not prove the result is right.
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys

import _rekosoft  # noqa: F401 - puts the repository on sys.path

import numpy as np
import tifffile

from _rekosoft import REPO


def sharpness(volume):
    gz, gy, gx = np.gradient(volume.astype(np.float64))
    energy = np.mean(gx ** 2 + gy ** 2) + (np.mean(gz ** 2) if volume.shape[0] > 1 else 0.0)
    scale = np.mean(np.abs(volume)) ** 2
    return energy / scale if scale > 0 else 0.0


def parse_value(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("config")
    p.add_argument("--param", required=True, help="dotted JSON path, e.g. Geometry.h_offset")
    p.add_argument("--values", required=True, nargs="+", help="values to try (JSON)")
    p.add_argument("--slab", type=int, nargs=2, metavar=("Z0", "Z1"), required=True,
                   help="slices of the default grid to reconstruct (Result.ROI z); pick them inside the object")
    p.add_argument("--workdir", help="where the slabs go (default: <config folder>/sweep_<param>)")
    p.add_argument("--keep", action="store_true", help="keep the reconstructed slabs (default: only the PNGs)")
    p.add_argument("--write", action="store_true", help="store the best value in the JSON")
    args = p.parse_args()

    config = os.path.abspath(args.config)
    workdir = args.workdir or os.path.join(os.path.dirname(config), "sweep_" + args.param.split(".")[-1])
    os.makedirs(workdir, exist_ok=True)
    here = os.path.dirname(os.path.abspath(__file__))
    results = []
    for text in args.values:
        value = parse_value(text)
        out = os.path.join(workdir, str(value))
        shutil.rmtree(out, ignore_errors=True)
        cmd = [sys.executable, os.path.join(REPO, "reconstruction_cli.py"), config, "-o", out, "-q",
               "--set", f"{args.param}={json.dumps(value)}", "--set", f"Result.ROI.z={json.dumps(args.slab)}"]
        run = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
        if run.returncode != 0:
            print(f"{args.param} = {value}: reconstruction failed (exit {run.returncode})\n{run.stderr[-2000:]}")
            continue
        files = sorted(glob.glob(os.path.join(out, "slice_*.tif")))
        volume = np.stack([tifffile.imread(f) for f in files])
        score = sharpness(volume)
        png = os.path.join(workdir, f"{args.param.split('.')[-1]}_{value}.png")
        subprocess.run([sys.executable, os.path.join(here, "inspect_volume.py"), out, "--png", png],
                       cwd=REPO, capture_output=True)
        if not args.keep:
            shutil.rmtree(out, ignore_errors=True)
        results.append((score, value, png))
        print(f"{args.param} = {value!s:>8}: sharpness {score:.5g}   {png}")
    if not results:
        return 1
    best = max(results, key=lambda r: r[0])
    print(f"Best: {args.param} = {best[1]} (sharpness {best[0]:.5g})")
    if args.write:
        with open(config, "r", encoding="utf-8") as f:
            raw = json.load(f)
        node = raw
        *path, key = args.param.split(".")
        for part in path:
            node = node[part]
        node[key] = best[1]
        with open(config, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=4)
        print(f"Written to {config}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
