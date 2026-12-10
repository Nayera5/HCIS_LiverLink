# LiverLink AI service

A small web service that segments the liver and liver lesions on a CT with
[TotalSegmentator](https://github.com/wasserth/TotalSegmentator) and returns the measurements the
CDSS needs: liver volume and, for each lesion, its volume, longest axial diameter and Couinaud segment.

It runs separately from the Django backend, in its own Python environment, so PyTorch never loads
into Django. Later, Django will send scans here and read back the results (spec module 9).

The AI only measures. A radiologist reviews the results, and the CDSS uses only confirmed values.

## Install (Windows, once)

```powershell
cd ai_service
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
# CPU-only PyTorch (much smaller). With an NVIDIA GPU use the CUDA index from pytorch.org instead.
.venv\Scripts\python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
.venv\Scripts\python -m pip install -r requirements.txt
```

The first job downloads the model weights (a few hundred MB per task) to `%USERPROFILE%\.totalsegmentator`.
That first run is slow; later runs are not.

## Run

```powershell
cd ai_service
.venv\Scripts\python -m uvicorn app:app --host 127.0.0.1 --port 8100
```

Open <http://127.0.0.1:8100/docs>, the interactive API page:

1. **POST /jobs** → *Try it out* → choose a file → *Execute*. Copy the `job_id`.
   - a `.zip` of a DICOM study or series (the CT series with the most slices is used, or give `series_uid`), or
     - some series hold two scans of the same region (e.g. arterial and portal phase, HCC_002 does); they are
       split by AcquisitionNumber, the first is used, and the others are listed in `other_ct_volumes`.
       Give `acquisition_number` to pick another one.
   - a `.nii` / `.nii.gz` CT volume.
2. **GET /jobs/{job_id}**: repeat until `status` is `completed` (or `failed`, with the `error`).
   `step` shows where it is: preparing, liver, tumor, segments, measuring, dicom_seg.
3. **GET /jobs/{job_id}/preview.png**: the slice with the most tumor (liver green, lesions red, numbered).
4. **GET /jobs/{job_id}/files/lesions.nii.gz**: lesion label map (lesion *n* has value *n*), and
   `liver.nii.gz`, `ct.nii.gz`, `result.json`. Open them in 3D Slicer to scroll through every slice.
5. **GET /jobs/{job_id}/files/segmentation.dcm** (DICOM input only): the result as a DICOM SEG for the viewer.

## DICOM SEG for the viewer

For a DICOM upload, the job also writes `segmentation.dcm`, one DICOM SEG object:

- segment 1 = **Liver**, segment *n + 1* = **Lesion *n*** (same numbers as `lesions` in the result);
- only slices with something on them are stored; each stored frame names its CT slice by
  **SOPInstanceUID** (in `PerFrameFunctionalGroupsSequence → DerivationImageSequence → SourceImageSequence`)
  and has the same rows × columns as that CT image, so pixel (row, col) of the mask = pixel (row, col) of the image;
- the frames are placed by each CT file's ImagePositionPatient, never by file name, InstanceNumber or order
  (checked by `test_dicom_seg.py`);
- series description "AI liver and lesions (needs review)": show it as an AI suggestion.

A NIfTI upload has no DICOM UIDs, so it gets only the NIfTI files.

From the command line instead:

```powershell
curl.exe -F "file=@HCC_002.zip" http://127.0.0.1:8100/jobs
curl.exe http://127.0.0.1:8100/jobs/<job_id>
```

## What a result looks like (example values, not a real run)

```json
{
  "model_version": "TotalSegmentator 2.x",
  "device": "cpu",
  "liver_model": "3 mm (fast)",
  "liver_volume_ml": 2650.4,
  "lesion_count": 2,
  "total_lesion_volume_ml": 301.2,
  "lesions": [
    {"lesion_no": 1, "volume_ml": 290.1, "longest_axial_diameter_mm": 98.4,
     "couinaud_segment": "VII", "slices": [12, 71]}
  ],
  "fragments_removed": 3,
  "warnings": [],
  "timings_s": {"preparing": 4.1, "liver": 60.2, "tumor": 240.5, "segments": 230.8, "measuring": 6.3}
}
```

## Speed

| Where | What to expect |
|---|---|
| NVIDIA GPU (for example a Colab T4) | about 1–2 minutes for all three tasks |
| CPU (this laptop) | several minutes per task; the liver uses the 3 mm *fast* model automatically |

What the service does to stay fast:

- Uploads return at once; jobs run one at a time in the background.
- Only the liver is segmented (`--roi_subset liver`), not all 117 structures. The tumor and segment
  tasks crop the scan around the liver first.
- On a CPU, the liver uses the 3 mm model (much faster; slightly less precise outline).
- Each task runs in its own process, so its memory is released when it ends (important with 6 GB RAM).
- To skip the Couinaud segments, send `include_segments=false` (or set `AI_SEGMENTS=0`). That saves one task.

## Settings (environment variables, optional)

| Variable | Default | Meaning |
|---|---|---|
| `AI_SERVICE_KEY` | empty | If set, every request needs the header `X-API-Key: <key>` |
| `AI_DATA_DIR` | `./data` | Where job folders are kept |
| `AI_MIN_LESION_MM` | `10` | Lesions with a smaller longest diameter are dropped as fragments |
| `AI_SEGMENTS` | `1` | `0` skips the Couinaud segment task |
| `AI_MAX_UPLOAD_MB` | `1024` | Largest upload accepted |
| `AI_RESAMPLE_THREADS`, `AI_SAVING_THREADS` | `1` | TotalSegmentator worker threads (more is faster but uses more RAM) |
| `AI_CROP_MARGIN_MM` | `20` | The precise models run only on the CT around the roughly located liver, plus this margin (less memory and time) |
| `AI_MIN_CT_SLICES` | `20` | A CT with fewer slices is refused (single images are not a volume) |
| `TOTALSEG_HOME_DIR` | `%USERPROFILE%\.totalsegmentator` | Where TotalSegmentator keeps its model weights (`nnunet\results\Dataset...`). Set it to use weights copied from someone else, or to keep them on another drive |

## Clean-up rules applied to the model output

- A lesion must lie mostly (≥ 50 %) inside the liver mask.
- Lesions smaller than `AI_MIN_LESION_MM` are dropped (counted in `fragments_removed`).
- Holes inside a lesion are filled.

## Tests

```powershell
.venv\Scripts\python -m unittest -v
```

## Files

| File | Purpose |
|---|---|
| `app.py` | FastAPI endpoints, job queue and background worker |
| `pipeline.py` | One job: load the CT, run TotalSegmentator, save the outputs |
| `measurements.py` | Lesion split, clean-up, volume, diameter and Couinaud segment (numpy/scipy only) |
| `test_measurements.py` | Unit tests for `measurements.py` |
| `test_dicom_seg.py` | Checks that every DICOM SEG frame matches its own CT slice (fake DICOM series, no model) |
