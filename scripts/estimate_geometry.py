"""Estimates the rotation-axis position (horizontal detector offset) and the detector tilt with LEAP.

    python estimate_geometry.py scan.json                 # centre of rotation
    python estimate_geometry.py scan.json --tilt          # also the detector tilt
    python estimate_geometry.py scan.json --tilt --write  # store the results in the JSON

Uses the rows around the detector centre (as the GUI's "estimate" buttons do) and LEAP's find_centerCol /
estimate_tilt. The offset is printed in pixels, the unit of Geometry.h_offset with h_offset_u "px". Needs a GPU.
"""
import argparse
import contextlib
import json
import logging
import sys
import types

import _rekosoft  # noqa: F401 - puts the repository on sys.path

from tasks import reconstruction_config as rc


def make_cache():
    from leapctype import tomographicModels

    class LockableModel(tomographicModels):
        def locked(self):  # the GUI's thread-safe wrapper has this; nothing to lock here
            return contextlib.nullcontext()

    from reconstruction_cli import CliCache
    cache = CliCache()
    cache.tm = LockableModel()
    return cache


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("config", help="reconstruction JSON")
    p.add_argument("--tilt", action="store_true", help="also estimate the detector tilt")
    p.add_argument("--write", action="store_true", help="write h_offset (px) and tilt into the JSON")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(message)s")

    from reconstruction_cli import build_config, CliController
    from tasks.corrections import task_find_center_col, task_estimate_tilt
    cfg, _ = build_config(types.SimpleNamespace(config=args.config, root_path=None, output=None, dtype=None,
                                                set=[]))
    errors, _ = rc.validate(cfg, check_files=True)
    if errors:
        sys.exit("The configuration is invalid:\n  " + "\n  ".join(errors))
    geometry = cfg["Geometry"]
    print(f"Current: h_offset {geometry['h_offset']} {geometry['h_offset_u']}, tilt {geometry['tilt']} deg")

    controller = CliController()
    # The estimate is relative to the detector centre, so start from an unshifted, untilted detector
    probe = json.loads(json.dumps(cfg))
    probe["Geometry"].update(h_offset=0.0, h_offset_u="px", tilt=0.0)
    offset = float(task_find_center_col(controller, make_cache(), probe))
    print(f"Centre of rotation: h_offset {offset:.2f} px")
    tilt = None
    if args.tilt:
        probe["Geometry"]["h_offset"] = offset
        tilt = float(task_estimate_tilt(controller, make_cache(), probe))
        print(f"Detector tilt: {tilt:.3f} deg")

    if args.write:
        with open(args.config, "r", encoding="utf-8") as f:
            raw = json.load(f)
        raw["Geometry"]["h_offset"] = round(offset, 2)
        raw["Geometry"]["h_offset_u"] = "px"
        if tilt is not None:
            raw["Geometry"]["tilt"] = round(tilt, 3)
        with open(args.config, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=4)
        print(f"Written to {args.config}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
