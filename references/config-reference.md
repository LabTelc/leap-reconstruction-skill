# Reconstruction JSON (schema version 1)

A reconstruction JSON fully describes a reconstruction. The format is RekoSoft's
(https://github.com/LabTelc/RecoSoft): a file written here opens in the RekoSoft GUI ("Load parameters") and a file
saved by the GUI ("Save parameters") runs here, as long as it uses what this LEAP-only version supports.

```
python scripts/reconstruct.py settings.json -o D:/output
python scripts/reconstruct.py settings.json --validate-only
python scripts/reconstruct.py settings.json --set Approach.Algorithm.Parameters.numIter=50 --dtype "16 bit unsigned"
python scripts/reconstruct.py --print-schema        # the JSON schema, with every algorithm's parameters and defaults
```

The single source of truth is `scripts/leaprecon/config.py` (enums, algorithm parameters with defaults, the JSON
schema, semantic validation, migration of older files). Files without `SchemaVersion` (saved by RekoSoft before
version 1) are migrated on load: old names are corrected (`precondiotionerFWHM`, `Percental`, `rampFilter`
"2 (Shepp-Logan)"), and missing values get their defaults; the notes are logged.

**Needs the full RekoSoft** (reported as an error here): `Library` `TIGRE`/`Astra`, `Calibration.Type` `BHC`,
`Options.Dictionary`, `Options.MetalArtifacts`, `Files.FileFormat` `RAW` (EZRT). Use LEAP equivalents: FBP instead of
FDK, an iterative LEAP algorithm instead of TIGRE/ASTRA ones.

## Conventions
- Detector pairs (`pixels_yz`, `detector_size`) are `[horizontal (columns), vertical (rows)]`.
- `Result.ROI` is in voxels of the default grid: as many voxels as the detector has pixels (horizontal for x and y,
  vertical for z), centred on the rotation axis. y is counted from the top, as in a projection. For a helix the grid
  is taller: detector rows plus the object travel during the scan (`HelicalPitch` x turns / voxel z), so it covers
  every slice some projection sees; slices near both ends are seen from less than 180 deg.
- Lengths are in mm, angles in degrees.
- Relative paths: projection files are relative to `Files.RootPath`. `reconstruct.py` resolves a relative
  `RootPath`, angle file, calibration file, bad pixel map and `Result.TempFolder` against the directory of the JSON
  file. (RekoSoft's own CLI resolves a relative `TempFolder` against the current directory instead: prefer absolute
  output paths in files shared with RekoSoft.)

## Top level
| Key | Type | |
|---|---|---|
| `SchemaVersion` | integer | `1` |
| `Approach`, `Files`, `Calibration`, `Geometry`, `Options`, `Result` | object | see below |

## Approach
| Key | Values |
|---|---|
| `SystemGeometry` | `Cone beam`, `Helix cone beam` (implemented). `Laminography`, `Modular`, `Parallel beam`, `Fan beam` are reserved and rejected by the validation |
| `Library` | `LEAP` (RekoSoft also has `TIGRE`, `Astra`) |
| `Algorithm.Type` | `FBP`, `BPF` (parallel beam only), `SIRT`, `SART`, `ASDPOCS`, `LS`, `WLS`, `RLS`, `RWLS`, `DLS`, `RDLS`, `MLTR`, `MLEM`, `OSEM` |
| `Algorithm.Parameters` | object, algorithm specific (see `--print-schema`). Missing parameters get their defaults. FBP: `{"rampFilter": 2, "offsetScan": false, "truncatedScan": false}`; iterative: `numIter`, and depending on the algorithm `numSubsets`, `numTV`, `filters`, `preconditioner`, `nonnegativityConstraint`, `preconditionerFWHM`, `dimDeriv` |
| `Log` | `true`: the projections are intensities and are converted to attenuation (`-log(I)` after Bright/FF calibration, `-log(I/max)` without calibration). `false`: the projections already are attenuation |

Regularisation `filters` (RWLS, RLS, RDLS, ASDPOCS, MLEM, OSEM, MLTR): `[weight, {"name": "<class>", <kwargs>}, ...]`
with the classes of LEAP's `leap_filter_sequence` (e.g. `{"name": "TV", "delta": 0.001}`, `BlurFilter` `FWHM`,
`MedianFilter` `threshold`/`windowSize`); `[0.0]` = none.

Helix cone beam: LEAP FBP is exact for a helix and is computed slab by slab, each slab with only the projections that
see it. Iterative algorithms reconstruct the whole scanned height in one piece (otherwise the attenuation of the
cut-off slices corrupts the ROI) and then cut out the ROI, so they need memory for that whole height.

Notes: LEAP's `W` (weights file) is not supported and must be `null`. LS/WLS/RLS/RWLS default to
`nonnegativityConstraint: true` (without it they diverge).

## Files
| Key | Values |
|---|---|
| `Angles` | `Equispaced (implicit) projection files` (one projection per file over `Geometry.AngularSection`), `Explicit from range`, `Explicit from file` |
| `angles_range` | `[start, stop, step]` in degrees (numpy `arange`); required for `Explicit from range` |
| `angles_file` | text file, one angle per line (whitespace/comma separated, `#` comments); required for `Explicit from file` |
| `Files` | list of projection file names, relative to `RootPath`, in acquisition order |
| `RootPath` | directory of the projections |
| `ProjectionSkip` | integer ≥ 0: use every (skip+1)-th projection (applied after the angles are assigned) |
| `Sorting` | `Unsorted`, `Alphabetic`, `Canonic`, `Numbers`, `Reverse` (information only; `Files` is already in order) |
| `FileFormat` | `Raw`, `Raw (GZip)`, `TIFF`, `BMP`, `JPEG`, `PNG` (RekoSoft also `RAW`) |
| `Mirror` | list of `Y` (horizontal flip), `Z` (vertical flip), `Brightness` (invert) |
| `DataType` | raw formats: `16 bit unsigned`, `16 bit signed`, `32 bit unsigned`, `32 bit signed`, `32 bit float`, `64 bit float` (image formats carry their own type) |
| `Endian` | raw formats: `Little`, `Big` |
| `HeaderSkip` | raw formats: bytes to skip |
| `ProjectionSmoothing` | `null`, `Low`, `Medium`, `High` (median 3, 5, 7 px) |
| `IgnoreBorderPixels`, `Orientation` | not implemented (warning when not 0 / `YZ`) |

## Calibration
| Key | Values |
|---|---|
| `Type` | `null`, `Bright` (I/bright), `FF` (flat field: (I-dark)/(bright-dark)) (RekoSoft also `BHC`) |
| `Filters` | `{"-1": dark file, "0": bright file}`. Bright needs `"0"`, FF needs `"-1"` and `"0"` |

## Geometry
| Key | Values |
|---|---|
| `pixels_yz` | detector pixels `[columns, rows]` |
| `voxels_xyz` | default volume `[x, y, z]` (informative; the volume comes from `Result`) |
| `projection_size` | `detector`: `detector_size` is the whole detector [mm]; `pixel`: `detector_size` is one pixel [mm] |
| `detector_size` | `[horizontal, vertical]` mm |
| `sod` | source - object (rotation axis) distance [mm] |
| `sd_od_text`, `sd_od` | `source - detector` or `object - detector` distance [mm] |
| `h_offset`, `h_offset_u` | horizontal detector offset (rotation axis position), unit `mm` or `px`; LEAP `centerCol = (numCols - 1) / 2 + h_offset` |
| `v_offset`, `v_offset_u` | vertical detector offset, unit `mm` or `px` |
| `rot_offset` | rotation axis offset [mm] (LEAP `tau`) |
| `tilt` | detector tilt [deg] |
| `AngularOffset` | angle of the first projection [deg] |
| `AngularSection` | angular range of equispaced projections [deg]; at most 360, except for a helix (e.g. 1080 for three turns) |
| `HelicalPitch` | helix cone beam: object feed along the rotation axis per 360° turn [mm]. Positive: later projections (in file order) see higher slices. Must not be 0 for a helix; ignored otherwise |
| `RotationDirection` | `Counterclockwise`, `Clockwise` |
| `FOV` | `{"Value": float, "Unit": "mm" or "px"}`, 0 = automatic; enlargement of the field-of-view diameter, measured on the detector |
| `Manual` | `{}` (use `Result.ROI`) or `{"Size": [x, y, z] mm, "Offset": [x, y, z] mm}` |

## Options
Every option is an object with `Type` (`null` = off) and the parameters of the type. Missing parameters get the
defaults below. They run on the attenuation projections, in this order: corrections, rings, deblur.

| Option | Type: parameters (defaults) |
|---|---|
| `Corrections` | `Outlier correction`: `threshold` 0.03, `windowSize` 3 · `Bad pixel correction`: `badPixelMap` (.tif/.npy of the full detector, non-zero = bad), `windowSize` 3 |
| `RingArtifacts` | `Fast`: `delta` 0.01, `beta` 1000, `numIter` 30, `maxChange` 0.05 · `Median`: `threshold` 0, `windowSize` 5, `numIter` 1 · `Robust`: `delta` 0.01, `beta` 10, `numIter` 30 |
| `Deblur` | `FourierDeconv`: `c` 1, `WienerParam` 0 · `RichardsonLucy`: `c` 1, `numIter` 10 |
| `Dictionary`, `MetalArtifacts` | only `null` here (dictionary denoising needs RekoSoft) |

## Result
| Key | Values |
|---|---|
| `ROI` | `{"x": [from, to], "y": [from, to], "z": [from, to]}` voxels of the default grid (see Conventions) |
| `VoxelSize` | `[x, y, z]` mm (x and y must be equal) |
| `Import` | GUI setting (`Write to disk`, `Write to disk and import`, `In memory`); here the slices are always written |
| `DataType` | `32 bit float`, `16 bit unsigned` (scaled from the clamping range to 0-65535) |
| `TempFolder` | output directory of the slices `slice_NNNN.tif`; empty = new temporary directory |
| `Cleanup` | GUI setting, ignored here |
| `HighClamping`, `LowClamping` | `{}` (volume max/min) or `{"Type": "Percentile" or "Absolute", "Value": float}` |
| `Binning`, `ProjectionSkip` | not implemented (warning when not `None` / `[0, 0]`) |
| `ProjectionsMemory`, `ReconstructionMemory` | informative, written by the GUI |

## Validation
`leaprecon.config.validate(cfg, check_files)` returns `(errors, warnings)`: features that need RekoSoft, schema
errors, then semantic checks (algorithm available for the geometry, angles consistent with the files, ROI and clamping
ranges, calibration files, existing files). `reconstruct.py` exits with code 2 on errors.
