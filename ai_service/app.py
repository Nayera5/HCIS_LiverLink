"""
LiverLink AI service: liver and lesion segmentation with TotalSegmentator.

Run:   .venv\\Scripts\\python -m uvicorn app:app --host 127.0.0.1 --port 8100
Docs:  http://127.0.0.1:8100/docs   (try every endpoint from the browser)

    POST /jobs                      upload a CT (.zip of DICOM, .nii, .nii.gz) -> 202 {job_id}
    GET  /jobs                      recent jobs
    GET  /jobs/{id}                 status (queued, running, completed, failed), step and result
    GET  /jobs/{id}/preview.png     slice with the most tumor: liver green, lesions red
    GET  /jobs/{id}/files/{name}    segmentation.dcm (DICOM SEG, DICOM input only), liver.nii.gz,
                                    lesions.nii.gz, ct.nii.gz, result.json
    POST /jobs/{id}/segment-masks   add the Couinaud segment masks to a finished job's DICOM SEG (the series'
                                    DICOM .zip again); only the segments model runs. Its state: job['masks']
    GET  /health                    device, queue length

Jobs run one at a time in a background thread, so an upload returns at once. Each job has a folder
in AI_DATA_DIR with job.json, so finished results survive a restart.

Settings (environment variables, all optional):
    AI_SERVICE_KEY        if set, every request must send the header  X-API-Key: <key>
    AI_DATA_DIR           job folders (default: ./data)
    AI_MIN_LESION_MM      lesions smaller than this diameter are dropped as fragments (default 10)
    AI_SEGMENTS           run the Couinaud segment task: 1 or 0 (default 1)
    AI_MAX_UPLOAD_MB      largest upload accepted (default 1024)
"""
import json
import os
import queue
import shutil
import threading
import traceback
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse

import pipeline

DATA_DIR = Path(os.getenv('AI_DATA_DIR', Path(__file__).parent / 'data'))
API_KEY = os.getenv('AI_SERVICE_KEY', '')
MIN_LESION_MM = float(os.getenv('AI_MIN_LESION_MM', '10'))
RUN_SEGMENTS = os.getenv('AI_SEGMENTS', '1') == '1'
MAX_UPLOAD_BYTES = int(os.getenv('AI_MAX_UPLOAD_MB', '1024')) * 1024 * 1024
DOWNLOADABLE = {'segmentation.dcm', 'liver.nii.gz', 'lesions.nii.gz', 'ct.nii.gz', 'result.json'}

jobs = {}                # job_id -> job dict (also saved as data/<job_id>/job.json)
jobs_lock = threading.Lock()
work_queue = queue.Queue()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _save(job):
    path = DATA_DIR / job['job_id'] / 'job.json'
    path.write_text(json.dumps(job, indent=2), encoding='utf-8')


def _update(job_id, **changes):
    with jobs_lock:
        job = jobs[job_id]
        job.update(changes)
        _save(job)
        return dict(job)


def check_key(x_api_key: str = Header(default='')):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail='Missing or wrong X-API-Key header.')


def _get_job(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail='No such job.')
    return dict(job)


# --------------------------------------------------------------------------- worker

def _masks_work(job_id):
    """A segment-masks request (POST /jobs/{id}/segment-masks): the job itself stays completed meanwhile."""
    job = _get_job(job_id)
    job_dir = DATA_DIR / job_id
    masks = dict(job['masks'], status='running', step='starting', started_at=_now())
    _update(job_id, masks=masks)
    try:
        volumes = pipeline.add_segment_masks(
            job_dir, job_dir / 'masks_input.zip', (job['result'] or {}).get('lesions', []),
            series_uid=job['series_uid'] or None, acquisition_number=job.get('acquisition_number') or None,
            on_step=lambda step: _update(job_id, masks=dict(masks, step=step)))
        result = dict(job['result'], segment_volumes_ml=volumes)
        (job_dir / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        _update(job_id, result=result, masks=dict(masks, status='completed', step='done', finished_at=_now()))
    except pipeline.PipelineError as exc:
        _update(job_id, masks=dict(masks, status='failed', finished_at=_now(), error=str(exc)))
    except Exception:
        _update(job_id, masks=dict(masks, status='failed', finished_at=_now(), error=traceback.format_exc(limit=5)))
    finally:
        (job_dir / 'masks_input.zip').unlink(missing_ok=True)


def _worker():
    while True:
        item = work_queue.get()
        if isinstance(item, tuple):  # ('masks', job_id)
            try:
                _masks_work(item[1])
            finally:
                work_queue.task_done()
            continue
        job_id = item
        job = _update(job_id, status='running', step='starting', started_at=_now())
        job_dir = DATA_DIR / job_id
        try:
            result = pipeline.analyse(
                job_dir, job_dir / job['input_file'], series_uid=job['series_uid'] or None,
                acquisition_number=job.get('acquisition_number') or None,
                include_segments=job['include_segments'], min_diameter_mm=MIN_LESION_MM,
                on_step=lambda step: _update(job_id, step=step))
            (job_dir / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
            (job_dir / job['input_file']).unlink(missing_ok=True)  # the CT is kept as ct.nii.gz
            _update(job_id, status='completed', step='done', finished_at=_now(), result=result)
        except pipeline.PipelineError as exc:
            _update(job_id, status='failed', finished_at=_now(), error=str(exc))
        except Exception:  # keep the worker alive whatever happens in one job
            _update(job_id, status='failed', finished_at=_now(), error=traceback.format_exc(limit=5))
        finally:
            shutil.rmtree(job_dir / 'dicom', ignore_errors=True)  # extracted DICOM files, only needed during the job
            work_queue.task_done()


def _load_jobs_and_start_worker():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for path in sorted(DATA_DIR.glob('*/job.json')):
        job = json.loads(path.read_text(encoding='utf-8'))
        if job['status'] == 'running':  # the service stopped in the middle of this job
            job.update(status='failed', error='The AI service restarted while this job was running.')
        if (job.get('masks') or {}).get('status') in ('queued', 'running'):
            job['masks'].update(status='failed', error='The AI service restarted: ask for the segment masks again.')
        jobs[job['job_id']] = job
        _save(job)
    for job in sorted(jobs.values(), key=lambda j: j['created_at']):
        if job['status'] == 'queued':
            work_queue.put(job['job_id'])
    threading.Thread(target=_worker, daemon=True, name='ai-worker').start()


@asynccontextmanager
async def lifespan(app):
    _load_jobs_and_start_worker()
    yield


app = FastAPI(title='LiverLink AI service', version='1.0', lifespan=lifespan)


# --------------------------------------------------------------------------- API

@app.get('/health', dependencies=[Depends(check_key)])
def health():
    return {'status': 'ok', 'device': pipeline.device(), 'queue_length': work_queue.qsize(),
            'model_version': pipeline.model_version()}


@app.post('/jobs', status_code=202, dependencies=[Depends(check_key)])
def create_job(file: UploadFile = File(..., description='.zip of DICOM files, .nii or .nii.gz'),
               series_uid: str = Form(default='', description='Optional: which CT series in the zip'),
               acquisition_number: str = Form(default='', description='Optional: which scan, when a series holds '
                                                                       'several (e.g. arterial and portal phase)'),
               include_segments: bool = Form(default=RUN_SEGMENTS, description='Run the Couinaud segment task')):
    name = (file.filename or '').lower()
    suffix = next((s for s in ('.nii.gz', '.nii', '.zip') if name.endswith(s)), None)
    if suffix is None:
        raise HTTPException(status_code=400, detail='Send a .zip of DICOM files, a .nii or a .nii.gz file.')

    job_id = uuid.uuid4().hex
    job_dir = DATA_DIR / job_id
    job_dir.mkdir(parents=True)
    input_file = 'input' + suffix
    size = 0
    with open(job_dir / input_file, 'wb') as out:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                out.close()
                shutil.rmtree(job_dir, ignore_errors=True)
                raise HTTPException(status_code=413, detail='The file is too large.')
            out.write(chunk)

    job = {'job_id': job_id, 'status': 'queued', 'step': 'waiting', 'file_name': file.filename,
           'input_file': input_file, 'series_uid': series_uid.strip(), 'acquisition_number': acquisition_number.strip(), 'include_segments': include_segments,
           'created_at': _now(), 'started_at': None, 'finished_at': None, 'result': None, 'error': None}
    with jobs_lock:
        jobs[job_id] = job
        _save(job)
    work_queue.put(job_id)
    return {'job_id': job_id, 'status': 'queued', 'jobs_ahead': work_queue.qsize() - 1}


@app.post('/jobs/{job_id}/segment-masks', status_code=202, dependencies=[Depends(check_key)])
def add_segment_masks(job_id: str, file: UploadFile = File(..., description='.zip of the DICOM files of the series')):
    """Add the Couinaud segment masks to the DICOM SEG of a finished job (only the segments model runs)."""
    job = _get_job(job_id)
    job_dir = DATA_DIR / job_id
    if job['status'] != 'completed':
        raise HTTPException(status_code=409, detail=f'The job is {job["status"]}.')
    if not (job_dir / 'liver.nii.gz').exists():
        raise HTTPException(status_code=409, detail='The masks of this job are no longer stored.')
    if (job.get('masks') or {}).get('status') in ('queued', 'running'):
        raise HTTPException(status_code=409, detail='The segment masks of this job are already being made.')
    if not (file.filename or '').lower().endswith('.zip'):
        raise HTTPException(status_code=400, detail='Send a .zip of the DICOM files of the series.')
    size = 0
    with open(job_dir / 'masks_input.zip', 'wb') as out:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                out.close()
                (job_dir / 'masks_input.zip').unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail='The file is too large.')
            out.write(chunk)
    _update(job_id, masks={'status': 'queued', 'step': 'waiting', 'requested_at': _now(), 'started_at': None,
                           'finished_at': None, 'error': None})
    work_queue.put(('masks', job_id))
    return {'job_id': job_id, 'status': 'queued', 'jobs_ahead': work_queue.qsize() - 1}


@app.get('/jobs', dependencies=[Depends(check_key)])
def list_jobs(limit: int = 20):
    with jobs_lock:
        recent = sorted(jobs.values(), key=lambda j: j['created_at'], reverse=True)[:limit]
        return [{k: j[k] for k in ('job_id', 'status', 'step', 'file_name', 'created_at', 'finished_at')}
                for j in recent]


@app.get('/jobs/{job_id}', dependencies=[Depends(check_key)])
def get_job(job_id: str):
    return _get_job(job_id)


@app.get('/jobs/{job_id}/preview.png', dependencies=[Depends(check_key)])
def get_preview(job_id: str):
    return get_file(job_id, 'preview.png')


@app.get('/jobs/{job_id}/files/{name}', dependencies=[Depends(check_key)])
def get_file(job_id: str, name: str):
    job = _get_job(job_id)
    if job['status'] != 'completed':
        raise HTTPException(status_code=409, detail=f'The job is {job["status"]}.')
    if name not in DOWNLOADABLE | {'preview.png'}:
        raise HTTPException(status_code=404, detail='No such file.')
    path = DATA_DIR / job_id / name
    if not path.exists():
        raise HTTPException(status_code=404, detail='No such file.')
    return FileResponse(path)
