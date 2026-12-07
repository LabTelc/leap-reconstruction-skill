"""
Loading projections: reading the files (a range of detector rows), flat-field calibration, smoothing and the
conversion to attenuation (-log).

Derived from RekoSoft's tasks/shared_functions.py and utils/functions.py (image_loading_function).
"""
import gzip
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .geometry import used_projection_files

log = logging.getLogger(__name__)

INPUT_DTYPES = {"16 bit unsigned": np.uint16, "16 bit signed": np.int16, "32 bit unsigned": np.uint32,
                "32 bit signed": np.int32, "32 bit float": np.float32, "64 bit float": np.float64}


class OperationCancelled(Exception):
    pass


class Cancellation:
    """Cancellation flag checked between the steps of the pipeline."""

    def __init__(self):
        self.is_cancelled = False

    def cancel(self):
        self.is_cancelled = True

    def check(self):
        if self.is_cancelled:
            raise OperationCancelled()


def read_image(filepath, rows=4096, columns=4096, dtype=np.uint16, file_format="TIFF", header_skip=0,
               endian="little", from_rows=0, to_rows=10000, flip_z=False, flip_y=False, flip_brightness=False):
    """Rows [from_rows, to_rows) of one image as float32 (rows/columns/dtype/endian/header_skip: raw files only).
    The flips apply to the whole image, so the row range refers to the flipped image."""
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"File does not exist: {filepath}")
    dtype = np.dtype(dtype)
    if endian != sys.byteorder:
        if endian not in ("little", "big"):
            raise ValueError(f"Invalid endian: {endian}. Must be 'little' or 'big'.")
        dtype = dtype.newbyteorder("<" if endian == "little" else ">")

    def chunk(height, width):
        """Rows to read from the stored (un-flipped) image."""
        fr, tr = max(0, min(from_rows, height)), max(0, min(to_rows, height))
        return (height - tr, height - fr) if flip_z else (fr, tr)

    if file_format == "Raw":
        image = np.memmap(filepath, mode="r", dtype=dtype, shape=(rows, columns), offset=header_skip)
        r0, r1 = chunk(rows, columns)
        arr = np.array(image[r0:r1])
    elif file_format == "Raw (GZip)":
        with gzip.open(filepath, "rb") as f:
            image = np.frombuffer(f.read(), dtype=dtype, offset=header_skip).reshape(rows, columns)
        r0, r1 = chunk(rows, columns)
        arr = np.array(image[r0:r1])
    elif file_format in ("BMP", "JPEG", "PNG"):
        from PIL import Image
        with Image.open(filepath) as img:
            width, height = img.size
            r0, r1 = chunk(height, width)
            arr = np.array(img.crop((0, r0, width, r1)).convert("L"))
    elif file_format == "TIFF":
        import tifffile
        with tifffile.TiffFile(filepath) as tif:
            page = tif.pages[0]
            height, width = page.shape[:2]
            r0, r1 = chunk(height, width)
            image = page.asarray(out="memmap") if page.is_memmappable else page.asarray()
            arr = np.array(image[r0:r1])
        if arr.ndim > 2:  # colour: luminance
            arr = np.dot(arr[:, :, :3], [0.299, 0.587, 0.114])
    else:
        raise ValueError(f"Unsupported file format: {file_format}")

    if flip_z:
        arr = np.flipud(arr)
    if flip_y:
        arr = np.fliplr(arr)
    if flip_brightness:
        if np.issubdtype(arr.dtype, np.integer):
            arr = np.iinfo(arr.dtype).max - arr
        else:
            arr = np.mean(arr) - arr
    return np.float32(arr)


def load_image(filepath, parameters, from_rows=0, to_rows=10000):
    files, geometry = parameters["Files"], parameters["Geometry"]
    return read_image(filepath, rows=geometry["pixels_yz"][1], columns=geometry["pixels_yz"][0],
                      dtype=INPUT_DTYPES[files["DataType"]], file_format=files["FileFormat"],
                      header_skip=files["HeaderSkip"], endian=files["Endian"].lower(),
                      from_rows=from_rows, to_rows=to_rows, flip_z="Z" in files["Mirror"],
                      flip_y="Y" in files["Mirror"], flip_brightness="Brightness" in files["Mirror"])


def load_calibration(parameters):
    """{"0": bright, "-1": dark} full images, as needed by Calibration.Type."""
    calibration = parameters["Calibration"]
    needed = {"Bright": ["0"], "FF": ["0", "-1"]}.get(calibration["Type"], [])
    images = {key: load_image(calibration["Filters"][key], parameters) for key in needed}
    if images:
        log.info("Calibration %s: %s", calibration["Type"],
                 ", ".join(f"{'bright' if k == '0' else 'dark'} {calibration['Filters'][k]}" for k in needed))
    return images


def median_filter_2d(image, size):
    from scipy.ndimage import median_filter
    return median_filter(image, size=size, mode="nearest")


def calibrate(raw, parameters, calibration_images, from_rows, to_rows):
    """Flat-field calibration and smoothing of one projection (rows [from_rows, to_rows))."""
    kind = parameters["Calibration"]["Type"]
    if kind is None:
        array = raw
    elif kind == "Bright":
        array = raw / calibration_images["0"][from_rows:to_rows]
    elif kind == "FF":
        dark = calibration_images["-1"][from_rows:to_rows]
        with np.errstate(divide="ignore", invalid="ignore"):
            array = (raw - dark) / (calibration_images["0"][from_rows:to_rows] - dark)
        array[~np.isfinite(array)] = 0
    else:
        raise ValueError(f"Calibration type {kind!r} is not supported here")
    smoothing = parameters["Files"]["ProjectionSmoothing"]
    if smoothing is not None:
        array = median_filter_2d(array, {"Low": 3, "Medium": 5, "High": 7}[smoothing])
    return array


def to_attenuation(array, parameters, intensity_max=None):
    """
    Converts (calibrated) intensities to attenuation line integrals, in place when possible.

    Calibrated data (bright / flat field) is already normalised to the open beam: -log(I).
    Uncalibrated data is normalised by its maximum (an estimate of the open beam): -log(I / max).
    Approach.Log = false means the files are attenuation already.
    """
    if not parameters["Approach"]["Log"]:
        return array
    if parameters["Calibration"]["Type"] is None:
        intensity_max = float(np.max(array)) if intensity_max is None else intensity_max
        if intensity_max > 0:
            array /= intensity_max
    np.clip(array, 1e-6, None, out=array)
    np.log(array, out=array)
    np.negative(array, out=array)
    return array


def load_projections(parameters, row_range, allocate=None, cancel=None, threads=4):
    """
    Loads, calibrates and converts to attenuation the detector rows [row_range) of all used projections.
    allocate(shape) gives the float32 array [angle, row, column] to fill (in RAM or a scratch file, see
    storage.py); default: a new array in RAM.
    """
    cancel = cancel or Cancellation()
    files = used_projection_files(parameters)
    columns = parameters["Geometry"]["pixels_yz"][0]
    n_files = len(files)
    shape = (n_files, row_range[1] - row_range[0], columns)
    log.info("Loading %d projections, detector rows %d-%d (%.2f GB)", n_files, row_range[0], row_range[1],
             np.prod(shape) * 4 / 1024 ** 3)
    calibration_images = load_calibration(parameters)
    result = allocate(shape) if allocate else np.empty(shape, dtype=np.float32)
    root = parameters["Files"]["RootPath"]

    def load_one(name):
        if cancel.is_cancelled:
            raise OperationCancelled()
        raw = load_image(os.path.join(root, name), parameters, row_range[0], row_range[1])
        return calibrate(raw, parameters, calibration_images, row_range[0], row_range[1])

    intensity_max = 0.0
    with ThreadPoolExecutor(max_workers=threads) as executor:
        for i, array in enumerate(executor.map(load_one, files)):
            if array.shape != shape[1:]:
                raise ValueError(f"Projection {files[i]} has shape {array.shape}, expected {shape[1:]} "
                                 f"(rows x columns); check Geometry.pixels_yz")
            result[i] = array
            intensity_max = max(intensity_max, float(array.max()))
            if i % max(1, n_files // 10) == 0:
                log.debug("Loaded %d/%d projections", i + 1, n_files)
    for i in range(n_files):  # one projection at a time keeps the memory low
        cancel.check()
        result[i] = to_attenuation(np.array(result[i]), parameters, intensity_max=intensity_max)
    if isinstance(result, np.memmap):
        result.flush()
    return result
