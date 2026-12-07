# LEAP directly from Python

Read this only when the user wants their own LEAP script instead of the bundled pipeline (`scripts/reconstruct.py`).
The pipeline's own LEAP code is in `scripts/leaprecon/geometry.py` (geometry from the JSON) and
`scripts/leaprecon/pipeline.py` (`run_leap_algorithm`, `plan_slabs`); copy its conventions rather than reinventing them.
Signatures below are those of the installed LEAP (1.26); check with `inspect.signature` if the version differs.

## Data layout and units

- Projections `g`: float32, C-contiguous, shape `[numAngles, numRows, numCols]`, **attenuation** (line integrals):
  `g = -log((I - dark) / (bright - dark))`. Raw intensities give garbage.
- Volume `f`: float32, shape `[numZ, numY, numX]`, attenuation coefficient in 1/mm.
- Lengths in mm; angles `phis` in **degrees**, one per projection, in projection order.
- `centerRow`/`centerCol` are in pixels, measured from the first row/column; the detector centre is
  `(n - 1) / 2`.

## Geometry

```python
import numpy as np
from leapctype import tomographicModels

leapct = tomographicModels()
phis = leapct.setAngleArray(numAngles, 360.0)            # or your own degrees array
leapct.set_conebeam(numAngles, numRows, numCols, pixelHeight, pixelWidth,
                    centerRow, centerCol, phis, sod, sdd,
                    tau=0.0, helicalPitch=0.0, tiltAngle=0.0)
leapct.set_default_volume()                               # or set_volume(numX, numY, numZ, voxelWidth,
                                                          #   voxelHeight, offsetX, offsetY, offsetZ)
leapct.print_parameters()
leapct.sketch_system()                                    # matplotlib drawing: check before reconstructing
```

- `helicalPitch` is in **mm per radian** (the pipeline converts the JSON's mm/turn: pitch / 2π, sign by the angle order).
  LEAP centres the helix on the angle array, so removing views shifts the modelled source along z
  (see `restrict_helical_views` in `leaprecon/geometry.py`).
- Rotation direction: the pipeline passes reversed angles for counterclockwise scans (`get_angles_from_parameters`).
- Other geometries: `set_parallelbeam(numAngles, numRows, numCols, pixelHeight, pixelWidth, centerRow, centerCol,
  phis)`, `set_fanbeam(..., sod, sdd, tau)`, `set_modularbeam(...)`; curved detector: `set_curvedDetector()`.

## Reconstruction

```python
f = leapct.allocate_volume()
leapct.set_rampFilter(2)          # FBP filter order: 2 Shepp-Logan ... 12 Ram-Lak
leapct.set_offsetScan(False)      # half-fan scans
leapct.set_truncatedScan(False)
leapct.FBP(g, f)

leapct.SIRT(g, f, numIter, mask=None)
leapct.RWLS(g, f, numIter, filters=None, W=None, preconditioner=None, nonnegativityConstraint=True)
leapct.ASDPOCS(g, f, numIter, numSubsets, numTV, filters=None, mask=None, nonnegativityConstraint=True)
leapct.MLEM(g, f, numIter, filters=None, mask=None)       # also OSEM, MLTR, SART, LS, WLS, RLS, RDLS
```

Iterative methods continue from the `f` they get (start from zeros, or from an FBP result to converge faster).

Regularisation filters:

```python
from leap_filter_sequence import filterSequence, TV, BlurFilter, MedianFilter
filters = filterSequence(1.0e0)                 # overall weight
filters.append(TV(leapct, delta=0.02 / 20.0, p=1.0))
leapct.RWLS(g, f, 50, filters=filters)
```

Available filter classes include `TV(delta, p, weight)`, `LpNorm(delta, p, weight, FWHM)`, `BlurFilter(FWHM)`,
`MedianFilter(threshold, windowSize)`, `BilateralFilter(spatialFWHM, intensityFWHM)`, `histogramSparsity(mus)`.

## Geometry estimation and helpers

```python
leapct.find_centerCol(g)             # sets centerCol from the data (uses the central rows)
leapct.estimate_tilt(g)              # sets the tilt angle
rows = leapct.rowRangeNeededForBackprojection()   # rows the current volume needs (axial scans only)
leapct.project(g, f); leapct.backproject(g, f)    # forward/back projection, e.g. to simulate data
leapct.set_GPU(0); leapct.set_GPUs([0, 1])
```

## Memory

A volume of `numX × numY × numZ` float32 needs 4 bytes per voxel on the GPU and in RAM, the projections
`4 × numAngles × numRows × numCols` bytes. For data larger than the GPU, reconstruct z-slabs: set the volume to the
slab (`set_volume(..., offsetZ=...)`), restrict the detector rows to `rowRangeNeededForBackprojection()`
(adjusting `centerRow`), and reconstruct each slab — this is what `plan_slabs` in `leaprecon/pipeline.py` does.
