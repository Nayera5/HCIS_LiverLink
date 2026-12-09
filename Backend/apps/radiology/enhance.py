"""Image processing & enhancement for DICOM slices.

Pipeline (order matters):
    raw pixels -> modality values (HU for CT) -> filter -> window/level -> 8-bit

Filtering runs on the real modality values, before windowing, so a narrow
window does not throw away information the filter needs.

Every function here takes and returns a 2D float32 numpy array, so the same
functions work on axial, sagittal or coronal slices produced by MPR.
"""

import numpy as np
import SimpleITK as sitk


class EnhancementError(ValueError):
    pass


# Strength is a 0..1 knob from the UI, mapped to each filter's own parameter.
FILTERS = {
    "none": "No filter",
    "gaussian": "Smoothing (Gaussian)",
    "sharpen": "Sharpening (unsharp mask)",
    "median": "Noise reduction (median)",
    "bilateral": "Noise reduction (bilateral, edge-preserving)",
    "anisotropic": "Noise reduction (anisotropic diffusion)",
}

# CT presets for liver transplant work-up: (center, width) in Hounsfield units.
#   liver   - parenchyma and focal lesions (HCC)
#   vessels - CT angiography: hepatic artery, portal vein, donor vascular anatomy
#   abdomen - general soft tissue (spleen, ascites, kidneys)
#   lung    - chest staging for metastases (Milan criteria)
#   bone    - bone metastases during staging
WINDOW_PRESETS = {
    "liver": (60, 160),
    "vessels": (150, 600),
    "abdomen": (40, 400),
    "lung": (-600, 1500),
    "bone": (400, 1800),
}


def modality_pixels(ds):
    """Return the slice as float32 modality values (Hounsfield units for CT)."""
    try:
        pixels = ds.pixel_array
    except Exception as exc:
        raise EnhancementError(
            "The DICOM pixel data cannot be decoded. A compressed codec may be required."
        ) from exc

    ndim = getattr(pixels, "ndim", 0)
    if ndim == 3:
        pixels = pixels[0]
    elif ndim != 2:
        raise EnhancementError("Only 2D DICOM images are supported.")

    pixels = pixels.astype(np.float32)
    slope = float(getattr(ds, "RescaleSlope", 1) or 1)
    intercept = float(getattr(ds, "RescaleIntercept", 0) or 0)
    return pixels * slope + intercept


def default_window(ds, pixels):
    """Window stored in the DICOM header, else the full pixel range."""
    center = getattr(ds, "WindowCenter", None)
    width = getattr(ds, "WindowWidth", None)
    if center is not None and width is not None:
        try:
            center = float(np.asarray(center, dtype=float).flat[0])
            width = float(np.asarray(width, dtype=float).flat[0])
            if width > 0:
                return center, width
        except (TypeError, ValueError):
            pass
    low, high = float(pixels.min()), float(pixels.max())
    width = max(high - low, 1.0)
    return low + width / 2, width


def apply_filter(pixels, name="none", strength=0.5):
    """Apply a smoothing, sharpening or denoising filter. strength is 0..1."""
    if name not in FILTERS:
        raise EnhancementError(f"Unknown filter '{name}'.")
    if name == "none":
        return pixels
    strength = float(np.clip(strength, 0.0, 1.0))
    if strength == 0:
        return pixels

    image = sitk.GetImageFromArray(pixels.astype(np.float32))

    if name == "gaussian":
        sigma = 0.3 + strength * 2.7  # 0.3 .. 3 px
        out = sitk.SmoothingRecursiveGaussian(image, sigma)

    elif name == "sharpen":
        # Unsharp mask: original + amount * (original - blurred)
        blurred = sitk.SmoothingRecursiveGaussian(image, 1.0)
        amount = 0.3 + strength * 2.2  # 0.3 .. 2.5
        out = image + (image - blurred) * amount

    elif name == "median":
        radius = 1 + int(round(strength * 2))  # 1 .. 3 px (3x3 .. 7x7)
        out = sitk.Median(image, [radius, radius])

    elif name == "bilateral":
        # Range sigma scaled to the image's intensity spread, so it behaves the
        # same on CT (HU) and MR (arbitrary units).
        spread = float(np.percentile(pixels, 99) - np.percentile(pixels, 1)) or 1.0
        out = sitk.Bilateral(
            image,
            domainSigma=1.0 + strength * 3.0,
            rangeSigma=spread * (0.02 + strength * 0.13),
        )

    elif name == "anisotropic":
        out = sitk.CurvatureAnisotropicDiffusion(
            image,
            timeStep=0.0625,
            conductanceParameter=1.0 + strength * 3.0,
            numberOfIterations=3 + int(round(strength * 12)),
        )

    return sitk.GetArrayFromImage(out).astype(np.float32)


def apply_window(pixels, center, width, invert=False):
    """Map modality values to 0..255 using window center / width."""
    width = max(float(width), 1.0)
    low = float(center) - width / 2
    out = np.clip((pixels - low) * 255.0 / width, 0, 255).astype(np.uint8)
    return 255 - out if invert else out


def render(ds, center=None, width=None, filter_name="none", strength=0.5, invert=False):
    """Full pipeline: DICOM dataset -> enhanced 8-bit 2D array."""
    pixels = modality_pixels(ds)
    if center is None or width is None:
        center, width = default_window(ds, pixels)
    pixels = apply_filter(pixels, filter_name, strength)
    # MONOCHROME1 stores inverted grey levels; display it the normal way round.
    monochrome1 = str(getattr(ds, "PhotometricInterpretation", "")).strip().upper() == "MONOCHROME1"
    return apply_window(pixels, center, width, invert=invert != monochrome1)


def image_info(ds):
    """Metadata the viewer needs to set up its window/level controls."""
    pixels = modality_pixels(ds)
    center, width = default_window(ds, pixels)
    return {
        "modality": str(getattr(ds, "Modality", "") or ""),
        "rows": int(pixels.shape[0]),
        "columns": int(pixels.shape[1]),
        "min_value": float(pixels.min()),
        "max_value": float(pixels.max()),
        "default_window": {"center": center, "width": width},
        "presets": {k: {"center": c, "width": w} for k, (c, w) in WINDOW_PRESETS.items()},
        "filters": FILTERS,
    }
