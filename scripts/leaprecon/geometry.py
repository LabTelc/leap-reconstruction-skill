"""
Builds the LEAP geometry (tomographicModels) from the reconstruction JSON.

Derived from RekoSoft's tasks/libs/leap_local.py. Detector pairs in the JSON are [horizontal (columns), vertical
(rows)]; see config.py.
"""
import logging

import numpy as np

log = logging.getLogger(__name__)


def load_angles_file(filename):
    """Angles [deg] from a text file: one number per line (or whitespace/comma separated); # starts a comment."""
    with open(filename, "r", encoding="utf-8") as f:
        text = " ".join(line.split("#")[0] for line in f)
    values = [float(v) for v in text.replace(",", " ").split()]
    if not values:
        raise ValueError(f"No angles found in {filename}")
    return np.asarray(values, dtype=np.float32)


def detector_pixel_size(parameters):
    """(horizontal, vertical) pixel size [mm]."""
    geometry = parameters["Geometry"]
    size = geometry["detector_size"]
    if geometry["projection_size"] == "detector":
        return size[0] / geometry["pixels_yz"][0], size[1] / geometry["pixels_yz"][1]
    return float(size[0]), float(size[1])


def mm_to_pixels(mm, parameters):
    """Detector-plane length [mm] -> (horizontal, vertical) pixels."""
    width, height = detector_pixel_size(parameters)
    return mm / width, mm / height


def pixels_to_mm(pixels, parameters):
    """Detector pixels -> (horizontal, vertical) length [mm] on the detector plane."""
    width, height = detector_pixel_size(parameters)
    return pixels * width, pixels * height


def used_projection_files(parameters):
    """The projection files actually used (after Files.ProjectionSkip), relative to RootPath."""
    files = parameters["Files"]
    return files["Files"][::files["ProjectionSkip"] + 1]


def get_angles_from_parameters(parameters, unit="degree"):
    """Projection angles of the used projection files, in the order LEAP gets them."""
    files = parameters["Files"]
    num_files = len(files["Files"])
    geometry = parameters["Geometry"]
    if files["Angles"] == "Equispaced (implicit) projection files":
        phis = np.linspace(0, geometry["AngularSection"], num=num_files, dtype=np.float32, endpoint=False)
    elif files["Angles"] == "Explicit from range":
        phis = np.arange(*files["angles_range"], dtype=np.float32)
    elif files["Angles"] == "Explicit from file":
        phis = np.asarray(load_angles_file(files["angles_file"]), dtype=np.float32)
    else:
        raise ValueError(f"Invalid angle definition: {files['Angles']}")
    if len(phis) != num_files:
        raise ValueError(f"{len(phis)} angles defined for {num_files} projection files")
    phis = phis[::files["ProjectionSkip"] + 1]
    if geometry["RotationDirection"] == "Counterclockwise":
        phis = np.ascontiguousarray(phis[::-1])
        phis = phis + geometry["AngularOffset"]
    else:
        phis = phis - geometry["AngularOffset"]
    if unit == "radian":
        phis = np.radians(phis)
    return np.ascontiguousarray(phis, dtype=np.float32)


def detector_parameters(parameters):
    """(numRows, numCols, pixelHeight, pixelWidth) of the full detector."""
    numCols, numRows = (int(v) for v in parameters["Geometry"]["pixels_yz"])
    pixelWidth, pixelHeight = detector_pixel_size(parameters)
    return numRows, numCols, float(pixelHeight), float(pixelWidth)


def source_distances(parameters):
    """(sod, sdd) in mm."""
    geometry = parameters["Geometry"]
    sod = geometry["sod"]
    if geometry["sd_od_text"] == "source - detector":
        sdd = geometry["sd_od"]
    elif geometry["sd_od_text"] == "object - detector":
        sdd = geometry["sd_od"] + sod
    else:
        raise ValueError(f"Invalid sd_od_text: {geometry['sd_od_text']}")
    return float(sod), float(sdd)


def is_helical(parameters):
    return parameters["Approach"]["SystemGeometry"] == "Helix cone beam"


def helical_pitch_per_radian(parameters, phis=None):
    """LEAP helicalPitch [mm/radian] from Geometry.HelicalPitch [mm/turn, + = later projections at higher z].

    LEAP moves the source by helicalPitch * phi, so the sign follows the order of the angles: with a
    counterclockwise rotation the angles are reversed (see get_angles_from_parameters).
    """
    if not is_helical(parameters):
        return 0.0
    if phis is None:
        phis = get_angles_from_parameters(parameters)
    direction = 1.0 if phis[-1] >= phis[0] else -1.0
    return float(parameters["Geometry"]["HelicalPitch"]) / (2 * np.pi) * direction


def default_grid_shape(parameters):
    """(numX, numY, numZ) of the default grid the ROI refers to.

    x/y: as many voxels as detector columns. z: as many voxels as detector rows, plus, for a helical scan, the
    travel of the object during the scan (in voxels), so that the grid covers every slice some projection sees.
    """
    num_xy, num_z = (int(v) for v in parameters["Geometry"]["pixels_yz"])
    if is_helical(parameters):
        phis = get_angles_from_parameters(parameters)
        travel = abs(parameters["Geometry"]["HelicalPitch"]) * float(np.ptp(phis)) / 360.0
        num_z += int(np.ceil(travel / parameters["Result"]["VoxelSize"][2]))
    return num_xy, num_xy, num_z


def restrict_helical_views(tm, projections):
    """Keeps only the projections a helical tm needs for its current volume (a z-slab).

    LEAP centres the helix on the angle array, so removing views shifts the modelled source positions along z;
    the volume is shifted by the same amount to keep the true geometry. Returns (projections, (first, last))
    and modifies tm. Not helical: returns the input unchanged.
    """
    if tm.get_helicalPitch() == 0:
        return projections, (0, tm.get_numAngles() - 1)
    v0, v1 = (int(v) for v in tm.viewRangeNeededForBackprojection())
    if v1 < v0:
        raise ValueError("No projection sees this part of the volume (outside the helical scan)")
    offset_before = tm.get_z_source_offset()
    tm.set_angles(np.ascontiguousarray(tm.get_angles()[v0:v1 + 1], dtype=np.float32))
    tm.set_offsetZ(tm.get_offsetZ() + (tm.get_z_source_offset() - offset_before))
    return (None if projections is None else projections[v0:v1 + 1]), (v0, v1)


def roi_to_offsets_and_shape(parameters):
    """Volume shape (x, y, z), centre offsets (x, y, z) [mm] and voxel size of Result.ROI.

    The ROI is given in voxels of the default grid (default_grid_shape: as many voxels as the detector has pixels,
    horizontal for x/y and vertical for z, plus the helical travel), centred on the rotation axis.
    """
    voxel_size = parameters["Result"]["VoxelSize"]
    roi = parameters["Result"]["ROI"]
    numX, numY, numZ = default_grid_shape(parameters)
    x, y, z = roi["x"], roi["y"], roi["z"]
    vol_shape = x[1] - x[0], y[1] - y[0], z[1] - z[0]
    offsets = (((x[1] + x[0]) / 2 - numX / 2) * voxel_size[0],
               (numY / 2 - (y[1] + y[0]) / 2) * voxel_size[1],
               ((z[1] + z[0]) / 2 - numZ / 2) * voxel_size[2])
    return vol_shape, offsets, voxel_size


def _set_volume(tm, parameters):
    """Field of view and reconstructed volume (Geometry.FOV, Geometry.Manual or Result.ROI)."""
    geometry = parameters["Geometry"]
    fov = geometry["FOV"]
    if fov["Value"] != 0.0:
        # Measured on the detector; LEAP's diameterFOV is at the rotation axis.
        value_mm = fov["Value"] if fov["Unit"] == "mm" else pixels_to_mm(fov["Value"], parameters)[0]
        sod, sdd = source_distances(parameters)
        tm.set_diameterFOV(tm.get_diameterFOV() + value_mm / (sdd / sod))
    voxel_size = parameters["Result"]["VoxelSize"]
    if geometry["Manual"]:
        size_mm = geometry["Manual"]["Size"]
        num = [max(1, int(round(size_mm[i] / voxel_size[i]))) for i in range(3)]
        tm.set_volume(*num, voxel_size[0], voxel_size[2], *geometry["Manual"]["Offset"])
    else:
        vol_shape, offsets, voxel_size = roi_to_offsets_and_shape(parameters)
        tm.set_volume(*vol_shape, voxel_size[0], voxel_size[2], *offsets)


def prepare_tm(parameters, tm=None):
    """A LEAP tomographicModels (new, or tm) with the scan geometry and the volume of the JSON."""
    if tm is None:
        from leapctype import tomographicModels
        tm = tomographicModels()
    system = parameters["Approach"]["SystemGeometry"]
    if system not in ("Cone beam", "Helix cone beam"):
        raise NotImplementedError(f"System geometry {system!r} is not implemented")
    geometry = parameters["Geometry"]
    numRows, numCols, pixelHeight, pixelWidth = detector_parameters(parameters)
    h_offset = geometry["h_offset"] if geometry["h_offset_u"] == "px" else \
        mm_to_pixels(geometry["h_offset"], parameters)[0]
    v_offset = geometry["v_offset"] if geometry["v_offset_u"] == "px" else \
        mm_to_pixels(geometry["v_offset"], parameters)[1]
    centerCol = (numCols - 1) / 2 + h_offset
    centerRow = (numRows - 1) / 2 + v_offset
    phis = get_angles_from_parameters(parameters)
    sod, sdd = source_distances(parameters)
    tm.set_conebeam(len(phis), numRows, numCols, pixelHeight, pixelWidth, centerRow, centerCol, phis, sod, sdd,
                    geometry["rot_offset"], helical_pitch_per_radian(parameters, phis), geometry["tilt"])
    _set_volume(tm, parameters)
    log.debug("LEAP geometry: %s, %d angles, detector %dx%d (rows x cols), pixel %.4gx%.4g mm, "
              "centre row/col %.2f/%.2f, volume %dx%dx%d (x,y,z)", system, tm.get_numAngles(),
              tm.get_numRows(), tm.get_numCols(), tm.get_pixelHeight(), tm.get_pixelWidth(),
              tm.get_centerRow(), tm.get_centerCol(), tm.get_numX(), tm.get_numY(), tm.get_numZ())
    return tm


def crop_detector_rows(tm, row_range, full_center_row):
    """Restricts tm to detector rows [row_range[0], row_range[1]) of the full detector."""
    tm.set_numRows(int(row_range[1] - row_range[0]))
    tm.set_centerRow(float(full_center_row - row_range[0]))
