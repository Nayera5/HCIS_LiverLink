"""
Talks to the AI service (ai_service/ in this repository, settings.AI_SERVICE_URL).
Standard library only (urllib), like radiology/dicom.py does for Orthanc.
"""
import json
import uuid
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings


class AIServiceError(Exception):
    """The AI service is down, refused the request or answered something unexpected."""


def _call(method, path, body=None, content_type=None, timeout=60):
    headers = {'Accept': 'application/json'}
    if settings.AI_SERVICE_KEY:
        headers['X-API-Key'] = settings.AI_SERVICE_KEY
    if content_type:
        headers['Content-Type'] = content_type
    request = Request(settings.AI_SERVICE_URL + path, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read()
    except HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:500]
        raise AIServiceError(f'AI service answered {exc.code}: {detail}') from exc
    except (URLError, TimeoutError, OSError, HTTPException) as exc:  # HTTPException: connection cut mid-answer
        raise AIServiceError(f'AI service not reachable at {settings.AI_SERVICE_URL}: '
                             f'{type(exc).__name__}: {exc}') from exc


def _json(answer):
    try:
        return json.loads(answer)
    except ValueError as exc:
        raise AIServiceError(f'AI service answered something that is not JSON: {answer[:300]!r}') from exc


def submit(zip_path, series_uid='', acquisition_number=''):
    """Upload a .zip of one CT series. Returns {'job_id', 'status', 'jobs_ahead'}."""
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in (('series_uid', series_uid), ('acquisition_number', acquisition_number)):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    with open(zip_path, 'rb') as f:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="series.zip"\r\n'
                     'Content-Type: application/zip\r\n\r\n'.encode() + f.read() + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    answer = _call('POST', '/jobs', b''.join(parts), f'multipart/form-data; boundary={boundary}', timeout=300)
    return _json(answer)


def add_segment_masks(job_id, zip_path):
    """Ask for the Couinaud segment masks of a finished job (only the segments model runs; the series' DICOM .zip
    is sent again). Its state is then in get_job(job_id)['masks']."""
    boundary = uuid.uuid4().hex
    with open(zip_path, 'rb') as f:
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="series.zip"\r\n'
                'Content-Type: application/zip\r\n\r\n'.encode() + f.read() + f'\r\n--{boundary}--\r\n'.encode())
    return _json(_call('POST', f'/jobs/{job_id}/segment-masks', body, f'multipart/form-data; boundary={boundary}',
                       timeout=300))


def get_job(job_id):
    """The job: {'status': queued|running|completed|failed, 'step', 'result', 'error', ...}."""
    return _json(_call('GET', f'/jobs/{job_id}'))


def download(job_id, name):
    """A result file of a completed job, e.g. 'segmentation.dcm'."""
    return _call('GET', f'/jobs/{job_id}/files/{name}', timeout=300)
