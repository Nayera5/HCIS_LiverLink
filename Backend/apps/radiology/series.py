"""
Series grouping and slice ordering for the DICOM viewer.

A study's stored instances are grouped by SeriesInstanceUID. Within a series, slices are ordered:

    1. "geometry"         every instance has ImagePositionPatient (IPP) and the same ImageOrientationPatient
                          (IOP), and no two slices share a position: sorted by the position along the slice
                          normal (row x column direction cosines), ascending. For an axial series this is
                          inferior (feet) to superior (head); the viewer chooses the display direction.
    2. "instance_number"  otherwise, by the numeric InstanceNumber (never as text: "10" is after "2");
                          instances without a number go last, in upload order.
    3. "upload_order"     no instance has a usable InstanceNumber: by instance_id.

Every fallback says why in the series' `warnings`. IPP / IOP are stored as text (str() of the pydicom
value, e.g. "[-219.0, -210.0, -401]"); a value that does not parse counts as missing.
"""
import math
import re
from statistics import median

NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
ORIENTATION_TOLERANCE = 1e-3   # per direction cosine
POSITION_TOLERANCE_MM = 0.01   # two slices closer than this along the normal share a position
SPACING_TOLERANCE = 0.2        # a gap more than 20 % away from the median spacing is irregular

# Uncompressed transfer syntaxes: what the server-side preview and the viewer handle in this version.
UNCOMPRESSED_TRANSFER_SYNTAXES = {
    "1.2.840.10008.1.2": "Implicit VR Little Endian",
    "1.2.840.10008.1.2.1": "Explicit VR Little Endian",
    "1.2.840.10008.1.2.2": "Explicit VR Big Endian",
}


def parse_numbers(text, count):
    """The `count` numbers in a stored DICOM value ("[1.0, 0.0, 0.0]", "1\\0\\0"...), or None."""
    values = [float(v) for v in NUMBER.findall(text or "")]
    if len(values) != count or not all(math.isfinite(v) for v in values):
        return None
    return tuple(values)


def parse_int(text):
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        try:
            value = float(str(text).strip())
        except (TypeError, ValueError):
            return None
        return int(value) if math.isfinite(value) and value.is_integer() else None


def slice_normal(iop):
    row, col = iop[:3], iop[3:]
    normal = (row[1] * col[2] - row[2] * col[1],
              row[2] * col[0] - row[0] * col[2],
              row[0] * col[1] - row[1] * col[0])
    length = math.sqrt(sum(c * c for c in normal))
    return tuple(c / length for c in normal) if length > 1e-6 else None


def _geometry_order(instances):
    """(ordered instances, positions, normal, None) or (None, None, None, reason)."""
    iops = [parse_numbers(i.image_orientation_patient, 6) for i in instances]
    ipps = [parse_numbers(i.image_position_patient, 3) for i in instances]
    if any(v is None for v in ipps):
        return None, None, None, "some slices have no ImagePositionPatient"
    if any(v is None for v in iops):
        return None, None, None, "some slices have no ImageOrientationPatient"
    reference = iops[0]
    if any(max(abs(a - b) for a, b in zip(iop, reference)) > ORIENTATION_TOLERANCE for iop in iops):
        return None, None, None, "the slices do not all have the same orientation"
    normal = slice_normal(reference)
    if normal is None:
        return None, None, None, "the ImageOrientationPatient is not valid"
    positions = [sum(n * p for n, p in zip(normal, ipp)) for ipp in ipps]
    pairs = sorted(zip(positions, (i.instance_id for i in instances), instances), key=lambda t: (t[0], t[1]))
    for (a, _, _), (b, _, _) in zip(pairs, pairs[1:]):
        if b - a < POSITION_TOLERANCE_MM:
            return None, None, None, ("two or more slices share the same position (e.g. several acquisitions "
                                      "or phases in one series)")
    return [t[2] for t in pairs], [t[0] for t in pairs], normal, None


def order_slices(instances):
    """
    Order one series' instances. Returns a dict:
        instances  the ordered instances
        positions  position along the normal (mm) per ordered instance, or None (not ordered by geometry)
        ordering   "geometry" | "instance_number" | "upload_order"
        normal     unit slice normal or None
        spacing_mm median distance between neighbouring slices, or None
        warnings   list of plain-language warnings
    """
    instances = list(instances)
    warnings = []
    result = {"instances": instances, "positions": None, "ordering": "upload_order", "normal": None,
              "spacing_mm": None, "warnings": warnings}
    if len(instances) <= 1:
        result["ordering"] = "geometry" if instances and parse_numbers(
            instances[0].image_position_patient, 3) else "upload_order"
        return result

    ordered, positions, normal, reason = _geometry_order(instances)
    if ordered is not None:
        gaps = [b - a for a, b in zip(positions, positions[1:])]
        spacing = median(gaps)
        if any(abs(g - spacing) > SPACING_TOLERANCE * spacing for g in gaps):
            warnings.append("Slice spacing is irregular: slices may be missing.")
        result.update(instances=ordered, positions=positions, ordering="geometry", normal=normal,
                      spacing_mm=spacing)
        return result

    numbers = [parse_int(i.instance_number) for i in instances]
    if any(n is not None for n in numbers):
        result["ordering"] = "instance_number"
        missing = sum(n is None for n in numbers)
        keyed = [((n is None, n or 0, i.instance_id), i) for n, i in zip(numbers, instances)]
        result["instances"] = [i for _, i in sorted(keyed, key=lambda t: t[0])]
        warnings.append(f"Ordered by InstanceNumber, not by position: {reason}.")
        if missing:
            warnings.append(f"{missing} slice(s) have no InstanceNumber and are shown last.")
        if len({n for n in numbers if n is not None}) < sum(n is not None for n in numbers):
            warnings.append("Some slices share the same InstanceNumber.")
    else:
        result["instances"] = sorted(instances, key=lambda i: i.instance_id)
        warnings.append(f"Ordered by upload order: {reason}, and no InstanceNumber is available.")
    return result


# --- Volume (MPR) eligibility -----------------------------------------------------------------------------
# The browser builds an MPR volume from one series' files in the order returned here. For file-based (WADO-URI)
# images Cornerstone3D does not re-sort or validate them: it takes rows, columns, pixel spacing and orientation
# from the first image and the slice spacing from the first and middle positions. So every slice must have the
# same geometry, the spacing must be regular and the stack straight; otherwise the volume would be distorted.
MIN_VOLUME_SLICES = 10
VOLUME_MODALITIES = ("CT",)
VOLUME_SPACING_RELATIVE = 0.02   # each gap within 2 % of the median gap ...
VOLUME_SPACING_ABSOLUTE_MM = 0.05  # ... or within 0.05 mm (rounding in the stored positions)
VOLUME_PIXEL_SPACING_TOLERANCE_MM = 1e-3
VOLUME_DRIFT_TOLERANCE_MM = 0.5  # slice origins may not move sideways (gantry tilt, sheared stack)


def volume_eligibility(order, *, modality="", supported=True, unsupported_reason="", available=None,
                       min_slices=MIN_VOLUME_SLICES):
    """
    Whether one series (its order_slices result) can be shown as an MPR volume. Returns a dict:
        eligible        True when no reason below applies
        reasons         plain-language reasons it cannot (empty when eligible)
        slices          number of slices
        spacing_mm      slice spacing (median gap) or None
        pixel_spacing_mm [row, column] spacing or None
        dimensions      [columns, rows, slices] or None
    `available`: {instance_id: file present in storage}; missing entries count as missing.
    """
    instances = order["instances"]
    available = available or {}
    reasons = []
    if not supported:
        reasons.append(unsupported_reason or "The viewer cannot show this series.")
    if (modality or "").upper() not in VOLUME_MODALITIES:
        reasons.append(f"MPR is available for CT series; this series is {modality or 'of unknown modality'}.")
    missing = sum(1 for item in instances if not available.get(item.instance_id, False))
    if missing:
        reasons.append(f"{missing} of {len(instances)} image file(s) are missing from storage.")
    if len(instances) < min_slices:
        reasons.append(f"MPR needs at least {min_slices} slices; this series has {len(instances)}.")
    if order["ordering"] != "geometry":
        reasons.append("The slices do not form one stack with valid, unique positions and a single orientation.")

    sizes = {(item.rows, item.columns) for item in instances}
    if any(rows is None or columns is None for rows, columns in sizes):
        reasons.append("Some slices have no image size (rows and columns).")
    elif len(sizes) > 1:
        reasons.append("The slices do not all have the same image size.")

    spacings = [parse_numbers(item.pixel_spacing, 2) for item in instances]
    pixel_spacing = spacings[0] if spacings and spacings[0] else None
    if any(s is None for s in spacings):
        reasons.append("Some slices have no pixel spacing.")
    elif any(max(abs(a - b) for a, b in zip(s, pixel_spacing)) > VOLUME_PIXEL_SPACING_TOLERANCE_MM for s in spacings):
        reasons.append("The slices do not all have the same pixel spacing.")

    if order["ordering"] == "geometry" and len(instances) >= 2:
        positions = order["positions"]
        gaps = [b - a for a, b in zip(positions, positions[1:])]
        spacing = order["spacing_mm"]
        allowed = max(VOLUME_SPACING_ABSOLUTE_MM, VOLUME_SPACING_RELATIVE * spacing)
        if any(abs(gap - spacing) > allowed for gap in gaps):
            reasons.append(f"The slice spacing is not regular (gaps from {min(gaps):.2f} to {max(gaps):.2f} mm): "
                           "slices may be missing.")
        normal = order["normal"]
        ipps = [parse_numbers(item.image_position_patient, 3) for item in instances]
        first = ipps[0]
        drift = 0.0
        for ipp in ipps[1:]:
            d = [a - b for a, b in zip(ipp, first)]
            along = sum(a * n for a, n in zip(d, normal))
            drift = max(drift, math.sqrt(sum((a - along * n) ** 2 for a, n in zip(d, normal))))
        if drift > VOLUME_DRIFT_TOLERANCE_MM:
            reasons.append(f"The slice origins move sideways by up to {drift:.1f} mm (e.g. gantry tilt): "
                           "the stack is not a regular volume.")

    rows_cols = next(iter(sizes)) if len(sizes) == 1 else (None, None)
    return {
        "eligible": not reasons,
        "reasons": reasons,
        "slices": len(instances),
        "spacing_mm": round(order["spacing_mm"], 4) if order.get("spacing_mm") is not None else None,
        "pixel_spacing_mm": [round(v, 6) for v in pixel_spacing] if pixel_spacing else None,
        "dimensions": ([rows_cols[1], rows_cols[0], len(instances)]
                       if rows_cols[0] is not None and rows_cols[1] is not None else None),
    }


def transfer_syntax_problem(uid):
    """A reason the viewer cannot show this transfer syntax yet, or '' when it is supported (or unknown)."""
    uid = (uid or "").strip()
    if not uid or uid in UNCOMPRESSED_TRANSFER_SYNTAXES:
        return ""
    return f"Compressed or unsupported transfer syntax ({uid}) is not supported by the viewer yet."
