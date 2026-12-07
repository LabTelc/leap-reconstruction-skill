---
name: leap-reconstruction
description: Reconstructs CT volumes from X-ray projections with the LEAP library, using a bundled pipeline driven by a reconstruction JSON (RekoSoft's format). Use it whenever the user wants to reconstruct a CT/micro-CT scan, turn a folder of projections into a volume or slices, write or fix a reconstruction JSON, find the centre of rotation or detector tilt, choose or tune a reconstruction algorithm (FBP, FDK, SIRT, RWLS, ASDPOCS, ...), reconstruct a helical scan, or diagnose artefacts (doubled edges, streaks, rings, cupping, blur) in a reconstruction — even if they don't mention LEAP or RekoSoft by name.
---

# CT reconstruction with LEAP

The skill bundles a LEAP reconstruction pipeline (`scripts/reconstruct.py` and the `scripts/leaprecon` package,
derived from RekoSoft) driven by one JSON file: loading and calibrating the projections, -log conversion,
corrections, geometry, ROI, chunked GPU reconstruction (also helical, and larger than RAM) and writing 16-bit or
float32 TIFF slices. Prefer it over hand-written LEAP scripts: it already handles the details that make ad-hoc
scripts wrong (angle order and rotation direction, detector centre conventions, helix offsets, memory). Write raw
LEAP code only when the user explicitly wants it, and then read `references/leap-python.md` first.

## Environment

- `<skill>` below is this skill's own directory (the base directory shown when the skill loads, e.g.
  `~/.claude/skills/leap-reconstruction`); use its absolute path. The scripts need nothing else from the skill folder
  and can run from any current directory (the data folder is a good one).
- Run them with the Python that has LEAP: by default the conda env `leap` from the README
  (`conda run -n leap python <skill>/scripts/...`). If that env does not exist, find the one where
  `python -c "import leapctype"` works, or ask the user; the README says how to install it.
- A CUDA GPU is needed for reconstruction and for the geometry estimation.
- For multi-line Python, write a script file rather than a shell heredoc (Git Bash mangles them on Windows).
- Reference for every JSON key: `references/config-reference.md`; the full schema with every algorithm's parameters
  and defaults: `python <skill>/scripts/reconstruct.py --print-schema`. Read the reference when you need a key that is
  not covered below.

## Workflow

### 1. Look at the data

```
python <skill>/scripts/new_config.py <projection folder> --inspect
```

This lists the projections (natural sort), image size and type, value range, dark/bright candidates and scanner
metadata files. Then establish the geometry. **Never guess geometry**: a wrong source-object or source-detector
distance or pixel size gives a plausible-looking but wrong (scaled, blurred) volume that nobody notices. Take it from
the scanner's metadata files in the folder (read them) or ask the user. You need:

| Needed | Notes |
|---|---|
| source - rotation axis distance (SOD) [mm] | |
| source - detector distance (SDD) [mm] | some scanners give object - detector instead; SDD = SOD + ODD |
| detector pixel size [mm] | after any hardware binning |
| angular range and direction | usually 360° (or 180° + fan angle); counterclockwise unless stated |
| helix only: pitch [mm per 360° turn] and number of turns | the angular range is turns × 360 |
| dark/bright (flat) images | used for flat-field correction if present |

If the images are already attenuation (line integrals, e.g. floats around 0..5), pass `--attenuation`. Without
bright images the intensities are normalised to the data's maximum (-log(I/max)); that is only right when every
projection shows unobstructed beam somewhere (air beside the object). If the object fills the detector, ask for flat
fields.

### 2. Write the JSON

```
python <skill>/scripts/new_config.py <folder> -o scan.json --sod 120 --sdd 800 --pixel 0.1
    [--angular-section 360] [--direction Counterclockwise|Clockwise] [--pitch 2.5] [--dark d.tif --bright b.tif]
    [--output-dir D:/recon/scan1]
```

It writes LEAP FBP over the full field of view with the natural voxel size (pixel / magnification), prints the
volume size (for a helix also the grid height) and validates the result. For a hand-written or edited JSON, check it with
`python <skill>/scripts/reconstruct.py scan.json --validate-only` (exit 2 = invalid; the messages say what to fix).

### 3. Find the centre of rotation

The most common cause of a bad reconstruction is the rotation axis not being where the geometry says (doubled edges
and half-moon arcs around features). Estimate it before the first real run:

```
python <skill>/scripts/estimate_geometry.py scan.json --write    # add --tilt if needed
```

It prints and stores `Geometry.h_offset` in pixels. Estimate the tilt only when the axis looks off in some slices
but not others (top vs bottom); it is usually 0.

**Helical scans:** LEAP's estimator is unreliable there. Find the centre with a sharpness sweep instead (or use it to
check any estimate you doubt):

```
python <skill>/scripts/sweep.py scan.json --param Geometry.h_offset --values -2 -1 0 1 2 --slab Z0 Z1
```

It reconstructs the slab once per value, prints a sharpness score per value and the best one, and writes a PNG per
value (`--write` stores the best in the JSON). Start coarse (steps of a few pixels), then refine around the best
(0.25-0.5 px). Look at the best PNG too: the score ranks, it does not prove.

### 4. Preview a few slices, look at them

Reconstruct a thin slab before the whole volume — seconds instead of minutes — and look at it:

```
python <skill>/scripts/reconstruct.py scan.json -o preview --set "Result.ROI.z=[Z0,Z1]"
python <skill>/scripts/inspect_volume.py preview
```

Choose Z0..Z1 (5-10 slices) inside the object, e.g. around the middle of the grid that `new_config.py` printed. For
a helix the grid is taller than the detector (rows + travel / voxel height), so the middle of the detector rows is
not the middle of the object. If the whole data set is small (a few hundred slices), simply reconstruct everything.
`-o` creates the output folder.

`inspect_volume.py` prints value statistics and writes `overview.png`: top row three axial slices (25/50/75 % of the
slab, or `--z`), bottom row a coronal and a sagittal section with slice 0 at the **bottom**. The grey window is taken
from the object, not the background (`--window LO HI` to override). Open it with the Read tool and judge it (see
Diagnosing). Iterate on the geometry and options with `--set` overrides (or `sweep.py` for one parameter) until the
preview is right, then write the changes into the JSON.

### 5. Full reconstruction

```
python <skill>/scripts/reconstruct.py scan.json -o <output folder> --log-file <output folder>/reconstruction.log
```

- Slices are written as `slice_NNNN.tif`; the effective configuration is saved next to them as
  `reconstruction.json`.
- 16-bit output (`--dtype "16 bit unsigned"`) is scaled from the clamping range to 0-65535; set
  `Result.LowClamping`/`HighClamping` to `{"Type": "Percentile", "Value": 0.1}` / `99.9` (or `Absolute`) so the
  material of interest is not crushed. Float32 keeps the attenuation values (1/mm).
- GPU out of memory: `--chunk-slices 32` (default 100). Projections and volume larger than RAM go to scratch files
  automatically (`--storage auto`).
- Spreading one reconstruction over several GPU computers is not part of this skill; RekoSoft
  (https://github.com/LabTelc/RecoSoft) does it with the same JSON.
- Exit codes: 0 done, 1 failed (the log says why), 2 invalid configuration, 130 cancelled.
- Long runs: start them in the background and report the output folder; check the log for "Progress".

Finish with `inspect_volume.py` on the output and report to the user: output folder, volume size and voxel size,
algorithm, value range, run time, and every assumption you made (geometry taken from where, estimated offset).

## Conventions that cause mistakes

- Detector pairs `pixels_yz` and `detector_size` are **[horizontal (columns), vertical (rows)]**.
- `Result.ROI` is in voxels of the default grid — as many voxels as detector pixels (columns for x and y, rows for
  z), centred on the rotation axis — not in millimetres. y counts from the top. For a helix the grid is taller by the
  object's travel. Shrink the ROI (and the reconstruction time) to the object.
- `Result.VoxelSize` [mm]: x and y must be equal. The natural size is pixel size × SOD / SDD; smaller voxels than
  that only interpolate.
- `Geometry.h_offset` with `h_offset_u: "px"` is the rotation-axis position relative to the detector centre in
  pixels (LEAP `centerCol = (numCols - 1) / 2 + h_offset`).
- `RotationDirection` reverses the angle order. A wrong direction mirrors the volume — with a wrong h_offset at the
  same time it can look like a centre problem.
- `Approach.Log: true` = the images are intensities (converted with -log after calibration). Calibration `Filters`
  keys: `"-1"` dark, `"0"` bright; `FF` needs both, `Bright` only `"0"`.
- Relative paths in the JSON (projections, calibration files, `Result.TempFolder`) are resolved against the JSON's
  folder by `reconstruct.py`.
- Helix: `HelicalPitch` is mm per turn, positive when later projections (file order) see higher slice indices,
  i.e. the source moves up relative to the sample — the sample (stage) moves **down** during the scan — whatever the
  rotation direction. Vendors' "up/down" and flipped detectors make the sign easy to get wrong, so unless it is
  certain, compare both signs on a preview slab:
  `sweep.py scan.json --param Geometry.HelicalPitch --values P -P --slab Z0 Z1`; the wrong sign gives sheared,
  doubled or repeating structures and a clearly lower score. The log prints LEAP's pitch in mm/rad, whose sign also
  includes the rotation direction (it is negative for a positive JSON pitch with counterclockwise rotation) — that
  is expected, not an error.
- LEAP FBP is exact for a helix; iterative algorithms reconstruct the whole scanned height in one piece (memory!).
- Only `Approach.Library: "LEAP"` runs here. A JSON from the RekoSoft GUI with TIGRE/ASTRA, `BHC` calibration or
  dictionary denoising is rejected with a message; switch it to a LEAP algorithm (FBP for FDK) or use RekoSoft.
  LEAP `W` weight files are not supported (leave `null`).

## Choosing the algorithm

| Situation | Choice |
|---|---|
| Normal scan, enough views (≈ π/2 × detector columns or more) | LEAP `FBP` (`rampFilter` 2 = Shepp-Logan, smoother; 12 = Ram-Lak, sharpest). Minutes, not hours |
| Detector shifted for a wider field of view (half-fan / offset scan) | FBP with `offsetScan: true` |
| Object wider than the detector | FBP with `truncatedScan: true` |
| Few views or noisy data | LEAP `RWLS` (20-50 iterations, `filters: [weight, {"name": "TV", "delta": ...}]`) or `ASDPOCS`; `SIRT` as a simple robust start. 10-100× slower than FBP: preview first |
| Helical scan | LEAP `FBP` |
| Low counts / photon starved | `MLTR` or `OSEM` |

LEAP regularisation `filters` is `[weight, {"name": "<filter class>", ...kwargs}]` with the classes of
`leap_filter_sequence` (`TV(delta, p)`, `BlurFilter(FWHM)`, `MedianFilter(threshold, windowSize)`, ...); see
`references/leap-python.md`. Change one parameter at a time on a preview slab:
`--set Approach.Algorithm.Type=RWLS --set Approach.Algorithm.Parameters.numIter=30` (other parameters get the
algorithm's defaults).

## Diagnosing a reconstruction

| Looks like | Usual cause | Fix |
|---|---|---|
| Doubled edges, half-moon arcs, features smeared into crescents | wrong centre of rotation | `estimate_geometry.py --write` (helix: `sweep.py --param Geometry.h_offset`); check `RotationDirection` |
| Arcs only at the top or bottom of the volume | detector tilt / vertical offset | `estimate_geometry.py --tilt` |
| Whole volume blurred or the wrong size | wrong SOD/SDD/pixel size | recheck the metadata; voxel size follows from them |
| Concentric rings | defective/miscalibrated detector pixels | `Options.RingArtifacts` (`Fast`), bad pixel map |
| Isolated bright/dark streaks | outlier pixels, metal | `Options.Corrections` `Outlier correction` |
| Bright rim, dark centre (cupping) | beam hardening | not corrected here: tell the user (RekoSoft's `BHC` calibration with filter images, or a pre-filtered/lower-kV scan) |
| Volume negative / inverted | `Log` wrong, or bright/dark swapped | check the value range of a projection |
| Strong noise, streaks between objects | too few views / photon noise | iterative algorithm with TV, or `rampFilter` 2 |
| Only part of the object, sharp circular cut | field of view or ROI too small | enlarge `Result.ROI`; `offsetScan`/`truncatedScan` |
| Helix: slices repeat or shear | pitch sign or value wrong | `sweep.py --param Geometry.HelicalPitch --values P -P`; recheck mm/turn |
| Unsure which value of any parameter is right | — | `sweep.py` over a few values on a preview slab, then look at the PNGs |

## RekoSoft GUI

The JSON is RekoSoft's format: it loads in the RekoSoft reconstruction dialog ("Load parameters"), and the dialog's
"Save parameters" writes one that runs here. Mention this when the user would rather tune parameters interactively
(previews of projections, sinograms and slices), or needs TIGRE/ASTRA, beam-hardening correction or distributed
reconstruction.
