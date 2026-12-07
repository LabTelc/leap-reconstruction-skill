"""Summarises a reconstructed volume (a folder of slice_NNNN.tif) and renders slices to a PNG.

    python inspect_volume.py <slice folder> [--png overview.png] [--z 40 80 120] [--window LO HI]

Prints the number of slices, slice size, data type and value statistics, and writes a PNG with
  - top row: axial slices (default at 25, 50 and 75 % of the slices; --z to choose),
  - bottom row: the central coronal (x-z) and sagittal (y-z) sections, slice 0 at the BOTTOM, the last slice at the
    top (the printed lines say which slice index is where).
The grey window comes from the object, not the background: the 1-99.9 % range of the voxels clearly above the
background (zero outside the field of view and air dominate otherwise and the object saturates). --window sets it
by hand. Large volumes are sampled (at most --max-slices slices are read for the sections), so this stays fast.
Open the PNG (Read tool) to judge the reconstruction.
"""
import argparse
import glob
import os
import sys

import numpy as np
import tifffile


def window(image, lo, hi):
    if hi <= lo:
        hi = lo + 1e-9
    return (np.clip((image - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)


def resize_rows(image, height):
    """Nearest-neighbour resize of the row axis (for sampled sections)."""
    if image.shape[0] == height:
        return image
    idx = np.minimum((np.arange(height) * image.shape[0] / height).astype(int), image.shape[0] - 1)
    return image[idx]


def object_window(values):
    """Window from the voxels above the background: from halfway between the background and the object's 1 %
    value (so the background stays dark but the object's internal contrast is stretched) to the object's 99.9 %."""
    lo_all, hi_all = np.percentile(values, [0.1, 99.9])
    obj = values[values > lo_all + 0.1 * (hi_all - lo_all)]
    if obj.size < 0.01 * values.size:
        return float(lo_all), float(hi_all), 0.0
    lo_obj, hi_obj = np.percentile(obj, [1, 99.9])
    background = float(np.median(values[values <= lo_all + 0.1 * (hi_all - lo_all)]))
    return (background + lo_obj) / 2, float(hi_obj), obj.size / values.size


def row(panels, gap, fill=40):
    height = max(p.shape[0] for p in panels)
    out = np.full((height, sum(p.shape[1] for p in panels) + gap * (len(panels) - 1)), fill, np.uint8)
    x = 0
    for p in panels:
        out[:p.shape[0], x:x + p.shape[1]] = p
        x += p.shape[1] + gap
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder")
    p.add_argument("--png", help="output image (default: <folder>/overview.png)")
    p.add_argument("--z", type=int, nargs="+", help="axial slice indices (default: 25, 50, 75 %%)")
    p.add_argument("--window", type=float, nargs=2, metavar=("LO", "HI"), help="grey window (default: object)")
    p.add_argument("--max-slices", type=int, default=256, help="slices read for the coronal/sagittal sections")
    args = p.parse_args()

    files = sorted(glob.glob(os.path.join(args.folder, "slice_*.tif")))
    if not files:
        sys.exit(f"No slice_*.tif in {args.folder}")
    n = len(files)
    zs = [max(0, min(z, n - 1)) for z in args.z] if args.z else sorted({n // 4, n // 2, (3 * n) // 4})
    axials = [tifffile.imread(files[z]).astype(np.float32) for z in zs]
    ny, nx = axials[0].shape
    step = max(1, n // args.max_slices)
    sampled = list(range(0, n, step))
    coronal = np.empty((len(sampled), nx), np.float32)
    sagittal = np.empty((len(sampled), ny), np.float32)
    values = []
    for i, k in enumerate(sampled):
        s = tifffile.imread(files[k]).astype(np.float32)
        coronal[i] = s[ny // 2]
        sagittal[i] = s[:, nx // 2]
        values.append(s[::2, ::2].ravel())
    values = np.concatenate(values)
    dtype = tifffile.TiffFile(files[0]).pages[0].dtype
    if args.window:
        lo, hi = args.window
        fraction = None
    else:
        lo, hi, fraction = object_window(values)

    print(f"Volume:   {nx} x {ny} x {n} voxels (x, y, z), {dtype}, {len(sampled)} slices sampled")
    p01, p50, p999 = np.percentile(values, [0.1, 50, 99.9])
    print(f"Values:   min {values.min():.5g}, 0.1 % {p01:.5g}, median {p50:.5g}, 99.9 % {p999:.5g}, "
          f"max {values.max():.5g}")
    print(f"Zeros:    {np.mean(values == 0) * 100:.1f} %   negative: {np.mean(values < 0) * 100:.1f} %")
    if fraction is not None:
        print(f"Object:   {fraction * 100:.1f} % of the voxels above the background")
    print(f"Window:   {lo:.5g} .. {hi:.5g}")

    top = row([window(a, lo, hi) for a in axials], gap=8)
    # Sections: z upwards (slice 0 at the bottom); their height keeps the aspect for cubic voxels
    bottom = row([window(resize_rows(coronal, n), lo, hi)[::-1], window(resize_rows(sagittal, n), lo, hi)[::-1]],
                 gap=8)
    width = max(top.shape[1], bottom.shape[1])
    canvas = np.full((top.shape[0] + 8 + bottom.shape[0], width), 40, np.uint8)
    canvas[:top.shape[0], :top.shape[1]] = top
    canvas[top.shape[0] + 8:, :bottom.shape[1]] = bottom
    scale = max(1, int(np.ceil(max(canvas.shape) / 1600)))
    canvas = canvas[::scale, ::scale]
    if canvas.shape[1] < 900:
        factor = 900 // canvas.shape[1] + 1
        canvas = np.repeat(np.repeat(canvas, factor, axis=0), factor, axis=1)
    out = args.png or os.path.join(args.folder, "overview.png")
    import imageio.v3 as iio
    iio.imwrite(out, canvas)
    print(f"Overview: {out}")
    print(f"  top row, left to right: axial slices z = {', '.join(map(str, zs))}")
    print(f"  bottom row: coronal (y = {ny // 2}) and sagittal (x = {nx // 2}); slice 0 at the bottom, "
          f"slice {n - 1} at the top")
    return 0


if __name__ == "__main__":
    sys.exit(main())
