"""
One analysis job: CT in, masks and measurements out.

    1. load the CT: a .zip of DICOM files (one series is picked) or a NIfTI file -> ct.nii.gz
    2. TotalSegmentator, one task at a time in its own process (frees all memory after each task):
         locate    task "total" --fastest (6 mm)     -> rough liver; the CT is cropped around it (+2 cm)
                   and the tasks below run on the crop only (their masks are pasted back into the full CT)
         liver     task "total", roi_subset liver   -> liver mask
         tumor     task "liver_vessels"             -> liver_tumor mask
         segments  task "liver_segments" (optional) -> Couinaud segments I-VIII
    3. measurements.find_lesions: clean-up, lesion count, volume, diameter, segment
    4. outputs: liver.nii.gz, lesions.nii.gz (label n = lesion n), preview.png, result.json
       and, for DICOM input, segmentation.dcm (DICOM SEG for the viewer: liver, one segment per lesion and, when
       the segments task ran, the Couinaud segments I-VIII)
"""
import functools
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pydicom
import SimpleITK as sitk

import measurements

MODEL_NAME = 'TotalSegmentator'
MIN_CT_SLICES = int(os.getenv('AI_MIN_CT_SLICES', '20'))  # fewer is a few images, not a CT volume
CROP_MARGIN_MM = float(os.getenv('AI_CROP_MARGIN_MM', '20'))  # CT kept around the liver for the precise models


class PipelineError(Exception):
    """A problem with the input or a model run, reported to the caller as the job's error."""


# --------------------------------------------------------------------------- settings

@functools.cache
def device():
    import torch
    print('AI Python:', sys.executable, flush=True)
    print('Torch module:', torch.__file__, flush=True)
    return 'gpu' if torch.cuda.is_available() else 'cpu'


def model_version():
    from importlib.metadata import version
    return f'{MODEL_NAME} {version("TotalSegmentator")}'


# --------------------------------------------------------------------------- 1. input

def _safe_extract(zip_path, target):
    """Extract a zip, refusing members that would land outside `target` (zip slip)."""
    target = Path(target).resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            dest = (target / member.filename).resolve()
            if target not in dest.parents and dest != target:
                raise PipelineError(f'Unsafe path in zip: {member.filename}')
        zf.extractall(target)


def _ct_volumes(folder):
    """All CT volumes under `folder`: {(series_uid, acquisition_number): (sorted file list, description)}.

    Some series hold two scans of the same region (e.g. arterial and portal phase), told apart by
    AcquisitionNumber; each becomes its own volume. Scout images (LOCALIZER) and non-CT files are skipped."""
    found = {}
    for path in Path(folder).rglob('*'):
        if not path.is_file():
            continue
        try:
            ds = pydicom.dcmread(path, stop_before_pixels=True)
        except Exception:
            continue  # not a DICOM file (e.g. a README in the zip)
        if ds.get('Modality') != 'CT' or 'LOCALIZER' in ds.get('ImageType', []) or 'ImagePositionPatient' not in ds:
            continue
        key = (str(ds.SeriesInstanceUID), str(ds.get('AcquisitionNumber', '') or ''))
        row, col = np.array(ds.ImageOrientationPatient[:3], float), np.array(ds.ImageOrientationPatient[3:], float)
        position = float(np.dot(np.cross(row, col), np.array(ds.ImagePositionPatient, float)))  # along the slice normal
        found.setdefault(key, ([], str(ds.get('SeriesDescription', ''))))[0].append((position, str(path)))

    volumes = {}
    for key, (slices, description) in found.items():
        slices.sort()
        positions = [round(pos, 2) for pos, _ in slices]
        if len(set(positions)) != len(positions):
            raise PipelineError(f'CT series {key[0]} (acquisition {key[1] or "-"}) has two slices at the same position.')
        volumes[key] = ([path for _, path in slices], description)
    return volumes


def load_ct(input_path, work_dir, series_uid=None, acquisition_number=None):
    """Write work_dir/ct.nii.gz and return (path, info about the input, DICOM file list or None).

    Without series_uid / acquisition_number, the volume with the most slices is used (on a tie, the first
    acquisition). The DICOM files stay in work_dir/dicom until the job ends: the DICOM SEG is built from them."""
    input_path = Path(input_path)
    ct_path = Path(work_dir) / 'ct.nii.gz'
    name = input_path.name.lower()

    if name.endswith('.nii') or name.endswith('.nii.gz'):
        image = sitk.ReadImage(str(input_path))
        info = {'type': 'nifti'}
        files = None
    elif name.endswith('.zip'):
        dicom_dir = Path(work_dir) / 'dicom'
        _safe_extract(input_path, dicom_dir)
        volumes = _ct_volumes(dicom_dir)
        choices = [key for key in volumes
                   if (not series_uid or key[0] == series_uid) and (not acquisition_number or key[1] == acquisition_number)]
        if not choices:
            found = [f'series {uid}, acquisition {acq or "-"}' for uid, acq in volumes] or ['none']
            raise PipelineError('No matching CT series in the zip. CT found: ' + '; '.join(found))
        key = sorted(choices, key=lambda k: (-len(volumes[k][0]), k[1]))[0]
        files, description = volumes[key]
        reader = sitk.ImageSeriesReader()
        reader.SetFileNames(files)  # sorted by position along the slice normal
        image = reader.Execute()  # rescaled to Hounsfield units
        info = {'type': 'dicom', 'series_uid': key[0], 'acquisition_number': key[1],
                'series_description': description,
                'other_ct_volumes': [{'series_uid': uid, 'acquisition_number': acq, 'slices': len(volumes[(uid, acq)][0])}
                                     for uid, acq in volumes if (uid, acq) != key]}
    else:
        raise PipelineError('Send a .zip of DICOM files, a .nii or a .nii.gz file.')

    if image.GetDimension() != 3:
        raise PipelineError(f'Expected a 3D CT, got {image.GetDimension()} dimensions.')
    slices = image.GetSize()[2]
    if slices < MIN_CT_SLICES:  # TotalSegmentator resamples a thin stack to 0 slices and crashes
        raise PipelineError(f'The CT has only {slices} slice(s); at least {MIN_CT_SLICES} are needed '
                            '(send the whole series, not single images).')
    sitk.WriteImage(image, str(ct_path))
    info.update({'size_xyz': list(image.GetSize()), 'spacing_mm_xyz': [round(s, 3) for s in image.GetSpacing()]})
    return ct_path, info, files


# --------------------------------------------------------------------------- 2. model

def _totalsegmentator_command():
    exe = Path(sys.executable).parent / ('TotalSegmentator.exe' if os.name == 'nt' else 'TotalSegmentator')
    return [str(exe)] if exe.exists() else ['TotalSegmentator']


def run_task(ct_path, out_dir, task, fast=False, fastest=False, roi_subset=None):
    """Run one TotalSegmentator task in a separate process."""
    cmd = _totalsegmentator_command() + ['-i', str(ct_path), '-o', str(out_dir), '-ta', task, '-d', device(),
                                         '--nr_thr_resamp', os.getenv('AI_RESAMPLE_THREADS', '1'),
                                         '--nr_thr_saving', os.getenv('AI_SAVING_THREADS', '1')]
    if roi_subset:
        cmd += ['--roi_subset', *roi_subset]
    if fastest:
        cmd.append('--fastest')  # 6 mm model: rough, but needs little memory on a whole CT
    elif fast:
        cmd.append('--fast')
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or '').strip().splitlines()[-15:]
        raise PipelineError(f'TotalSegmentator task "{task}" failed:\n' + '\n'.join(tail))


def _read_mask(path):
    return sitk.GetArrayFromImage(sitk.ReadImage(str(path))) > 0


def crop_to_liver(ct_path, rough_liver_path, out_path, margin_mm=CROP_MARGIN_MM):
    """Write the CT cut down to the rough liver's bounding box (+ margin_mm on every side) to out_path.

    Returns the box as numpy slices (z, y, x) of the full CT, for pasting the crop's masks back."""
    image = sitk.ReadImage(str(ct_path))
    rough = _read_mask(rough_liver_path)
    if not rough.any():
        raise PipelineError('No liver was found in this CT. Check that the series covers the upper abdomen.')
    points = np.argwhere(rough)
    margin = np.array([int(np.ceil(margin_mm / s)) for s in reversed(image.GetSpacing())])  # z, y, x
    low = np.maximum(points.min(axis=0) - margin, 0)
    high = np.minimum(points.max(axis=0) + 1 + margin, rough.shape)
    (z0, y0, x0), (z1, y1, x1) = low.tolist(), high.tolist()
    sitk.WriteImage(image[x0:x1, y0:y1, z0:z1], str(out_path))  # SimpleITK indexes x, y, z; keeps the position
    return np.s_[z0:z1, y0:y1, x0:x1]


def _paste(mask, box, shape):
    """A mask of the cropped CT placed back into an empty full-size mask."""
    full = np.zeros(shape, dtype=bool)
    full[box] = mask
    return full


def _segment_masks(folder):
    """{1..8: mask} from the liver_segments output (file names end with the segment number)."""
    masks = {}
    for path in Path(folder).glob('*.nii.gz'):
        match = re.search(r'(\d)\.nii\.gz$', path.name)
        if match and 1 <= int(match.group(1)) <= 8:
            masks[int(match.group(1))] = _read_mask(path)
    return masks


# --------------------------------------------------------------------------- 3-4. measure and save

def _save_like(array, reference, path):
    image = sitk.GetImageFromArray(array)
    image.CopyInformation(reference)
    sitk.WriteImage(image, str(path))


def save_preview(ct, liver, label_map, lesions, path):
    """PNG of the axial slice with the most tumor (or the middle of the liver): green liver, red lesions."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    tumor = label_map > 0
    if tumor.any():
        z = int(tumor.sum(axis=(1, 2)).argmax())
    else:
        liver_slices = np.flatnonzero(liver.any(axis=(1, 2)))
        z = int(liver_slices[len(liver_slices) // 2]) if len(liver_slices) else ct.shape[0] // 2

    fig, ax = plt.subplots(figsize=(7, 7))
    ax.imshow(np.clip(ct[z], -100, 250), cmap='gray')
    if liver[z].any():
        ax.contour(liver[z], colors='lime', linewidths=1)
    if tumor[z].any():
        ax.contour(tumor[z], colors='red', linewidths=1)
    for lesion in lesions:
        ys, xs = np.nonzero(label_map[z] == lesion['lesion_no'])
        if len(xs):
            ax.text(xs.mean(), ys.mean(), str(lesion['lesion_no']), color='yellow', fontsize=12, ha='center')
    ax.set_title(f'Slice {z}: liver (green), lesions (red)')
    ax.axis('off')
    fig.savefig(path, bbox_inches='tight', dpi=100)
    plt.close(fig)


def write_dicom_seg(dicom_files, ct_image, liver, label_map, lesions, path, segment_masks=None):
    """DICOM SEG for the viewer: segment 1 = liver, segment n+1 = lesion n, then one segment per Couinaud
    segment found (label "Couinaud I" ... "Couinaud VIII", inside the liver mask), numbered after the lesions so
    the liver and lesion numbers stay the same with or without them. segment_masks: {1..8: mask} or None.

    Each DICOM file gets the mask slice at its own ImagePositionPatient, so the result does not
    depend on file names, InstanceNumber or the slice order the viewer uses. Masks come from the
    same grid as ct_image (read from these files), so rows and columns match the DICOM pixels."""
    import highdicom as hd
    from pydicom.sr.codedict import codes

    sources = [pydicom.dcmread(f, stop_before_pixels=True) for f in dicom_files]
    slice_of = [ct_image.TransformPhysicalPointToIndex([float(v) for v in ds.ImagePositionPatient])[2]
                for ds in sources]
    if sorted(slice_of) != list(range(liver.shape[0])):
        raise PipelineError('DICOM slice positions do not match the CT volume; DICOM SEG not written.')

    couinaud = [(n, segment_masks[n] & liver) for n in sorted(segment_masks or {}) if n in measurements.COUINAUD]
    couinaud = [(n, mask) for n, mask in couinaud if mask.any()]
    masks = [liver] + [label_map == lesion['lesion_no'] for lesion in lesions] + [mask for _, mask in couinaud]
    pixels = np.stack([np.stack([mask[z] for mask in masks], axis=-1) for z in slice_of])

    algorithm = hd.AlgorithmIdentificationSequence(
        name=MODEL_NAME, version=model_version().split()[-1], family=codes.cid7162.ArtificialIntelligence)

    def segment(number, label, category, kind):
        return hd.seg.SegmentDescription(
            segment_number=number, segment_label=label, segmented_property_category=category,
            segmented_property_type=kind, algorithm_type=hd.seg.SegmentAlgorithmTypeValues.AUTOMATIC,
            algorithm_identification=algorithm)

    descriptions = [segment(1, 'Liver', codes.SCT.Organ, codes.SCT.Liver)]
    for lesion in lesions:
        descriptions.append(segment(lesion['lesion_no'] + 1, f"Lesion {lesion['lesion_no']}",
                                    codes.SCT.MorphologicallyAbnormalStructure, codes.SCT.Neoplasm))
    for k, (n, _) in enumerate(couinaud):
        descriptions.append(segment(len(lesions) + 2 + k, f'Couinaud {measurements.COUINAUD[n]}',
                                    codes.SCT.Organ, codes.SCT.Liver))

    seg = hd.seg.Segmentation(
        source_images=sources, pixel_array=pixels, segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=descriptions, series_instance_uid=hd.UID(), series_number=900,
        sop_instance_uid=hd.UID(), instance_number=1, manufacturer='LiverLink',
        manufacturer_model_name='LiverLink AI service', software_versions=model_version(),
        device_serial_number='none',
        series_description=f"AI liver{', segments' if couinaud else ''} and lesions (needs review)",
        content_label='AI_LIVER', content_description='AI suggestion, needs radiologist review')
    seg.save_as(str(path))


def add_segment_masks(job_dir, input_path, lesions, series_uid=None, acquisition_number=None,
                      on_step=lambda step: None):
    """Add the Couinaud segment masks to the DICOM SEG of a finished job, without running the whole analysis again.

    Only the liver_segments task runs, on the CT around the job's own liver mask; the job's liver and lesion masks
    are reused as they are, so its measurements (and the radiologist's review of them) do not change. The DICOM
    files of the series are sent again (input_path, a .zip): the SEG refers to them. job_dir/segmentation.dcm is
    replaced. Returns the segment volumes {'I': mL, ...}."""
    job_dir = Path(job_dir)
    work = job_dir / 'masks_work'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    try:
        on_step('preparing')
        ct_path, _, dicom_files = load_ct(input_path, work, series_uid, acquisition_number)
        if not dicom_files:
            raise PipelineError('Send the DICOM files of the series (.zip): the segmentation file refers to them.')
        reference = sitk.ReadImage(str(ct_path))
        liver_path = job_dir / 'liver.nii.gz'
        if not liver_path.exists() or not (job_dir / 'lesions.nii.gz').exists():
            raise PipelineError('The masks of this job are no longer stored: run the whole analysis again.')
        liver = _read_mask(liver_path)
        label_map = sitk.GetArrayFromImage(sitk.ReadImage(str(job_dir / 'lesions.nii.gz'))).astype(np.uint8)
        shape = tuple(reversed(reference.GetSize()))
        if liver.shape != shape or label_map.shape != shape:
            raise PipelineError('These DICOM files do not form the CT this job analysed (different size).')

        crop_path = work / 'ct_liver.nii.gz'
        box = crop_to_liver(ct_path, liver_path, crop_path)
        on_step('segments')
        run_task(crop_path, work / 'ts_segments', 'liver_segments')
        segment_masks = {n: _paste(m, box, shape) for n, m in _segment_masks(work / 'ts_segments').items()}
        if not segment_masks:
            raise PipelineError('The segments model found no Couinaud segment in this CT.')

        on_step('dicom_seg')
        write_dicom_seg(dicom_files, reference, liver, label_map, lesions, work / 'segmentation.dcm', segment_masks)
        os.replace(work / 'segmentation.dcm', job_dir / 'segmentation.dcm')
        spacing_zyx = tuple(reversed(reference.GetSpacing()))
        return measurements.segment_volumes_ml(segment_masks, liver, spacing_zyx)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def analyse(job_dir, input_path, series_uid=None, acquisition_number=None, include_segments=True, fast_liver=None,
            min_diameter_mm=10.0, on_step=lambda step: None):
    """Run the whole job. Returns the result dict (also saved as result.json by the caller).
    The caller deletes job_dir/dicom afterwards."""
    job_dir = Path(job_dir)
    timings, warnings = {}, []
    if fast_liver is None:
        fast_liver = device() == 'cpu'  # on a CPU, the 3 mm liver model is much faster

    def timed(step, fn, *args, **kwargs):
        on_step(step)
        start = time.perf_counter()
        value = fn(*args, **kwargs)
        timings[step] = round(time.perf_counter() - start, 1)
        return value

    ct_path, input_info, dicom_files = timed('preparing', load_ct, input_path, job_dir, series_uid, acquisition_number)

    # Find the liver roughly on the whole CT (6 mm, little memory), then run the precise models only on the
    # CT around it: a fraction of the memory and time. Their masks are pasted back into the full CT grid.
    timed('locating', run_task, ct_path, job_dir / 'ts_rough', 'total', fastest=True, roi_subset=['liver'])
    crop_path = job_dir / 'ct_liver.nii.gz'
    box = crop_to_liver(ct_path, job_dir / 'ts_rough' / 'liver.nii.gz', crop_path)

    timed('liver', run_task, crop_path, job_dir / 'ts_liver', 'total', fast=fast_liver, roi_subset=['liver'])
    timed('tumor', run_task, crop_path, job_dir / 'ts_tumor', 'liver_vessels')
    segments_done = False
    if include_segments:
        try:
            timed('segments', run_task, crop_path, job_dir / 'ts_segments', 'liver_segments')
            segments_done = True
        except PipelineError as exc:
            warnings.append(f'Couinaud segments skipped: {exc}')

    on_step('measuring')
    start = time.perf_counter()
    reference = sitk.ReadImage(str(ct_path))
    spacing_zyx = tuple(reversed(reference.GetSpacing()))
    shape = tuple(reversed(reference.GetSize()))  # z, y, x
    liver = _paste(_read_mask(job_dir / 'ts_liver' / 'liver.nii.gz'), box, shape)
    tumor_file = job_dir / 'ts_tumor' / 'liver_tumor.nii.gz'
    tumor = _paste(_read_mask(tumor_file), box, shape) if tumor_file.exists() else np.zeros_like(liver)
    segment_masks = ({n: _paste(m, box, shape) for n, m in _segment_masks(job_dir / 'ts_segments').items()}
                     if segments_done else {})

    lesions, label_map, removed = measurements.find_lesions(tumor, liver, spacing_zyx, segment_masks,
                                                            min_diameter_mm=min_diameter_mm)
    _save_like(liver.astype(np.uint8), reference, job_dir / 'liver.nii.gz')
    _save_like(label_map, reference, job_dir / 'lesions.nii.gz')
    save_preview(sitk.GetArrayFromImage(reference), liver, label_map, lesions, job_dir / 'preview.png')
    timings['measuring'] = round(time.perf_counter() - start, 1)

    if dicom_files:
        try:
            timed('dicom_seg', write_dicom_seg, dicom_files, reference, liver, label_map, lesions,
                  job_dir / 'segmentation.dcm', segment_masks)
        except Exception as exc:  # the measurements are still valid without the SEG file
            warnings.append(f'DICOM SEG not written: {exc}')

    for folder in ('ts_rough', 'ts_liver', 'ts_tumor', 'ts_segments'):  # keep only the combined outputs
        shutil.rmtree(job_dir / folder, ignore_errors=True)
    crop_path.unlink(missing_ok=True)

    return {
        'model_version': model_version(),
        'device': device(),
        'liver_model': '3 mm (fast)' if fast_liver else '1.5 mm (full)',
        'input': input_info,
        'liver_volume_ml': round(measurements.volume_ml(liver, spacing_zyx), 1),
        # Couinaud segment volumes (empty when the segments step was skipped): donor graft / remnant split
        'segment_volumes_ml': measurements.segment_volumes_ml(segment_masks, liver, spacing_zyx),
        'lesion_count': len(lesions),
        'total_lesion_volume_ml': round(sum(l['volume_ml'] for l in lesions), 2),
        'lesions': lesions,
        'fragments_removed': removed,
        'min_lesion_diameter_mm': min_diameter_mm,
        'warnings': warnings,
        'timings_s': timings,
    }


