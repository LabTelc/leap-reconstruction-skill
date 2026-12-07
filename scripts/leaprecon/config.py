"""
Reconstruction configuration ("reconstruction JSON") - schema, defaults, migration and validation.

The format is RekoSoft's reconstruction JSON (https://github.com/LabTelc/RecoSoft, tasks/reconstruction_config.py),
from which this module is derived: a file written here opens in the RekoSoft GUI and vice versa. This standalone
version runs LEAP only; the other libraries (TIGRE, ASTRA), beam-hardening calibration (BHC) and dictionary denoising
are recognised but reported as needing RekoSoft.

Conventions (see also `references/config-reference.md`):
  * Detector pairs `[y, z]` are `[horizontal (columns), vertical (rows)]`.
  * Volume triples `[x, y, z]`; z is the rotation axis.
  * Angles are in degrees, lengths in millimetres unless a `*_u` / `Unit` field says "px".

Run `python reconstruct.py --print-schema` to get the JSON Schema document.
"""
import copy
import json
import math
import os
import re

SCHEMA_VERSION = 1

# ----------------------------------------------------------------------------------------------------------------------
# Enumerations (shared with the dialog)
# ----------------------------------------------------------------------------------------------------------------------
SYSTEM_GEOMETRIES = ["Cone beam", "Helix cone beam", "Laminography", "Modular", "Parallel beam", "Fan beam"]
IMPLEMENTED_GEOMETRIES = ["Cone beam", "Helix cone beam"]  # what the reconstruction pipeline supports
GUI_GEOMETRIES = ["Cone beam", "Helix cone beam"]  # what the dialog allows; the rest is CLI-only / experimental
HELICAL_GEOMETRIES = ["Helix cone beam"]
LIBRARIES = ["LEAP", "TIGRE", "Astra"]  # RekoSoft's; this standalone version runs LEAP only
SUPPORTED_LIBRARIES = ["LEAP"]
ANGLE_MODES = ["Equispaced (implicit) projection files", "Explicit from range", "Explicit from file"]
SORTING_MODES = ["Unsorted", "Alphabetic", "Canonic", "Numbers", "Reverse"]
FILE_FORMATS = ["Raw", "Raw (GZip)", "TIFF", "BMP", "JPEG", "PNG", "RAW"]
INPUT_DATA_TYPES = ["16 bit unsigned", "16 bit signed", "32 bit unsigned", "32 bit signed", "32 bit float",
                    "64 bit float"]
ENDIANS = ["Little", "Big"]
ORIENTATIONS = ["YZ", "ZY"]
SMOOTHING_LEVELS = ["Low", "Medium", "High"]
MIRROR_AXES = ["Y", "Z", "Brightness"]
CALIBRATION_TYPES = ["Bright", "FF", "BHC"]
LENGTH_UNITS = ["mm", "px"]
ROTATION_DIRECTIONS = ["Counterclockwise", "Clockwise"]
PROJECTION_SIZE_MODES = ["detector", "pixel"]
SD_OD_MODES = ["source - detector", "object - detector"]
CORRECTION_TYPES = ["Outlier correction", "Bad pixel correction"]
RING_ARTIFACT_TYPES = ["Fast", "Median", "Robust"]
DEBLUR_TYPES = ["FourierDeconv", "RichardsonLucy"]
DICTIONARY_TYPES = ["Discrete cosine transform", "Legendre"]
BINNING_MODES = ["None", "Mean", "Sum"]
IMPORT_MODES = ["Write to disk and import", "Write to disk", "In memory"]
OUTPUT_DATA_TYPES = ["16 bit unsigned", "32 bit float"]
CLAMPING_TYPES = ["Percentile", "Absolute"]
LEAP_RAMP_FILTERS = [0, 2, 4, 6, 8, 10, 12]
LEAP_PRECONDITIONERS = ["SQS", "RAMP", "SARR"]

# ----------------------------------------------------------------------------------------------------------------------
# Algorithm parameters: {library: {algorithm: {parameter: json-schema (with "default")}}}
# The algorithm names are the display names used in the dialog.
# ----------------------------------------------------------------------------------------------------------------------
_INT1 = {"type": "integer", "minimum": 1}
_BOOL = {"type": "boolean"}
_NUM = {"type": "number"}
_NUM0 = {"type": "number", "minimum": 0}


def _p(schema, default, description=None):
    out = dict(schema, default=default)
    if description:
        out["description"] = description
    return out


_LEAP_FILTERS = _p({"type": "array", "minItems": 1, "prefixItems": [_NUM0],
                    "items": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}},
                   [0.0], "LEAP regularization: [weight, {\"name\": <LEAP filter class>, <kwargs>...}, ...]")
_LEAP_ANALYTIC = {
    "rampFilter": _p({"enum": LEAP_RAMP_FILTERS}, 2, "Order of the ramp filter (2 = Shepp-Logan, 12 = Ram-Lak)"),
    "offsetScan": _p(_BOOL, False, "Detector is shifted to extend the field of view (half-fan scan)"),
    "truncatedScan": _p(_BOOL, False, "Projections are laterally truncated"),
}
_LEAP_ITER = {"numIter": _p(_INT1, 10)}
_LEAP_NONNEG = {"nonnegativityConstraint": _p(_BOOL, False)}
# LEAP defaults to True for the least-squares family, which diverges without it
_LEAP_NONNEG_LS = {"nonnegativityConstraint": _p(_BOOL, True, "Keep voxel values >= 0 (the LS family can diverge without it)")}
_LEAP_PRECOND = {"preconditioner": _p({"enum": LEAP_PRECONDITIONERS}, "SQS")}
_LEAP_W = {"W": _p({"type": ["string", "null"]}, None,
                   "Projection weights; null = LEAP default exp(-projections). Files are not supported yet.")}
_LEAP_SUBSETS = {"numSubsets": _p(_INT1, 1)}

ALGORITHM_PARAMETERS = {
    "LEAP": {
        "FBP": dict(_LEAP_ANALYTIC),
        "BPF": dict(_LEAP_ANALYTIC),
        "SIRT": dict(_LEAP_ITER),
        "SART": {**_LEAP_ITER, **_LEAP_SUBSETS, **_LEAP_NONNEG},
        "ASDPOCS": {**_LEAP_ITER, **_LEAP_SUBSETS, "numTV": _p(_INT1, 1), "filters": _LEAP_FILTERS, **_LEAP_NONNEG},
        "LS": {**_LEAP_ITER, **_LEAP_PRECOND, **_LEAP_NONNEG_LS},
        "WLS": {**_LEAP_ITER, **_LEAP_W, **_LEAP_PRECOND, **_LEAP_NONNEG_LS},
        "RLS": {**_LEAP_ITER, "filters": _LEAP_FILTERS, **_LEAP_PRECOND, **_LEAP_NONNEG_LS},
        "RWLS": {**_LEAP_ITER, "filters": _LEAP_FILTERS, **_LEAP_W, **_LEAP_PRECOND, **_LEAP_NONNEG_LS},
        "DLS": {**_LEAP_ITER, "preconditionerFWHM": _p(_NUM0, 1.0), "dimDeriv": _p({"enum": [1, 2]}, 2),
                **_LEAP_NONNEG},
        "RDLS": {**_LEAP_ITER, "filters": _LEAP_FILTERS, "preconditionerFWHM": _p(_NUM0, 1.0),
                 "dimDeriv": _p({"enum": [1, 2]}, 1), **_LEAP_NONNEG},
        "MLTR": {**_LEAP_ITER, **_LEAP_SUBSETS, "filters": _LEAP_FILTERS},
        "MLEM": {**_LEAP_ITER, "filters": _LEAP_FILTERS},
        "OSEM": {**_LEAP_ITER, **_LEAP_SUBSETS, "filters": _LEAP_FILTERS},
    },
}

# Defaults of the projection/volume options (from the LEAP function signatures)
OPTION_DEFAULTS = {
    "Corrections": {"Outlier correction": {"threshold": 0.03, "windowSize": 3},
                    "Bad pixel correction": {"badPixelMap": "", "windowSize": 3}},
    "RingArtifacts": {"Fast": {"delta": 0.01, "beta": 1000.0, "numIter": 30, "maxChange": 0.05},
                      "Median": {"threshold": 0.0, "windowSize": 5, "numIter": 1},
                      "Robust": {"delta": 0.01, "beta": 10.0, "numIter": 30}},
    "Deblur": {"FourierDeconv": {"c": 1.0, "WienerParam": 0.0}, "RichardsonLucy": {"c": 1.0, "numIter": 10}},
    "Dictionary": {t: {"N_max": 6, "do3D": False, "sparsityThreshold": 8, "epsilon": 0.0}
                   for t in ["Discrete cosine transform", "Legendre"]},
    "MetalArtifacts": {},
}
OPTION_INTEGER_KEYS = {"windowSize", "numIter", "N_max", "sparsityThreshold"}

# Algorithms that only work for some system geometries.
ALGORITHM_GEOMETRIES = {("LEAP", "BPF"): ["Parallel beam"]}
# Geometries a library can handle.
LIBRARY_GEOMETRIES = {"LEAP": IMPLEMENTED_GEOMETRIES}
# Analytic (filtered back-projection) algorithms: they reconstruct z-slabs independently.
ANALYTIC_ALGORITHMS = {("LEAP", "FBP"), ("LEAP", "BPF")}


def algorithms_for(library, geometry=None):
    """Display names of the algorithms the library offers (for the given system geometry)."""
    names = list(ALGORITHM_PARAMETERS.get(library, {}))
    if geometry is None:
        return names
    return [a for a in names if geometry in ALGORITHM_GEOMETRIES.get((library, a), SYSTEM_GEOMETRIES)]


def default_algorithm_parameters(library, algorithm):
    return {k: copy.deepcopy(v["default"]) for k, v in ALGORITHM_PARAMETERS[library][algorithm].items()}


# ----------------------------------------------------------------------------------------------------------------------
# JSON Schema
# ----------------------------------------------------------------------------------------------------------------------
def _obj(properties, required=None, additional=False, description=None):
    out = {"type": "object", "properties": properties, "additionalProperties": additional,
           "required": list(properties) if required is None else required}
    if description:
        out["description"] = description
    return out


def _arr(item, n=None, min_items=None, description=None):
    out = {"type": "array", "items": item}
    if n is not None:
        out["minItems"] = out["maxItems"] = n
    if min_items is not None:
        out["minItems"] = min_items
    if description:
        out["description"] = description
    return out


def _nullable_enum(values):
    return {"enum": [None] + list(values)}


_EMPTY = {"type": "object", "maxProperties": 0}
_CLAMP = {"oneOf": [_EMPTY, _obj({"Type": {"enum": CLAMPING_TYPES}, "Value": _NUM})]}
_POS = {"type": "number", "exclusiveMinimum": 0}


def _algorithm_schema():
    branches = []
    for lib, algs in ALGORITHM_PARAMETERS.items():
        for alg, params in algs.items():
            props = {k: {kk: vv for kk, vv in v.items() if kk != "description"} for k, v in params.items()}
            branches.append({"if": {"properties": {"Library": {"const": lib},
                                                   "Algorithm": {"properties": {"Type": {"const": alg}}}}},
                             "then": {"properties": {"Algorithm": {"properties": {
                                 "Parameters": _obj(props, required=[])}}}}})
    return branches


def json_schema():
    """The JSON Schema (draft 2020-12) of a reconstruction file."""
    all_algorithms = sorted({a for algs in ALGORITHM_PARAMETERS.values() for a in algs})
    approach = _obj({
        "SystemGeometry": {"enum": SYSTEM_GEOMETRIES},
        "Library": {"enum": LIBRARIES},
        "Algorithm": _obj({"Type": {"enum": all_algorithms}, "Parameters": {"type": "object"}}),
        "Log": {"type": "boolean", "description": "true: projections are intensities and are converted to "
                                                  "attenuation (-log); false: projections already are attenuation"},
    })
    approach["allOf"] = _algorithm_schema()
    files = _obj({
        "Angles": {"enum": ANGLE_MODES},
        "Files": _arr({"type": "string"}, min_items=1, description="Projection files relative to RootPath"),
        "RootPath": {"type": "string"},
        "ProjectionSkip": {"type": "integer", "minimum": 0, "description": "Use every (n+1)-th projection"},
        "Sorting": {"enum": SORTING_MODES, "description": "How the file list was sorted (informational)"},
        "FileFormat": {"enum": FILE_FORMATS},
        "Mirror": _arr({"enum": MIRROR_AXES}),
        "DataType": {"enum": INPUT_DATA_TYPES, "description": "Raw files only"},
        "Endian": {"enum": ENDIANS, "description": "Raw files only"},
        "IgnoreBorderPixels": {"type": "integer", "minimum": 0, "description": "Not implemented yet, must be 0"},
        "Orientation": {"enum": ORIENTATIONS, "description": "Not implemented yet, must be YZ"},
        "HeaderSkip": {"type": "integer", "minimum": 0, "description": "Raw files only [bytes]"},
        "ProjectionSmoothing": _nullable_enum(SMOOTHING_LEVELS),
        "angles_range": _arr(_NUM, n=3, description="[start, stop, step] in degrees (stop excluded)"),
        "angles_file": {"type": "string", "description": "Text file with one angle [deg] per projection"},
    }, required=["Angles", "Files", "RootPath", "ProjectionSkip", "FileFormat", "Mirror", "DataType", "Endian",
                 "HeaderSkip", "ProjectionSmoothing"])
    calibration = _obj({
        "Type": _nullable_enum(CALIBRATION_TYPES),
        "Filters": {"type": "object", "additionalProperties": {"type": "string"},
                    "propertyNames": {"pattern": r"^-?\d+(\.\d+)?$"},
                    "description": "Thickness -> file. \"0\" = bright (open beam), \"-1\" = dark, other keys = "
                                   "filter thickness [mm] (BHC)"},
    })
    geometry = _obj({
        "voxels_xyz": _arr({"type": "integer", "minimum": 1}, n=3,
                           description="Nominal full volume size (informational; the ROI defines the volume)"),
        "pixels_yz": _arr({"type": "integer", "minimum": 1}, n=2,
                          description="Detector size in pixels [horizontal, vertical]"),
        "projection_size": {"enum": PROJECTION_SIZE_MODES,
                            "description": "detector_size is the whole detector or one pixel"},
        "detector_size": _arr(_POS, n=2, description="[horizontal, vertical] in mm"),
        "sod": _POS,
        "sd_od_text": {"enum": SD_OD_MODES, "description": "What sd_od measures"},
        "sd_od": _POS,
        "h_offset": _NUM, "h_offset_u": {"enum": LENGTH_UNITS},
        "v_offset": _NUM, "v_offset_u": {"enum": LENGTH_UNITS},
        "rot_offset": {"type": "number", "description": "Rotation axis offset (LEAP tau) [mm]"},
        "tilt": {"type": "number", "description": "Detector tilt around the optical axis [deg]"},
        "AngularOffset": {"type": "number", "description": "[deg]"},
        "AngularSection": {"type": "number", "exclusiveMinimum": 0,
                           "description": "Angular range of equispaced projections [deg]; at most 360 except for "
                                          "helical scans (several turns)"},
        "HelicalPitch": {"type": "number",
                         "description": "Helix cone beam: feed of the object along the rotation axis per turn "
                                        "[mm/360 deg]. Positive: later projections see higher slices (+z)"},
        "RotationDirection": {"enum": ROTATION_DIRECTIONS},
        "FOV": _obj({"Value": _NUM, "Unit": {"enum": LENGTH_UNITS}},
                    description="Enlargement of the field-of-view diameter, measured on the detector"),
        "Manual": {"oneOf": [_EMPTY, _obj({"Size": _arr(_POS, n=3, description="Volume size [mm]"),
                                           "Offset": _arr(_NUM, n=3, description="Volume centre [mm]")})],
                   "description": "{} = volume from Result.ROI"},
    })

    def option(types, params):
        branches = [_obj({"Type": {"const": None}})]
        for t in types:
            branches.append(_obj({"Type": {"const": t}, **params.get(t, {})}))
        return {"oneOf": branches}

    options = _obj({
        "Corrections": option(CORRECTION_TYPES, {
            "Outlier correction": {"threshold": _NUM0, "windowSize": _INT1},
            "Bad pixel correction": {"badPixelMap": {"type": "string"}, "windowSize": _INT1}}),
        "RingArtifacts": option(RING_ARTIFACT_TYPES, {
            "Fast": {"delta": _NUM0, "beta": _NUM0, "numIter": _INT1, "maxChange": _NUM0},
            "Median": {"threshold": _NUM0, "windowSize": _INT1, "numIter": _INT1},
            "Robust": {"delta": _NUM0, "beta": _NUM0, "numIter": _INT1}}),
        "Deblur": option(DEBLUR_TYPES, {
            "FourierDeconv": {"c": _NUM0, "WienerParam": _NUM0},
            "RichardsonLucy": {"c": _NUM0, "numIter": _INT1}}),
        "Dictionary": option(DICTIONARY_TYPES, {t: {"N_max": _INT1, "do3D": _BOOL, "sparsityThreshold": _INT1,
                                                    "epsilon": _NUM0} for t in DICTIONARY_TYPES}),
        "MetalArtifacts": option([], {}),
    })
    roi_pair = _arr({"type": "integer", "minimum": 0}, n=2)
    result = _obj({
        "ROI": _obj({"x": roi_pair, "y": roi_pair, "z": roi_pair},
                    description="Reconstructed region in voxels of the default grid (pixels_yz, VoxelSize)"),
        "VoxelSize": _arr(_POS, n=3, description="[x, y, z] in mm; LEAP requires x == y"),
        "Binning": {"enum": BINNING_MODES, "description": "Not implemented yet, must be None"},
        "ProjectionSkip": _arr({"type": "integer", "minimum": 0}, n=2,
                               description="Not implemented yet, must be [0, 0]"),
        "Import": {"enum": IMPORT_MODES},
        "DataType": {"enum": OUTPUT_DATA_TYPES},
        "TempFolder": {"type": "string", "description": "Folder for the written slices (empty = new temp folder)"},
        "Cleanup": {"type": "boolean", "description": "Delete written slices after importing them"},
        "HighClamping": _CLAMP,
        "LowClamping": _CLAMP,
        "ProjectionsMemory": {"type": "string", "description": "Informational"},
        "ReconstructionMemory": {"type": "string", "description": "Informational"},
    }, required=["ROI", "VoxelSize", "Import", "DataType", "TempFolder", "HighClamping", "LowClamping"])
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://rekosoft/reconstruction.schema.json",
        "title": "RekoSoft reconstruction",
        "type": "object",
        "additionalProperties": False,
        "required": ["SchemaVersion", "Approach", "Files", "Calibration", "Geometry", "Options", "Result"],
        "properties": {"SchemaVersion": {"const": SCHEMA_VERSION}, "Approach": approach, "Files": files,
                       "Calibration": calibration, "Geometry": geometry, "Options": options, "Result": result},
    }


# ----------------------------------------------------------------------------------------------------------------------
# Minimal JSON Schema validator (the subset used above; no third-party dependency)
# ----------------------------------------------------------------------------------------------------------------------
_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(value, t):
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool) or (
                isinstance(value, float) and value.is_integer())
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return isinstance(value, _TYPES[t])


def _validate(value, schema, path, errors):
    def err(msg):
        errors.append(f"{path or '<root>'}: {msg}")

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, t) for t in types):
            return err(f"expected {' or '.join(types)}, got {json.dumps(value)[:60]}")
    if "const" in schema and value != schema["const"]:
        return err(f"must be {json.dumps(schema['const'])}, got {json.dumps(value)[:60]}")
    if "enum" in schema and value not in schema["enum"]:
        return err(f"{json.dumps(value)[:60]} is not one of {json.dumps(schema['enum'])}")
    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:
            err(f"{value} < minimum {schema['minimum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            err(f"{value} must be > {schema['exclusiveMinimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            err(f"{value} > maximum {schema['maximum']}")
    if isinstance(value, dict):
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            err(f"must have at most {schema['maxProperties']} entries")
        for key in schema.get("required", []):
            if key not in value:
                err(f"missing required key '{key}'")
        props = schema.get("properties", {})
        for key, item in value.items():
            if "propertyNames" in schema and not re.match(schema["propertyNames"]["pattern"], key):
                err(f"invalid key '{key}'")
            if key in props:
                _validate(item, props[key], f"{path}.{key}" if path else key, errors)
            elif schema.get("additionalProperties") is False:
                err(f"unknown key '{key}'")
            elif isinstance(schema.get("additionalProperties"), dict):
                _validate(item, schema["additionalProperties"], f"{path}.{key}", errors)
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            err(f"needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            err(f"needs at most {schema['maxItems']} items")
        prefix = schema.get("prefixItems", [])
        for i, item in enumerate(value):
            sub = prefix[i] if i < len(prefix) else schema.get("items")
            if sub is not None:
                _validate(item, sub, f"{path}[{i}]", errors)
    if "oneOf" in schema and isinstance(value, dict) and "Type" in value and all(
            "const" in b.get("properties", {}).get("Type", {}) for b in schema["oneOf"]):
        # Discriminated by "Type": report the errors of the matching alternative
        branch = next((b for b in schema["oneOf"] if b["properties"]["Type"]["const"] == value["Type"]), None)
        if branch is None:
            types = [b["properties"]["Type"]["const"] for b in schema["oneOf"]]
            err(f"Type {json.dumps(value['Type'])} is not one of {json.dumps(types)}")
        else:
            _validate(value, branch, path, errors)
    elif "oneOf" in schema:
        results = []
        for branch in schema["oneOf"]:
            branch_errors = []
            _validate(value, branch, path, branch_errors)
            results.append(branch_errors)
        if sum(1 for r in results if not r) != 1:
            best = min(results, key=len)
            errors.extend(best or [f"{path}: matches several alternatives"])
    for branch in schema.get("allOf", []):
        if "if" in branch:
            probe = []
            _validate(value, branch["if"], path, probe)
            if not probe:
                _validate(value, branch["then"], path, errors)
        else:
            _validate(value, branch, path, errors)


def schema_errors(config):
    errors = []
    _validate(config, json_schema(), "", errors)
    return errors


# ----------------------------------------------------------------------------------------------------------------------
# Defaults and migration
# ----------------------------------------------------------------------------------------------------------------------
def default_config():
    return {
        "SchemaVersion": SCHEMA_VERSION,
        "Approach": {"SystemGeometry": "Cone beam", "Library": "LEAP",
                     "Algorithm": {"Type": "FBP", "Parameters": default_algorithm_parameters("LEAP", "FBP")},
                     "Log": True},
        "Files": {"Angles": ANGLE_MODES[0], "Files": [], "RootPath": "", "ProjectionSkip": 0, "Sorting": "Unsorted",
                  "FileFormat": "TIFF", "Mirror": [], "DataType": "16 bit unsigned", "Endian": "Little",
                  "IgnoreBorderPixels": 0, "Orientation": "YZ", "HeaderSkip": 0, "ProjectionSmoothing": None},
        "Calibration": {"Type": None, "Filters": {}},
        "Geometry": {"voxels_xyz": [1024, 1024, 1024], "pixels_yz": [1024, 1024], "projection_size": "detector",
                     "detector_size": [100.0, 100.0], "sod": 100.0, "sd_od_text": "source - detector",
                     "sd_od": 1000.0, "h_offset": 0.0, "h_offset_u": "px", "v_offset": 0.0, "v_offset_u": "px",
                     "rot_offset": 0.0, "tilt": 0.0, "AngularOffset": 0.0, "AngularSection": 360.0, "HelicalPitch": 0.0,
                     "RotationDirection": "Counterclockwise", "FOV": {"Value": 0.0, "Unit": "mm"}, "Manual": {}},
        "Options": {k: {"Type": None} for k in ["Corrections", "RingArtifacts", "Deblur", "Dictionary",
                                                "MetalArtifacts"]},
        "Result": {"ROI": {"x": [0, 1024], "y": [0, 1024], "z": [0, 1024]}, "VoxelSize": [0.01, 0.01, 0.01],
                   "Binning": "None", "ProjectionSkip": [0, 0], "Import": "Write to disk", "DataType": "32 bit float",
                   "TempFolder": "", "Cleanup": False, "HighClamping": {}, "LowClamping": {}},
    }


def _fill_defaults(target, defaults):
    for key, value in defaults.items():
        if key not in target:
            target[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(target[key], dict) and value and key not in ("Filters",):
            _fill_defaults(target[key], value)


def _canonical(name, choices):
    """Case/separator-insensitive lookup of a display name."""
    norm = lambda s: str(s).lower().replace("-", "").replace("_", "").replace(" ", "")
    for c in choices:
        if norm(c) == norm(name):
            return c
    return name


def migrate(config):
    """
    Upgrades an older (unversioned) reconstruction JSON to the current schema, in a copy.
    Returns (config, notes) where notes describe what was changed.
    """
    cfg = copy.deepcopy(config)
    notes = []
    version = cfg.get("SchemaVersion", 0)
    if version > SCHEMA_VERSION:
        raise ValueError(f"The file has schema version {version}; this program supports up to {SCHEMA_VERSION}.")
    if version < 1:
        notes.append("Upgraded an unversioned file to schema version 1.")
        approach = cfg.setdefault("Approach", {})
        lib = _canonical(approach.get("Library", "LEAP"), LIBRARIES)
        approach["Library"] = lib
        alg = approach.setdefault("Algorithm", {})
        alg["Type"] = _canonical(alg.get("Type", ""), ALGORITHM_PARAMETERS.get(lib, {}))
        params = alg.setdefault("Parameters", {})
        renames = {"precondiotionerFWHM": "preconditionerFWHM"}
        for old, new in renames.items():
            if old in params:
                params[new] = params.pop(old)
        if isinstance(params.get("rampFilter"), str):
            params["rampFilter"] = int(params["rampFilter"].split(" ")[0])
        if isinstance(params.get("dimDeriv"), str):
            params["dimDeriv"] = int(params["dimDeriv"])
        if params.get("W") == "":
            params["W"] = None
        if lib == "Astra" and alg["Type"] == "FDK" and str(params.get("filter", "")).lower() == "none":
            params["filter"] = "ram-lak"
            notes.append("ASTRA FDK filter 'None' replaced by 'ram-lak' (an unfiltered FDK is not a reconstruction).")
        for clamp in ("HighClamping", "LowClamping"):
            c = cfg.get("Result", {}).get(clamp, {})
            if c.get("Type") == "Percental":
                c["Type"] = "Percentile"
        cfg.get("Files", {}).pop("ProjectionsMemory", None)
        cfg["SchemaVersion"] = 1
    defaults = default_config()
    lib = cfg.get("Approach", {}).get("Library")
    alg = cfg.get("Approach", {}).get("Algorithm", {}).get("Type")
    if lib in ALGORITHM_PARAMETERS and alg in ALGORITHM_PARAMETERS[lib]:
        params = cfg["Approach"]["Algorithm"].setdefault("Parameters", {})
        for key, value in default_algorithm_parameters(lib, alg).items():
            if key not in params:
                params[key] = value
                notes.append(f"Approach.Algorithm.Parameters.{key} missing, using default {json.dumps(value)}.")
    defaults["Approach"].pop("Algorithm")
    _fill_defaults(cfg, defaults)
    return cfg, notes


# ----------------------------------------------------------------------------------------------------------------------
# Semantic validation (things a schema cannot express)
# ----------------------------------------------------------------------------------------------------------------------
def semantic_errors(cfg, check_files=True):
    """Returns (errors, warnings) for a schema-valid configuration."""
    errors, warnings = [], []
    approach, files, geometry, result = cfg["Approach"], cfg["Files"], cfg["Geometry"], cfg["Result"]
    lib, alg, geo = approach["Library"], approach["Algorithm"]["Type"], approach["SystemGeometry"]

    if alg not in ALGORITHM_PARAMETERS[lib]:
        errors.append(f"Approach.Algorithm.Type: '{alg}' is not a {lib} algorithm "
                      f"(available: {', '.join(ALGORITHM_PARAMETERS[lib])})")
    if geo not in IMPLEMENTED_GEOMETRIES:
        errors.append(f"Approach.SystemGeometry: '{geo}' is not implemented yet")
    elif geo not in LIBRARY_GEOMETRIES[lib]:
        errors.append(f"Approach.SystemGeometry: {lib} does not support '{geo}'")
    elif geo not in GUI_GEOMETRIES:
        warnings.append(f"Approach.SystemGeometry: '{geo}' is experimental (not available in the dialog)")
    allowed = ALGORITHM_GEOMETRIES.get((lib, alg))
    if allowed and geo not in allowed:
        errors.append(f"{lib} {alg} only works for: {', '.join(allowed)}")
    voxel = result["VoxelSize"]
    if not math.isclose(voxel[0], voxel[1], rel_tol=1e-6):
        errors.append("Result.VoxelSize: x and y voxel sizes must be equal")
    if approach["Algorithm"]["Parameters"].get("W") not in (None, ""):
        errors.append("Approach.Algorithm.Parameters.W: weight files are not supported yet; use null")

    for axis in "xyz":
        a, b = result["ROI"][axis]
        if b <= a:
            errors.append(f"Result.ROI.{axis}: end ({b}) must be greater than start ({a})")
    helical = geo in HELICAL_GEOMETRIES
    if helical:
        if geometry["HelicalPitch"] == 0:
            errors.append("Geometry.HelicalPitch must not be 0 for a helix cone beam scan")
        if (lib, alg) not in ANALYTIC_ALGORITHMS:
            warnings.append(f"{lib} {alg} reconstructs a helical scan in one piece over the whole scanned height "
                            "(all projections at once) and then cuts out the ROI; check that it fits in memory")
    else:
        if geometry.get("HelicalPitch", 0) != 0:
            warnings.append(f"Geometry.HelicalPitch is ignored for '{geo}'")
        if geometry["AngularSection"] > 360:
            errors.append("Geometry.AngularSection must be at most 360 deg (more turns need 'Helix cone beam')")
    num_z = geometry["pixels_yz"][1]
    if helical:
        try:
            from .geometry import default_grid_shape
            num_z = default_grid_shape(cfg)[2]
        except (OSError, ValueError, KeyError, ZeroDivisionError):
            num_z = None
    if num_z is not None and (result["ROI"]["z"][1] > num_z or result["ROI"]["z"][0] < 0):
        warnings.append(f"Result.ROI.z extends past the scanned height (0 - {num_z} slices)")

    if files["Angles"] == "Explicit from range" and "angles_range" not in files:
        errors.append("Files.angles_range is required for 'Explicit from range'")
    if files["Angles"] == "Explicit from file" and "angles_file" not in files:
        errors.append("Files.angles_file is required for 'Explicit from file'")
    n_used = len(files["Files"]) // (files["ProjectionSkip"] + 1)
    if n_used < 2:
        errors.append("Files: fewer than 2 projections remain after ProjectionSkip")
    if files["Angles"] == "Explicit from range" and "angles_range" in files:
        import numpy as np
        n_angles = len(np.arange(*files["angles_range"]))
        if n_angles != len(files["Files"]):
            errors.append(f"Files.angles_range gives {n_angles} angles for {len(files['Files'])} files")

    for key, default, what in (("IgnoreBorderPixels", 0, "Files.IgnoreBorderPixels"),
                               ("Orientation", "YZ", "Files.Orientation")):
        if files.get(key, default) != default:
            warnings.append(f"{what} is not implemented yet and is ignored")
    if result.get("Binning", "None") != "None":
        warnings.append("Result.Binning is not implemented yet and is ignored")
    if list(result.get("ProjectionSkip", [0, 0])) != [0, 0]:
        warnings.append("Result.ProjectionSkip is not implemented yet and is ignored")
    for clamp in ("HighClamping", "LowClamping"):
        c = result[clamp]
        if c.get("Type") == "Percentile" and not 0 <= c["Value"] <= 100:
            errors.append(f"Result.{clamp}.Value: a percentile must be within [0, 100]")
    if result["HighClamping"] and result["LowClamping"] and \
            result["HighClamping"]["Type"] == result["LowClamping"]["Type"] == "Absolute" and \
            result["HighClamping"]["Value"] <= result["LowClamping"]["Value"]:
        errors.append("Result: high clamping must be above low clamping")

    cal = cfg["Calibration"]
    needed = {"Bright": ["0"], "FF": ["0", "-1"], "BHC": ["0", "-1"]}.get(cal["Type"], [])
    for key in needed:
        if not cal["Filters"].get(key):
            errors.append(f"Calibration.Filters.\"{key}\" ({'bright' if key == '0' else 'dark'} file) is required "
                          f"for calibration type {cal['Type']}")
    if cal["Type"] == "BHC" and len([k for k in cal["Filters"] if float(k) > 0]) < 1:
        errors.append("Calibration: BHC needs at least one filter (thickness > 0)")

    if check_files:
        missing = [f for f in files["Files"] if not os.path.isfile(os.path.join(files["RootPath"], f))]
        if missing:
            errors.append(f"Files: {len(missing)} of {len(files['Files'])} projection files not found "
                          f"(first: {os.path.join(files['RootPath'], missing[0])})")
        for key, path in cal["Filters"].items():
            if path and not os.path.isfile(path):
                errors.append(f"Calibration.Filters.\"{key}\": file not found: {path}")
        if files["Angles"] == "Explicit from file" and files.get("angles_file") and \
                not os.path.isfile(files["angles_file"]):
            errors.append(f"Files.angles_file not found: {files['angles_file']}")
        bpm = cfg["Options"]["Corrections"].get("badPixelMap")
        if bpm and not os.path.isfile(bpm):
            errors.append(f"Options.Corrections.badPixelMap not found: {bpm}")
    return errors, warnings


NEEDS_REKOSOFT = "needs the full RekoSoft (https://github.com/LabTelc/RecoSoft); this standalone version runs LEAP only"


def unsupported_errors(config):
    """Features of RekoSoft's format that this standalone version cannot run."""
    errors = []
    lib = config.get("Approach", {}).get("Library")
    if lib not in SUPPORTED_LIBRARIES:
        errors.append(f"Approach.Library {lib!r} {NEEDS_REKOSOFT}; use \"LEAP\" (e.g. FBP instead of FDK)")
    if config.get("Calibration", {}).get("Type") == "BHC":
        errors.append(f"Calibration.Type \"BHC\" (beam-hardening calibration) {NEEDS_REKOSOFT}")
    options = config.get("Options", {})
    for key in ("Dictionary", "MetalArtifacts"):
        if (options.get(key) or {}).get("Type") is not None:
            errors.append(f"Options.{key} {NEEDS_REKOSOFT}; set its Type to null")
    if config.get("Files", {}).get("FileFormat") == "RAW":
        errors.append(f"Files.FileFormat \"RAW\" (EZRT raw) {NEEDS_REKOSOFT}; plain raw data is \"Raw\"")
    return errors


def validate(config, check_files=True):
    """Returns (errors, warnings). The configuration must already be migrated."""
    errors = unsupported_errors(config)
    if errors:
        return errors, []
    errors = schema_errors(config)
    if errors:
        return errors, []
    return semantic_errors(config, check_files=check_files)


# ----------------------------------------------------------------------------------------------------------------------
# File I/O
# ----------------------------------------------------------------------------------------------------------------------
class ConfigError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("Invalid reconstruction configuration:\n  " + "\n  ".join(self.errors))


def load_config(path, check_files=True):
    """Loads, migrates and validates a reconstruction JSON. Returns (config, warnings); raises ConfigError."""
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    cfg, notes = migrate(raw)
    errors, warnings = validate(cfg, check_files=check_files)
    if errors:
        raise ConfigError(errors)
    return cfg, notes + warnings


def save_config(config, path):
    cfg = copy.deepcopy(config)
    cfg["SchemaVersion"] = SCHEMA_VERSION
    ordered = {"SchemaVersion": SCHEMA_VERSION, **{k: v for k, v in cfg.items() if k != "SchemaVersion"}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ordered, f, indent=4)
