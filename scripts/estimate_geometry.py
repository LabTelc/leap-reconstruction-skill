"""Estimates the rotation-axis position (horizontal detector offset) and the detector tilt with LEAP.

    python estimate_geometry.py scan.json                 # centre of rotation
    python estimate_geometry.py scan.json --tilt          # also the detector tilt
    python estimate_geometry.py scan.json --tilt --write  # store the results in the JSON

Uses the rows around the detector centre and LEAP's find_centerCol / estimate_tilt. The offset is printed in pixels,
the unit of Geometry.h_offset with h_offset_u "px". Needs a GPU. Unreliable for helical scans: use sweep.py there.
"""
import argparse
import json
import logging
import sys

from leaprecon import config as rc
from reconstruct import build_config


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("config", help="reconstruction JSON")
    p.add_argument("--tilt", action="store_true", help="also estimate the detector tilt")
    p.add_argument("--write", action="store_true", help="write h_offset (px) and tilt into the JSON")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(message)s")

    cfg, _ = build_config(args.config)
    errors, _ = rc.validate(cfg, check_files=True)
    if errors:
        sys.exit("The configuration is invalid:\n  " + "\n  ".join(errors))
    geometry = cfg["Geometry"]
    print(f"Current: h_offset {geometry['h_offset']} {geometry['h_offset_u']}, tilt {geometry['tilt']} deg")
    if cfg["Approach"]["SystemGeometry"] == "Helix cone beam":
        print("Note: LEAP's estimate is unreliable for helical scans; check it with sweep.py")

    from leaprecon.pipeline import estimate_tilt, find_center_col
    # The estimate is relative to the detector centre, so start from an unshifted, untilted detector
    probe = json.loads(json.dumps(cfg))
    probe["Geometry"].update(h_offset=0.0, h_offset_u="px", tilt=0.0)
    offset = float(find_center_col(probe))
    print(f"Centre of rotation: h_offset {offset:.2f} px")
    tilt = None
    if args.tilt:
        probe["Geometry"]["h_offset"] = offset
        tilt = float(estimate_tilt(probe))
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
