"""
Measurements from segmentation masks: plain numpy / scipy, no model and no files.

All arrays are indexed (z, y, x), the way SimpleITK.GetArrayFromImage returns them, and
`spacing` is given in the same order: (z, y, x) in mm.

The AI only measures (spec module 9). Milan and the other rules are applied by the CDSS in
LiverLink, and only to values a radiologist has confirmed.
"""
import numpy as np
from scipy import ndimage
from scipy.spatial import ConvexHull, QhullError
from scipy.spatial.distance import pdist

COUINAUD = {1: 'I', 2: 'II', 3: 'III', 4: 'IV', 5: 'V', 6: 'VI', 7: 'VII', 8: 'VIII'}

# Two voxels touching by a face, edge or corner belong to the same lesion.
CONNECTIVITY_26 = np.ones((3, 3, 3), dtype=bool)


def voxel_ml(spacing):
    """Volume of one voxel in mL (spacing in mm)."""
    return float(np.prod(spacing)) / 1000.0


def volume_ml(mask, spacing):
    return float(mask.sum()) * voxel_ml(spacing)


def _longest_distance_2d(points_mm):
    """Longest distance between any two points (N x 2, in mm)."""
    if len(points_mm) < 2:
        return 0.0
    if len(points_mm) > 3:
        try:
            points_mm = points_mm[ConvexHull(points_mm).vertices]  # the farthest pair lies on the hull
        except QhullError:
            pass  # all points on one line: keep them all
    return float(pdist(points_mm).max())


def longest_axial_diameter_mm(mask, spacing):
    """
    Longest in-plane diameter over all axial slices: the usual way a radiologist measures a liver
    lesion (RECIST / Milan). Measured between pixel centres, plus one pixel for the pixel's own width.
    """
    _, sy, sx = spacing
    best = 0.0
    for z in np.flatnonzero(mask.any(axis=(1, 2))):
        sl = mask[z]
        edge = sl & ~ndimage.binary_erosion(sl)  # only edge pixels can be the farthest apart
        ys, xs = np.nonzero(edge)
        points = np.column_stack([ys * sy, xs * sx])
        best = max(best, _longest_distance_2d(points) + min(sx, sy))
    return best


def couinaud_segment(lesion, segment_masks, max_grow=5):
    """
    The Couinaud segment (I-VIII) that overlaps the lesion most. If the lesion touches no segment
    (the segment masks can leave tumor out), grow it by one voxel at a time, up to `max_grow`.
    segment_masks: {segment number 1-8: boolean mask}. Returns None when there are none.
    """
    if not segment_masks:
        return None
    probe = lesion
    for _ in range(max_grow + 1):
        overlaps = {n: int((probe & m).sum()) for n, m in segment_masks.items()}
        n, best = max(overlaps.items(), key=lambda kv: kv[1])
        if best > 0:
            return COUINAUD.get(n)
        probe = ndimage.binary_dilation(probe, structure=CONNECTIVITY_26)
    return None


def segment_volumes_ml(segment_masks, liver, spacing):
    """
    Volume of each Couinaud segment inside the liver mask: {'I': mL, ..., 'VIII': mL}.
    Used by LiverLink to propose a donor's graft and remnant volumes. Empty when there are no segments.
    """
    return {COUINAUD[n]: round(volume_ml(mask & liver, spacing), 1)
            for n, mask in sorted(segment_masks.items()) if n in COUINAUD}


def find_lesions(tumor, liver, spacing, segment_masks=None, min_diameter_mm=10.0, min_inside_liver=0.5):
    """
    Split the tumor mask into separate lesions and measure each one.

    Clean-up rules (the model's raw output has small fragments and some false spots):
      - a lesion must lie mostly inside the liver (`min_inside_liver`, share of its voxels);
      - a lesion smaller than `min_diameter_mm` (longest axial diameter) is dropped as a fragment.

    Returns (lesions, label_map, removed):
      lesions    list of dicts, largest first, numbered 1, 2, 3...
      label_map  int array: 0 background, n = lesion number n
      removed    how many fragments were dropped
    """
    tumor = tumor.astype(bool)
    liver = liver.astype(bool)
    labels, count = ndimage.label(tumor, structure=CONNECTIVITY_26)
    boxes = ndimage.find_objects(labels)

    kept = []
    removed = 0
    for i, box in enumerate(boxes, start=1):
        if box is None:
            continue
        component = labels[box] == i
        filled = ndimage.binary_fill_holes(component)
        inside = (component & liver[box]).sum() / component.sum()
        diameter = longest_axial_diameter_mm(filled, spacing)
        if inside < min_inside_liver or diameter < min_diameter_mm:
            removed += 1
            continue
        kept.append((i, box, filled, diameter))

    kept.sort(key=lambda k: k[2].sum(), reverse=True)  # largest lesion = lesion 1
    label_map = np.zeros(tumor.shape, dtype=np.uint8)
    lesions = []
    for number, (_, box, filled, diameter) in enumerate(kept, start=1):
        full = np.zeros(tumor.shape, dtype=bool)
        full[box] = filled
        label_map[full] = min(number, 255)
        z_slices = np.flatnonzero(full.any(axis=(1, 2)))
        lesions.append({
            'lesion_no': number,
            'volume_ml': round(volume_ml(full, spacing), 2),
            'longest_axial_diameter_mm': round(diameter, 1),
            'couinaud_segment': couinaud_segment(full, segment_masks or {}),
            'slices': [int(z_slices.min()), int(z_slices.max())],
        })
    return lesions, label_map, removed
