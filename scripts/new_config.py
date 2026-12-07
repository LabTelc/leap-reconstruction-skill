"""Scaffolds a RekoSoft reconstruction JSON from a folder of projection images.

    python new_config.py <projection dir> --inspect
    python new_config.py <projection dir> -o scan.json --sod 120 --sdd 800 --pixel 0.1 [options]

--inspect only reports what is in the folder (projections, image size and type, dark/bright candidates, scanner
metadata files) and writes nothing. Otherwise the geometry that cannot be read from the images (--sod, --sdd,
--pixel) is required: take it from the scanner metadata or ask the user, never guess it.

The written JSON uses LEAP FBP, the full field of view and the natural voxel size (pixel size / magnification), and
is validated at the end. Exit code 0: valid, 2: written but invalid (the errors are printed).
"""
import argparse
import glob
import json
import os
import re
import sys

import _rekosoft  # noqa: F401 - puts the repository on sys.path

import numpy as np

from tasks import reconstruction_config as rc

IMAGE_FORMATS = {".tif": "TIFF", ".tiff": "TIFF", ".png": "PNG", ".bmp": "BMP", ".jpg": "JPEG", ".jpeg": "JPEG"}
DARK = re.compile(r"(^|[_\-. ])(dark|black|offset|di)([_\-. 0-9]|$)", re.I)
BRIGHT = re.compile(r"(^|[_\-. ])(flat|bright|white|gain|open|io|ff)([_\-. 0-9]|$)", re.I)
METADATA = (".xtekct", ".xtekvolume", ".ctprofile", ".txt", ".ini", ".log", ".json", ".xml", ".cfg", ".nfo",
            ".ctscan")


def natural_key(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def read_image(path):
    if path.lower().endswith((".tif", ".tiff")):
        import tifffile
        return tifffile.imread(path)
    import imageio.v3 as iio
    return iio.imread(path)


def scan_folder(folder, pattern=None):
    names = sorted((os.path.basename(p) for p in glob.glob(os.path.join(folder, pattern or "*"))
                    if os.path.isfile(p)), key=natural_key)
    images = [n for n in names if os.path.splitext(n)[1].lower() in IMAGE_FORMATS]
    darks = [n for n in images if DARK.search(os.path.splitext(n)[0])]
    brights = [n for n in images if BRIGHT.search(os.path.splitext(n)[0]) and n not in darks]
    projections = [n for n in images if n not in darks and n not in brights]
    metadata = [n for n in names if os.path.splitext(n)[1].lower() in METADATA]
    return projections, darks, brights, metadata


def relative_or_absolute(path, start):
    """Path relative to the JSON's folder (the CLI resolves it from there), absolute on another drive."""
    try:
        return os.path.relpath(path, start)
    except ValueError:  # another drive (Windows)
        return os.path.abspath(path)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", help="folder with the projection images")
    p.add_argument("-o", "--output", help="JSON to write (default: <folder>/reconstruction.json)")
    p.add_argument("--inspect", action="store_true", help="only report what the folder contains")
    p.add_argument("--pattern", help="glob of the projection files, e.g. 'proj_*.tif' (default: all images)")
    p.add_argument("--sod", type=float, help="source - rotation axis distance [mm]")
    p.add_argument("--sdd", type=float, help="source - detector distance [mm]")
    p.add_argument("--pixel", type=float, nargs="+", metavar="MM",
                   help="detector pixel size [mm]: one value, or horizontal and vertical")
    p.add_argument("--angular-section", type=float, default=360.0,
                   help="angular range of the projections [deg] (default 360; turns x 360 for a helix)")
    p.add_argument("--direction", choices=rc.ROTATION_DIRECTIONS, default="Counterclockwise")
    p.add_argument("--angular-offset", type=float, default=0.0, help="angle of the first projection [deg]")
    p.add_argument("--pitch", type=float, default=0.0,
                   help="helix: object feed per 360 deg turn [mm], + = later projections see higher slices")
    p.add_argument("--h-offset", type=float, default=0.0, help="rotation axis offset on the detector [px]")
    p.add_argument("--dark", help="dark image (default: detected by name)")
    p.add_argument("--bright", help="bright/flat image (default: detected by name)")
    p.add_argument("--no-calibration", action="store_true", help="ignore dark/bright images")
    p.add_argument("--attenuation", action="store_true",
                   help="the images already are attenuation (line integrals): no -log conversion")
    p.add_argument("--library", choices=rc.LIBRARIES, default="LEAP")
    p.add_argument("--algorithm", default="FBP")
    p.add_argument("--output-dir", default="", help="Result.TempFolder: where the slices are written")
    args = p.parse_args()

    folder = os.path.abspath(args.folder)
    projections, darks, brights, metadata = scan_folder(folder, args.pattern)
    if not projections:
        sys.exit(f"No projection images ({', '.join(sorted(set(IMAGE_FORMATS)))}) in {folder}. Raw data needs "
                 "Files.FileFormat 'Raw' with DataType/Endian/HeaderSkip set by hand.")
    first = read_image(os.path.join(folder, projections[0]))
    last = read_image(os.path.join(folder, projections[-1]))
    if first.ndim != 2:
        sys.exit(f"{projections[0]} has shape {first.shape}; expected a 2-D (grey) image per projection")
    rows, cols = first.shape
    dark = args.dark or (darks[0] if len(darks) == 1 else None)
    bright = args.bright or (brights[0] if len(brights) == 1 else None)

    print(f"Folder:       {folder}")
    print(f"Projections:  {len(projections)} ({projections[0]} ... {projections[-1]})")
    print(f"Image:        {cols} x {rows} pixels (columns x rows), {first.dtype}, "
          f"values {first.min()}..{first.max()} (first), {last.min()}..{last.max()} (last)")
    print(f"Dark:         {darks or '-'}{'  -> using ' + dark if dark else ''}")
    print(f"Bright/flat:  {brights or '-'}{'  -> using ' + bright if bright else ''}")
    print(f"Metadata:     {metadata or '-'}")
    if args.inspect:
        return 0

    missing = [name for name, value in (("--sod", args.sod), ("--sdd", args.sdd), ("--pixel", args.pixel))
               if value is None]
    if missing:
        sys.exit(f"Missing geometry: {', '.join(missing)}. Read it from the scanner metadata or ask the user.")
    pixel_w, pixel_h = (args.pixel * 2)[:2]
    magnification = args.sdd / args.sod
    helical = args.pitch != 0

    cfg = rc.default_config()
    output = os.path.abspath(args.output or os.path.join(folder, "reconstruction.json"))
    cfg["Approach"].update(SystemGeometry="Helix cone beam" if helical else "Cone beam", Library=args.library,
                           Algorithm={"Type": args.algorithm,
                                      "Parameters": rc.default_algorithm_parameters(args.library, args.algorithm)},
                           Log=not args.attenuation)
    data_types = {"uint16": "16 bit unsigned", "int16": "16 bit signed", "uint32": "32 bit unsigned",
                  "int32": "32 bit signed", "float32": "32 bit float", "float64": "64 bit float"}
    cfg["Files"].update(Files=projections, RootPath=relative_or_absolute(folder, os.path.dirname(output)),
                        FileFormat=IMAGE_FORMATS[os.path.splitext(projections[0])[1].lower()],
                        Sorting="Numbers",
                        # Only used for raw files (image files carry their type), but keep it truthful
                        DataType=data_types.get(str(first.dtype), cfg["Files"]["DataType"]))
    if not args.no_calibration and bright:
        filters = {"0": bright}
        if dark:
            filters["-1"] = dark
        cfg["Calibration"] = {"Type": "FF" if dark else "Bright", "Filters": filters}
    voxel_xy, voxel_z = pixel_w / magnification, pixel_h / magnification
    cfg["Geometry"].update(pixels_yz=[cols, rows], projection_size="pixel", detector_size=[pixel_w, pixel_h],
                           sod=args.sod, sd_od_text="source - detector", sd_od=args.sdd, h_offset=args.h_offset,
                           h_offset_u="px", AngularSection=args.angular_section, AngularOffset=args.angular_offset,
                           RotationDirection=args.direction, HelicalPitch=args.pitch)
    cfg["Result"].update(VoxelSize=[voxel_xy, voxel_xy, voxel_z], TempFolder=args.output_dir)
    from tasks.libs.leap_local import default_grid_shape
    nx, ny, nz = default_grid_shape(cfg)
    cfg["Result"]["ROI"] = {"x": [0, nx], "y": [0, ny], "z": [0, nz]}
    cfg["Geometry"]["voxels_xyz"] = [nx, ny, nz]

    rc.save_config(cfg, output)
    # Validate as the CLI would (relative paths resolved against the JSON's folder)
    resolved = json.loads(json.dumps(cfg))
    resolved["Files"]["RootPath"] = folder
    resolved["Calibration"]["Filters"] = {k: os.path.join(folder, v) for k, v in cfg["Calibration"]["Filters"].items()}
    errors, warnings = rc.validate(resolved, check_files=True)
    print(f"Geometry:     magnification {magnification:.4g}, voxel {voxel_xy:.5g} x {voxel_xy:.5g} x {voxel_z:.5g} mm, "
          f"volume {nx} x {ny} x {nz} voxels ({nx * ny * nz * 4 / 1024 ** 3:.2f} GB float32)")
    if helical:
        print(f"Helix:        grid height {nz} slices = {rows} detector rows + {nz - rows} slices of travel; "
              f"preview slabs well inside it (e.g. z {nz // 2 - 5}..{nz // 2 + 5})")
    if not cfg["Calibration"]["Type"] and not args.attenuation:
        print("Calibration:  none - intensities are normalised to the maximum of the data (-log(I/max)); fine only "
              "if every projection shows unobstructed beam somewhere. Otherwise pass --bright.")
    print(f"Written:      {output}")
    for w in warnings:
        print("WARNING:", w)
    for e in errors:
        print("ERROR:", e)
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
