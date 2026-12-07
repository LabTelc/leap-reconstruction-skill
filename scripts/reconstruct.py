"""
Reconstructs a volume with LEAP from a reconstruction JSON (RekoSoft's format: written by new_config.py, by hand, or
by the RekoSoft GUI's "Save parameters").

    python reconstruct.py scan.json -o D:/out
    python reconstruct.py scan.json --validate-only
    python reconstruct.py scan.json --set Approach.Algorithm.Parameters.numIter=50 --set Result.DataType="16 bit unsigned"
    python reconstruct.py --print-schema > reconstruction.schema.json

The format is described in references/config-reference.md and defined (schema, defaults, validation) in
leaprecon/config.py. Files saved by older RekoSoft versions are migrated automatically.

Exit codes: 0 success, 1 reconstruction failed, 2 invalid configuration or arguments, 130 cancelled (Ctrl+C).
"""
import argparse
import copy
import json
import logging
import os
import signal
import sys
import time

from leaprecon import config as rc

log = logging.getLogger("reconstruct")

EXIT_OK, EXIT_FAILED, EXIT_INVALID, EXIT_CANCELLED = 0, 1, 2, 130


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="reconstruct.py", description="Reconstruct a CT volume with LEAP from a reconstruction JSON.",
        epilog="Exit codes: 0 success, 1 reconstruction failed, 2 invalid configuration, 130 cancelled.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("config", nargs="?", help="reconstruction JSON file")

    out = parser.add_argument_group("output")
    out.add_argument("-o", "--output", metavar="DIR",
                     help="output directory for the slices, created if needed (overrides Result.TempFolder)")
    out.add_argument("--dtype", choices=rc.OUTPUT_DATA_TYPES, help="output data type (overrides Result.DataType)")
    out.add_argument("--save-config", metavar="FILE",
                     help="also write the effective (migrated, overridden) configuration to FILE")

    over = parser.add_argument_group("overrides")
    over.add_argument("--root-path", metavar="DIR",
                      help="directory of the projection files (overrides Files.RootPath), e.g. after moving the data")
    over.add_argument("--set", metavar="KEY=VALUE", action="append", default=[],
                      help="override any value by its dotted path; VALUE is JSON, or text if it is not valid JSON. "
                           "Example: --set Approach.Algorithm.Parameters.numIter=50. Can be repeated.")
    over.add_argument("--chunk-slices", type=int, metavar="N",
                      help="slices reconstructed at once (default 100; lower it if the GPU runs out of memory)")
    over.add_argument("--storage", choices=("auto", "ram", "disk"), default=os.environ.get("LEAPRECON_STORAGE", "auto"),
                      help="where the projections and the float32 volume are kept: auto (default) = in RAM if they "
                           "fit, otherwise scratch files in the output/temp directory; ram; disk "
                           "(environment LEAPRECON_STORAGE)")

    run = parser.add_argument_group("run")
    run.add_argument("--validate-only", action="store_true", help="check the configuration and exit")
    run.add_argument("--no-file-check", action="store_true",
                     help="do not check that projection/calibration/angle files exist (with --validate-only)")
    run.add_argument("--print-schema", action="store_true", help="print the JSON schema of the configuration and exit")

    logs = parser.add_argument_group("logging")
    logs.add_argument("-v", "--verbose", action="count", default=0,
                      help="more output (-v: debug messages of the pipeline, -vv: also of the libraries)")
    logs.add_argument("-q", "--quiet", action="store_true", help="only warnings and errors")
    logs.add_argument("--log-file", metavar="FILE", help="also write the log (always at debug level) to FILE")
    args = parser.parse_args(argv)
    if not args.print_schema and not args.config:
        parser.error("the configuration file is required")
    if args.chunk_slices is not None and args.chunk_slices < 1:
        parser.error("--chunk-slices must be at least 1")
    if args.no_file_check and not args.validate_only:
        parser.error("--no-file-check is only allowed with --validate-only (a reconstruction needs the files)")
    return args


def setup_logging(args):
    console_level = logging.WARNING if args.quiet else logging.DEBUG if args.verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(console_level)
    console.setFormatter(fmt)
    root.addHandler(console)
    if args.log_file:
        os.makedirs(os.path.dirname(os.path.abspath(args.log_file)), exist_ok=True)
        handler = logging.FileHandler(args.log_file, encoding="utf-8")
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(fmt)
        root.addHandler(handler)
    if args.verbose < 2:  # third-party chatter
        for name in ("PIL", "matplotlib", "tifffile", "asyncio"):
            logging.getLogger(name).setLevel(logging.WARNING)


def _parse_value(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


def apply_override(cfg, assignment):
    """--set A.B.C=VALUE. List items are addressed by index (Result.VoxelSize.0=0.1)."""
    if "=" not in assignment:
        raise ValueError(f"--set expects KEY=VALUE, got {assignment!r}")
    path, value = assignment.split("=", 1)
    keys = path.strip().split(".")
    target = cfg
    for i, key in enumerate(keys[:-1]):
        if isinstance(target, list):
            target = target[int(key)]
        elif isinstance(target, dict):
            if key not in target:
                raise KeyError(f"--set {path}: '{'.'.join(keys[:i + 1])}' does not exist")
            target = target[key]
        else:
            raise KeyError(f"--set {path}: '{'.'.join(keys[:i])}' is not an object")
    last = keys[-1]
    old = target[int(last)] if isinstance(target, list) else target.get(last, "<unset>")
    if isinstance(target, list):
        target[int(last)] = _parse_value(value)
    else:
        target[last] = _parse_value(value)
    log.info("Override %s: %r -> %r", path, old, _parse_value(value))


def _algorithm_defaults(cfg, assignments):
    """After --set of the algorithm, the parameters of the previous algorithm no longer apply: start from the new
    algorithm's defaults, keeping any parameter that was --set explicitly."""
    keys = [a.split("=", 1)[0].strip() for a in assignments]
    if not any(k in ("Approach.Library", "Approach.Algorithm.Type", "Approach.Algorithm") for k in keys):
        return
    approach = cfg["Approach"]
    library, algorithm = approach["Library"], approach["Algorithm"]["Type"]
    if algorithm not in rc.ALGORITHM_PARAMETERS.get(library, {}):
        return  # reported by the validation
    explicit = {k.split(".", 3)[3]: None for k in keys if k.startswith("Approach.Algorithm.Parameters.")}
    given = approach["Algorithm"]["Parameters"] if "Approach.Algorithm.Parameters" in keys else {
        k: approach["Algorithm"]["Parameters"][k] for k in explicit if k in approach["Algorithm"]["Parameters"]}
    approach["Algorithm"]["Parameters"] = dict(rc.default_algorithm_parameters(library, algorithm), **given)
    log.info("Algorithm parameters set to the defaults of %s %s%s", library, algorithm,
             f" (keeping {', '.join(given)})" if given else "")


def build_config(config_path, output=None, dtype=None, root_path=None, overrides=()):
    """Loads, migrates and overrides the configuration; relative paths become absolute (relative to the JSON's
    folder). Returns (cfg, migration notes)."""
    with open(config_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    cfg, notes = rc.migrate(raw)
    if root_path:
        log.info("Override Files.RootPath: %r -> %r", cfg["Files"]["RootPath"], root_path)
        cfg["Files"]["RootPath"] = root_path
    if output:
        log.info("Override Result.TempFolder: %r -> %r", cfg["Result"]["TempFolder"], output)
        cfg["Result"]["TempFolder"] = os.path.abspath(output)
    if dtype:
        log.info("Override Result.DataType: %r -> %r", cfg["Result"]["DataType"], dtype)
        cfg["Result"]["DataType"] = dtype
    for assignment in overrides:
        apply_override(cfg, assignment)
    _algorithm_defaults(cfg, overrides)
    # Slices are always written (importing into a GUI does not apply here)
    cfg["Result"]["Import"] = "Write to disk"
    cfg["Result"]["Cleanup"] = False
    base = os.path.dirname(os.path.abspath(config_path))

    def absolute(path):
        return os.path.normpath(os.path.join(base, path)) if path and not os.path.isabs(path) else path

    cfg["Files"]["RootPath"] = absolute(cfg["Files"]["RootPath"]) or base
    if cfg["Files"].get("angles_file"):
        cfg["Files"]["angles_file"] = absolute(cfg["Files"]["angles_file"])
    cfg["Calibration"]["Filters"] = {k: absolute(v) for k, v in cfg["Calibration"]["Filters"].items()}
    if cfg["Result"]["TempFolder"]:
        cfg["Result"]["TempFolder"] = absolute(cfg["Result"]["TempFolder"])
    for option in cfg["Options"].values():
        if option.get("badPixelMap"):
            option["badPixelMap"] = absolute(option["badPixelMap"])
    return cfg, notes


def describe(cfg):
    a, f, g, r = cfg["Approach"], cfg["Files"], cfg["Geometry"], cfg["Result"]
    roi = r["ROI"]
    shape = [roi[k][1] - roi[k][0] for k in "xyz"]
    options = [f"{k}={v['Type']}" for k, v in cfg["Options"].items() if v.get("Type") is not None]
    log.info("Approach:    %s, %s %s, log conversion %s", a["SystemGeometry"], a["Library"], a["Algorithm"]["Type"],
             "on" if a.get("Log", True) else "off")
    log.debug("Algorithm parameters: %s", json.dumps(a["Algorithm"]["Parameters"]))
    log.info("Projections: %d %s files in %s (skip %d, angles %s), calibration %s", len(f["Files"]), f["FileFormat"],
             f["RootPath"] or ".", f["ProjectionSkip"], f["Angles"], cfg["Calibration"]["Type"])
    log.info("Geometry:    detector %d x %d px, SOD %.4g mm, %s %.4g mm, offsets h %.4g %s / v %.4g %s, "
             "tilt %.4g deg", g["pixels_yz"][0], g["pixels_yz"][1], g["sod"], g["sd_od_text"], g["sd_od"],
             g["h_offset"], g["h_offset_u"], g["v_offset"], g["v_offset_u"], g["tilt"])
    log.info("Volume:      ROI %d x %d x %d voxels (x, y, z), voxel %s mm", *shape, r["VoxelSize"])
    log.info("Options:     %s", ", ".join(options) if options else "none")
    log.info("Output:      %s, %s", r["DataType"], r["TempFolder"] or "<new temporary directory>")


def main(argv=None):
    args = parse_args(argv)
    setup_logging(args)
    if args.print_schema:
        json.dump(rc.json_schema(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return EXIT_OK

    try:
        cfg, notes = build_config(args.config, args.output, args.dtype, args.root_path, args.set)
    except FileNotFoundError as e:
        log.error("Configuration file not found: %s", e.filename)
        return EXIT_INVALID
    except (ValueError, KeyError, IndexError, TypeError) as e:
        log.error("Could not read the configuration %s: %s", args.config, e)
        return EXIT_INVALID
    for note in notes:
        log.info("Migrated: %s", note)
    errors, warnings = rc.validate(cfg, check_files=not args.no_file_check)
    for warning in warnings:
        log.warning(warning)
    for error in errors:
        log.error(error)
    if errors:
        log.error("The configuration is not valid (%d error%s)", len(errors), "" if len(errors) == 1 else "s")
        return EXIT_INVALID
    describe(cfg)
    if args.save_config:
        rc.save_config(cfg, args.save_config)
        log.info("Effective configuration written to %s", args.save_config)
    if args.validate_only:
        log.info("The configuration is valid")
        return EXIT_OK

    # The GPU library only now: it takes seconds to load
    from leaprecon.io import Cancellation, OperationCancelled
    from leaprecon.pipeline import DEFAULT_CHUNK_SLICES, reconstruct

    cancel = Cancellation()

    def on_sigint(signum, frame):
        if cancel.is_cancelled:
            raise KeyboardInterrupt
        log.warning("Cancelling after the current step (press Ctrl+C again to abort immediately)")
        cancel.cancel()

    previous_handler = signal.signal(signal.SIGINT, on_sigint)
    if hasattr(signal, "SIGBREAK"):  # Windows: Ctrl+Break
        signal.signal(signal.SIGBREAK, on_sigint)
    t0 = time.perf_counter()
    try:
        out_dir = cfg["Result"]["TempFolder"]
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
            rc.save_config(cfg, os.path.join(out_dir, "reconstruction.json"))
        out_dir = reconstruct(copy.deepcopy(cfg), chunk_slices=args.chunk_slices or DEFAULT_CHUNK_SLICES,
                              storage=args.storage, cancel=cancel)
    except (OperationCancelled, KeyboardInterrupt):
        log.warning("Reconstruction cancelled after %.1f s", time.perf_counter() - t0)
        return EXIT_CANCELLED
    except Exception as e:  # noqa: BLE001 - report every failure with its traceback in the log
        log.debug("Traceback:", exc_info=True)
        log.error("Reconstruction failed: %s: %s", type(e).__name__, e)
        return EXIT_FAILED
    finally:
        signal.signal(signal.SIGINT, previous_handler)
    log.info("Done in %.1f s. Slices are in %s", time.perf_counter() - t0, out_dir)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
