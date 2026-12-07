"""
The reconstruction pipeline: projections -> corrections -> (chunked) LEAP reconstruction -> clamping -> export.

Derived from RekoSoft's tasks/reconstruction.py (LEAP part), tasks/corrections.py and
utils/chunked_percentile_histogram.py. `parameters` is a reconstruction JSON (config.py), already migrated,
validated and with absolute paths.
"""
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from tempfile import gettempdir, mkdtemp

import numpy as np

from .config import ANALYTIC_ALGORITHMS
from .geometry import crop_detector_rows, default_grid_shape, prepare_tm, restrict_helical_views, \
    used_projection_files
from .io import Cancellation, load_projections
from .storage import ScratchStorage

log = logging.getLogger(__name__)

DEFAULT_CHUNK_SLICES = 100


def _leap():
    """LEAP's model class and preprocessing functions (imported on first use: loading the GPU library is slow)."""
    import leapctype
    import leap_preprocessing_algorithms as pre
    return leapctype, pre


# ----------------------------------------------------------------------------------------------------------------------
# Projection-domain corrections. They run on the loaded detector rows; tm describes exactly those rows.
# ----------------------------------------------------------------------------------------------------------------------
def _apply_detector_deblur(tm, projections, parameters):
    """Detector deblur with an analytic approximation of a typical detector point-spread function."""
    deblur = parameters["Options"]["Deblur"]
    if deblur["Type"] is None:
        return
    _, pre = _leap()
    log.info("Detector deblur: %s", deblur)
    n_h1 = tm.optimalFFTsize(2 * tm.get_numRows())
    n_h2 = tm.optimalFFTsize(2 * tm.get_numCols())
    y = np.array(range(n_h1), dtype=np.float32) - n_h1 // 2
    y = y / np.max(y)
    x = np.array(range(n_h2), dtype=np.float32) - n_h2 // 2
    x = x / np.max(x)
    y, x = np.meshgrid(y, x, indexing="ij")
    c = deblur["c"]
    b = (c + 1.0 - 0.5 * (1.0 + c)) / c
    H = np.fft.fftshift((1.0 - b) + b / (1.0 + c * np.sqrt(x ** 2 + y ** 2)))
    if deblur["Type"] == "FourierDeconv":
        pre.detectorDeblur_FourierDeconv(tm, projections, H, WienerParam=deblur["WienerParam"],
                                         isAttenuationData=True)
    elif deblur["Type"] == "RichardsonLucy":
        pre.detectorDeblur_RichardsonLucy(tm, projections, H, numIter=deblur["numIter"], isAttenuationData=True)
    else:
        raise ValueError("Invalid deblur type: " + str(deblur["Type"]))


def _load_bad_pixel_map(path, row_range):
    """Bad pixel map (non-zero = bad) of the full detector, cropped to the loaded rows."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".tif", ".tiff"):
        import tifffile
        bpm = tifffile.imread(path)
    elif ext == ".npy":
        bpm = np.load(path)
    else:
        raise ValueError(f"Unsupported bad pixel map format '{ext}' (use .tif or .npy): {path}")
    return np.ascontiguousarray(bpm[row_range[0]:row_range[1]] != 0, dtype=np.float32)


def _apply_corrections(tm, projections, parameters, row_range):
    corrections = dict(parameters["Options"]["Corrections"])
    kind = corrections.pop("Type", None)
    if kind is None:
        return
    _, pre = _leap()
    log.info("%s: %s", kind, corrections)
    if kind == "Outlier correction":
        pre.outlierCorrection(tm, projections, threshold=corrections["threshold"],
                              windowSize=corrections["windowSize"], isAttenuationData=True)
    elif kind == "Bad pixel correction":
        bpm = _load_bad_pixel_map(corrections["badPixelMap"], row_range)
        pre.badPixelCorrection(tm, projections, badPixelMap=bpm, windowSize=corrections["windowSize"],
                               isAttenuationData=True)
    else:
        raise ValueError("Unknown correction: " + str(kind))


def _apply_ring_removal(tm, projections, parameters):
    rings = dict(parameters["Options"]["RingArtifacts"])
    kind = rings.pop("Type", None)
    if kind is None:
        return
    _, pre = _leap()
    log.info("Ring artifact reduction %s: %s", kind, rings)
    if kind == "Fast":
        pre.ringRemoval_fast(tm, projections, **rings)
    elif kind == "Median":
        pre.ringRemoval_median(tm, projections, **rings)
    elif kind == "Robust":
        pre.ringRemoval(tm, projections, **rings)
    else:
        raise ValueError("Unknown ring artifact removal algorithm: " + str(kind))


# ----------------------------------------------------------------------------------------------------------------------
# LEAP algorithms
# ----------------------------------------------------------------------------------------------------------------------
def leap_filters(tm, filters_params):
    """filters: [weight, {"name": <leap_filter_sequence class>, <kwargs>}, ...] -> filterSequence (or None)."""
    if not filters_params or len(filters_params) < 2:
        return None
    import leap_filter_sequence as lfs
    filters = lfs.filterSequence(filters_params[0])
    legacy_names = {"Azimuthal": "azimuthalFilter", "Blur": "BlurFilter", "Bilateral": "BilateralFilter",
                    "Guided": "GuidedFilter", "Median": "MedianFilter"}
    for f in filters_params[1:]:
        f = dict(f)
        name = legacy_names.get(f["name"], f.pop("name"))
        f.pop("name", None)
        if not hasattr(lfs, name):
            raise ValueError(f"Unknown LEAP filter: {name}")
        filters.append(getattr(lfs, name)(tm, **f))
    return filters


def run_leap_algorithm(tm, parameters, projections, reconstruction):
    """Reconstructs into `reconstruction` [z, y, x] (zeros, or a start volume) with Approach.Algorithm."""
    approach = parameters["Approach"]
    alg = approach["Algorithm"]["Type"]
    params = dict(approach["Algorithm"]["Parameters"])
    mask = params.pop("mask", None)
    if "rampFilter" in params:
        tm.set_rampFilter(int(str(params.pop("rampFilter")).split(" ")[0]))
    if "offsetScan" in params:
        tm.set_offsetScan(bool(params.pop("offsetScan")))
    if "truncatedScan" in params:
        tm.set_truncatedScan(bool(params.pop("truncatedScan")))
    if params.get("W") not in (None, ""):
        raise NotImplementedError("LEAP weight files (W) are not supported; leave W null for exp(-projections)")
    W = None
    nn = bool(params.pop("nonnegativityConstraint", False))
    filters = leap_filters(tm, params.pop("filters", None))
    n_iter = int(params.pop("numIter", 10))
    dim_deriv = int(params.get("dimDeriv", 1))
    p, f = projections, reconstruction
    args = {
        "FBP": lambda: [p, f],
        "BPF": lambda: [p, f],
        "MLEM": lambda: [p, f, n_iter, filters, mask],
        "OSEM": lambda: [p, f, n_iter, params["numSubsets"], filters, mask],
        "SIRT": lambda: [p, f, n_iter, mask],
        "SART": lambda: [p, f, n_iter, params["numSubsets"], mask, nn],
        "ASDPOCS": lambda: [p, f, n_iter, params["numSubsets"], params["numTV"], filters, mask, nn],
        "LS": lambda: [p, f, n_iter, params["preconditioner"], nn],
        "WLS": lambda: [p, f, n_iter, W, params["preconditioner"], nn],
        "RLS": lambda: [p, f, n_iter, filters, params["preconditioner"], nn],
        "RWLS": lambda: [p, f, n_iter, filters, W, params["preconditioner"], nn],
        # LEAP's DLS() forwards a wrong number of arguments to RDLS(); DLS is RDLS without filters
        "DLS": lambda: [p, f, n_iter, None, params["preconditionerFWHM"], nn, dim_deriv],
        "RDLS": lambda: [p, f, n_iter, filters, params["preconditionerFWHM"], nn, dim_deriv],
        "MLTR": lambda: [p, f, n_iter, params["numSubsets"], filters, mask],
    }
    if alg not in args:
        raise ValueError("Unknown LEAP algorithm: " + str(alg))
    getattr(tm, "RDLS" if alg == "DLS" else alg)(*args[alg]())
    return reconstruction


# ----------------------------------------------------------------------------------------------------------------------
# Slabs
# ----------------------------------------------------------------------------------------------------------------------
@dataclass
class Slab:
    """One independently reconstructed z-slab of the ROI volume.

    `tm` describes exactly the projection block projections[start:stop] along `axis` (0: views, for helical scans;
    1: detector rows) and a volume of extend_below + (z1 - z0) + extend_above slices, of which slices
    [extend_below, extend_below + z1 - z0) are the ROI slices z0..z1.
    """
    index: int
    z0: int
    z1: int
    tm: object
    axis: int
    start: int
    stop: int
    extend_below: int = 0
    extend_above: int = 0

    def data(self, projections):
        """The projection block of this slab (a view into `projections`, no copy)."""
        return projections[self.start:self.stop] if self.axis == 0 else projections[:, self.start:self.stop]


def plan_slabs(tm_roi, parameters, row_range, full_rows, full_center, chunk_slices=DEFAULT_CHUNK_SLICES):
    """Splits the ROI volume of tm_roi (rows row_range loaded) into slabs of at most chunk_slices slices."""
    leapctype, _ = _leap()
    num_z = tm_roi.get_numZ()
    offset_z = tm_roi.get_offsetZ()
    voxel_height = tm_roi.get_voxelHeight()
    helical = tm_roi.get_helicalPitch() != 0
    approach = parameters["Approach"]
    extend_below = extend_above = 0
    if helical and (approach["Library"], approach["Algorithm"]["Type"]) not in ANALYTIC_ALGORITHMS:
        # Every view crosses many slabs: an iterative algorithm must model everything the rays pass through, so it
        # reconstructs the whole scanned height in one piece and the ROI slices are cut out afterwards.
        grid_half = default_grid_shape(parameters)[2] * voxel_height / 2
        extend_below = max(0, int(np.ceil((offset_z - num_z * voxel_height / 2 + grid_half) / voxel_height - 1e-6)))
        extend_above = max(0, int(np.ceil((grid_half - offset_z - num_z * voxel_height / 2) / voxel_height - 1e-6)))
        log.info("Helical scan with an iterative algorithm: reconstructing the whole scanned height in one piece "
                 "(%d + %d ROI + %d slices)", extend_below, num_z, extend_above)
        chunk_slices = num_z
    slabs = []
    for index, z0 in enumerate(range(0, num_z, chunk_slices)):
        z1 = min(z0 + chunk_slices, num_z)
        tm = leapctype.tomographicModels()
        tm.copy_parameters(tm_roi)
        tm.set_numZ(z1 - z0 + extend_below + extend_above)
        tm.set_offsetZ(offset_z + ((z0 + z1) / 2 - num_z / 2 + (extend_above - extend_below) / 2) * voxel_height)
        if helical:
            # All (loaded) rows, only the views that see this slab
            _, (v0, v1) = restrict_helical_views(tm, None)
            axis, start, stop = 0, v0, v1 + 1
        else:
            # Rows this slab needs, in full-detector coordinates
            tm.set_numRows(full_rows)
            tm.set_centerRow(full_center)
            r0, r1 = (int(r) for r in tm.rowRangeNeededForBackprojection())
            r0, r1 = max(r0, row_range[0]), min(r1, row_range[1])
            crop_detector_rows(tm, (r0, r1), full_center)
            axis, start, stop = 1, r0 - row_range[0], r1 - row_range[0]
        slabs.append(Slab(index, z0, z1, tm, axis, start, stop, extend_below, extend_above))
    return slabs


def reconstruct_slab(slab, data, parameters):
    """Reconstructs one slab from its projection block. Returns float32 [z1 - z0, y, x]."""
    tm = slab.tm
    data = np.ascontiguousarray(data, dtype=np.float32)
    if data.shape != (tm.get_numAngles(), tm.get_numRows(), tm.get_numCols()):
        raise ValueError(f"Slab {slab.index}: projection block {data.shape} does not match its geometry "
                         f"{(tm.get_numAngles(), tm.get_numRows(), tm.get_numCols())}")
    reconstruction = np.zeros((tm.get_numZ(), tm.get_numY(), tm.get_numX()), dtype=np.float32)
    reconstruction = np.asarray(run_leap_algorithm(tm, parameters, data, reconstruction), dtype=np.float32)
    return np.ascontiguousarray(reconstruction[slab.extend_below:slab.extend_below + slab.z1 - slab.z0])


# ----------------------------------------------------------------------------------------------------------------------
# Clamping and export
# ----------------------------------------------------------------------------------------------------------------------
def percentiles(volume, p, gmin, gmax, bins=8192, chunk_elements=32 * 1024 * 1024, threads=4):
    """Percentiles p [%] of a float32 array (in RAM or memory-mapped) from a histogram on [gmin, gmax]."""
    flat = volume.reshape(-1)
    total = flat.size
    bounds = [(i, min(i + chunk_elements, total)) for i in range(0, total, chunk_elements)]
    hist = np.zeros(bins, dtype=np.int64)
    with ThreadPoolExecutor(max_workers=threads) as executor:
        for h in executor.map(lambda b: np.histogram(flat[b[0]:b[1]], bins=bins, range=(gmin, gmax))[0], bounds):
            hist += h
    cdf = np.cumsum(hist)
    edges = np.linspace(gmin, gmax, bins + 1)
    idx = np.clip(np.searchsorted(cdf, np.atleast_1d(p) / 100.0 * total), 0, len(cdf) - 1)
    return edges[idx]


def _clamping_limit(clamping, default):
    """Absolute value, a callable returning the percentile to evaluate, or the default."""
    if not clamping:
        return default
    if clamping["Type"] == "Absolute":
        return float(clamping["Value"])
    if clamping["Type"] in ("Percentile", "Percental"):
        return lambda: clamping["Value"]
    raise ValueError(f"Unknown clamping type: {clamping['Type']}")


def _export_chunk(z_start, z_end, volume, out_dir, dtype, g_min, g_max, name_fmt):
    """Scales and writes slices [z_start, z_end) of the float32 volume (thread-safe)."""
    import tifffile
    chunk = np.array(volume[z_start:z_end])
    if dtype == np.uint16:
        chunk -= g_min
        np.clip(chunk, 0, g_max - g_min, out=chunk)
        if g_max - g_min > 0:
            chunk /= g_max - g_min
        chunk *= np.iinfo(np.uint16).max
        chunk = chunk.astype(np.uint16)
    else:
        np.clip(chunk, g_min, g_max, out=chunk)
    for idx, i in enumerate(range(z_start, z_end)):
        tifffile.imwrite(os.path.join(out_dir, name_fmt.format(i)), chunk[idx])


def clamp_and_export(parameters, volume, out_dir, global_min, global_max):
    """Clamps/scales the float32 volume and writes it as slice_NNNN.tif. Returns the output range (min, max)."""
    result = parameters["Result"]
    gmax = _clamping_limit(result["HighClamping"], global_max)
    gmin = _clamping_limit(result["LowClamping"], global_min)
    if callable(gmin) or callable(gmax):
        p = ([gmin()] if callable(gmin) else []) + ([gmax()] if callable(gmax) else [])
        perc = percentiles(volume, p, global_min, global_max)
        gmin = perc[0] if callable(gmin) else gmin
        gmax = perc[-1] if callable(gmax) else gmax
    log.info("Value range [%.5g, %.5g], output range [%.5g, %.5g]", global_min, global_max, gmin, gmax)
    dtype = np.uint16 if result["DataType"] == "16 bit unsigned" else np.float32
    n = volume.shape[0]
    name_fmt = "slice_{:0" + str(max(4, len(str(n - 1)))) + "d}.tif"
    log.info("Writing %d slices (%s) to %s", n, result["DataType"], out_dir)
    bounds = [(i, min(i + 32, n)) for i in range(0, n, 32)]
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as executor:
        for future in [executor.submit(_export_chunk, z0, z1, volume, out_dir, dtype, gmin, gmax, name_fmt)
                       for z0, z1 in bounds]:
            future.result()
    return float(gmin), float(gmax)


# ----------------------------------------------------------------------------------------------------------------------
# The whole pipeline
# ----------------------------------------------------------------------------------------------------------------------
def prepare(parameters, storage, cancel):
    """LEAP model of the ROI, the needed detector rows loaded and corrected.
    Returns (tm, projections, row_range, full_num_rows, full_center_row); tm then describes the loaded rows."""
    tm = prepare_tm(parameters)
    full_rows, full_center = tm.get_numRows(), tm.get_centerRow()
    if tm.get_helicalPitch() != 0:
        # Every detector row is needed (LEAP's rowRangeNeededForBackprojection is axial-only); the slabs select
        # the views instead.
        row_range = [0, int(full_rows)]
        log.info("Helical scan: pitch %.4g mm/rad (LEAP units; the sign includes the rotation direction), %d views",
                 tm.get_helicalPitch(), tm.get_numAngles())
    else:
        row_range = [int(r) for r in tm.rowRangeNeededForBackprojection()]
    n_views = len(used_projection_files(parameters))
    columns = parameters["Geometry"]["pixels_yz"][0]
    storage.plan({"projections": 4 * n_views * (row_range[1] - row_range[0]) * columns,
                  "volume": 4 * tm.get_numX() * tm.get_numY() * tm.get_numZ()})
    projections = load_projections(parameters, row_range, lambda shape: storage.allocate("projections", shape),
                                   cancel)
    crop_detector_rows(tm, row_range, full_center)
    cancel.check()
    _apply_corrections(tm, projections, parameters, row_range)
    _apply_ring_removal(tm, projections, parameters)
    _apply_detector_deblur(tm, projections, parameters)
    return tm, projections, row_range, full_rows, full_center


def reconstruct(parameters, chunk_slices=DEFAULT_CHUNK_SLICES, storage="auto", cancel=None):
    """Reconstructs the volume of the JSON and writes it as TIFF slices to Result.TempFolder (a new temporary folder
    if empty). storage: "auto" (RAM if it fits), "ram" or "disk" for the projections and the float32 volume.
    Returns the output folder."""
    cancel = cancel or Cancellation()
    approach = parameters["Approach"]
    log.info("Reconstruction: %s %s, parameters %s", approach["Library"], approach["Algorithm"]["Type"],
             approach["Algorithm"]["Parameters"])
    t_start = time.perf_counter()
    out_dir = parameters["Result"]["TempFolder"]
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    else:
        out_dir = mkdtemp(prefix="leap_reconstruction_")
        log.info("Output folder: %s", out_dir)
    store = ScratchStorage(storage, out_dir if parameters["Result"]["TempFolder"] else gettempdir(),
                           prefix="leaprecon")
    try:
        tm, projections, row_range, full_rows, full_center = prepare(parameters, store, cancel)
        shape = (tm.get_numZ(), tm.get_numY(), tm.get_numX())
        log.info("Volume %d x %d x %d voxels (x, y, z), voxel %.4g x %.4g mm, %.2f GB", shape[2], shape[1], shape[0],
                 tm.get_voxelWidth(), tm.get_voxelHeight(), np.prod(shape) * 4 / 1024 ** 3)
        volume = store.allocate("volume", shape)
        slabs = plan_slabs(tm, parameters, row_range, full_rows, full_center, chunk_slices)
        unit = "views" if slabs[0].axis == 0 else "detector rows"
        global_min, global_max = np.inf, -np.inf
        for slab in slabs:
            cancel.check()
            t0 = time.perf_counter()
            result = reconstruct_slab(slab, slab.data(projections), parameters)
            volume[slab.z0:slab.z1] = result
            lo, hi = float(result.min()), float(result.max())
            global_min, global_max = min(global_min, lo), max(global_max, hi)
            log.info("Chunk %d/%d: slices %d-%d, %s %d-%d, %.1f s, values [%.4g, %.4g]", slab.index + 1, len(slabs),
                     slab.z0, slab.z1, unit, slab.start, slab.stop, time.perf_counter() - t0, lo, hi)
        store.release("projections")
        projections = None  # frees the RAM before the export
        store.release("volume")
        cancel.check()
        clamp_and_export(parameters, volume, out_dir, global_min, global_max)
        log.info("Reconstruction finished in %.1f s", time.perf_counter() - t_start)
        return out_dir
    finally:
        projections = volume = None
        store.cleanup()  # the full float32 data would otherwise stay on disk


# ----------------------------------------------------------------------------------------------------------------------
# Geometry estimation (from RekoSoft's tasks/corrections.py)
# ----------------------------------------------------------------------------------------------------------------------
def _central_rows(parameters, margin):
    """LEAP model and attenuation projections of the detector rows centre +- margin, with LEAP's default volume."""
    tm = prepare_tm(parameters)
    center_row = tm.get_centerRow()
    row_range = (int(max(0, min(center_row - margin, tm.get_numRows()))),
                 int(max(0, min(center_row + margin, tm.get_numRows()))))
    projections = load_projections(parameters, row_range)
    crop_detector_rows(tm, row_range, center_row)
    tm.set_default_volume()
    return tm, projections


def find_center_col(parameters):
    """Rotation-axis offset from the detector centre [px] (LEAP find_centerCol on the central rows)."""
    tm, projections = _central_rows(parameters, 50)
    tm.find_centerCol(projections)
    return tm.get_centerCol() - (tm.get_numCols() - 1) / 2


def estimate_tilt(parameters):
    """Detector tilt [deg] (LEAP estimate_tilt on the central rows)."""
    tm, projections = _central_rows(parameters, 100)
    tm.estimate_tilt(projections)
    return tm.get_tiltAngle()
