// Imaging orders and scan bookings API (backend: apps/radiology). Permissions are enforced server-side.
import { API_URL } from './client'
import { authFetch, authRequest, toQuery } from './http'

const post = (path, body = {}) => authRequest(`/radiology/${path}`, { method: 'POST', body })

// --- Orders (staff) ---------------------------------------------------------------------
/** params: { patient, encounter, status, billing_service, booking ('none' | 'pending'), page, page_size } */
export function listImagingOrders(params = {}) {
  return authRequest(`/radiology/orders/${toQuery(params)}`)
}

export function getImagingOrder(id) {
  return authRequest(`/radiology/orders/${id}/`)
}

/** data: { patient, billing_service (active imaging service id), clinical_indication, encounter? } */
export const createImagingOrder = (data) => post('orders/', data)

/** data: { status: 'scheduled' (confirm the booking) | 'acquired' | 'cancelled', reason? (required to cancel) } */
export const changeImagingOrderStatus = (id, data) => post(`orders/${id}/status/`, data)

/** Free scan slots for an order: [{ slot_id, start_time, end_time }]. params: { date } */
export function listOrderSlots(id, params = {}) {
  return authRequest(`/radiology/orders/${id}/slots/${toQuery(params)}`)
}

/** Book, or move the booking (radiologist: confirmed at once). */
export const bookScan = (id, slot) => post(`orders/${id}/booking/`, { slot })
export const cancelScanBooking = (id, reason) => post(`orders/${id}/booking/cancel/`, { reason })
export const markScanNoShow = (id) => post(`orders/${id}/booking/no-show/`)

/** Coordinator: remind the patient. */
export const remindPatient = (id) => post(`orders/${id}/remind/`)

// --- Own orders (patient portal) -----------------------------------------------------------
export function listMyImagingOrders() {
  return authRequest('/radiology/my-orders/')
}

export function listMyOrderSlots(id, params = {}) {
  return authRequest(`/radiology/my-orders/${id}/slots/${toQuery(params)}`)
}

export const bookMyScan = (id, slot) => post(`my-orders/${id}/booking/`, { slot })
export const cancelMyScan = (id) => post(`my-orders/${id}/booking/cancel/`)

// --- Scan slots (radiologist) ---------------------------------------------------------------
/** Room choices for scan slot creation: [{ value, label }]. */
export function listImagingRooms() {
  return authRequest('/radiology/rooms/')
}

/** params: { billing_service, date_from, date_to, page, page_size } */
export function listScanSlots(params = {}) {
  return authRequest(`/radiology/slots/${toQuery(params)}`)
}

/** data: { billing_service, resource_name, date, start_time, end_time, slot_minutes, is_published } */
export const createScanSlots = (data) => post('slots/', data)

export function publishScanSlot(id, isPublished) {
  return authRequest(`/radiology/slots/${id}/`, { method: 'PATCH', body: { is_published: isPublished } })
}

export function deleteScanSlot(id) {
  return authRequest(`/radiology/slots/${id}/`, { method: 'DELETE' })
}

// --- DICOM studies (backend-mediated, credentials never reach the browser) ----------------
// imagingOrderId: only the studies linked to that order.
export function listDicomStudies(patientId, { imagingOrderId = null } = {}) {
  if (patientId == null) return authRequest('/radiology/dicom-studies/unassigned/')
  const query = imagingOrderId ? `?imaging_order=${encodeURIComponent(imagingOrderId)}` : ''
  return authRequest(`/radiology/patients/${patientId}/dicom-studies/${query}`)
}

/**
 * One study for the viewer: { study: {..., patient}, series: [{ series_instance_uid, series_description,
 * modality, image_count, ordering, supported, unsupported_reason, warnings, instances: [{ instance_id,
 * position_mm, file_available, file_url }] }] }. Slices are already in spatial order (see the backend).
 */
export function getDicomStudy(studyId) {
  return authRequest(`/radiology/dicom-studies/${studyId}/`)
}

/** Absolute URL of a backend path such as "/api/radiology/dicom-instances/5/download/". */
export function backendUrl(path) {
  return new URL(path, `${API_URL}/`).href
}

// relinkPatient: accept a file whose DICOM Patient ID is someone else's; the server
// rewrites it to the chosen patient's MRN (for test datasets such as HCC_002).
export async function uploadDicom(patientId, file, imagingOrderId, relinkPatient = false) {
  const body = new FormData()
  if (patientId != null) body.append('patient', patientId)
  body.append('file', file)
  if (imagingOrderId) body.append('imaging_order', imagingOrderId)
  if (relinkPatient) body.append('relink_patient', 'true')
  return authRequest('/radiology/dicom-upload/', { method: 'POST', body })
}

// A whole series in one request: a .zip of DICOM files (any folder layout).
// Returns { uploaded, duplicates, failed: [{ file, error }], study_ids, detail }.
export async function uploadDicomZip(patientId, file, imagingOrderId, relinkPatient = false) {
  const body = new FormData()
  if (patientId != null) body.append('patient', patientId)
  body.append('file', file)
  if (imagingOrderId) body.append('imaging_order', imagingOrderId)
  if (relinkPatient) body.append('relink_patient', 'true')
  return authRequest('/radiology/dicom-upload-zip/', { method: 'POST', body })
}

// Viewer setup for one instance: default window, pixel range, presets, filters.
export function fetchDicomInfo(instanceId) {
  return authRequest(`/radiology/dicom-instances/${instanceId}/info/`)
}

// enhance: { wc, ww, filter, strength, invert } - all optional, applied server-side.
export async function fetchDicomPreview(instanceId, enhance = {}) {
  const params = new URLSearchParams()
  if (enhance.wc != null && enhance.ww != null) {
    params.set('wc', String(Math.round(enhance.wc)))
    params.set('ww', String(Math.max(1, Math.round(enhance.ww))))
  }
  if (enhance.filter && enhance.filter !== 'none') {
    params.set('filter', enhance.filter)
    params.set('strength', String(enhance.strength ?? 0.5))
  }
  if (enhance.invert) params.set('invert', '1')
  const query = params.toString()
  const response = await authFetch(`/radiology/dicom-instances/${instanceId}/preview/${query ? `?${query}` : ''}`)
  if (!response.ok) {
    let detail = 'Could not render this DICOM image.'
    try {
      const data = await response.json()
      detail = data.detail || data?.detail?.[0] || detail
    } catch {
      // Keep the fallback message if the server response is not JSON.
    }
    throw new Error(detail)
  }
  return response.blob()
}

// --- Viewer annotations (notes, measurements, annotated key images) ------------------------
/** Saved annotation sets of a study, newest first; seriesUid: only that series'. */
export function listDicomAnnotations(studyId, seriesUid = '') {
  return authRequest(`/radiology/dicom-studies/${studyId}/annotations/${toQuery({ series: seriesUid })}`)
}

/**
 * data: { title, note, instance, series_instance_uid, annotations: [], measurements: [], snapshot: Blob (PNG),
 * add_to_record: bool }. add_to_record also files the annotated image in the patient's record (EMR document).
 */
export function saveDicomAnnotation(studyId, data) {
  return authRequest(`/radiology/dicom-studies/${studyId}/annotations/`, { method: 'POST', body: annotationForm(data) })
}

/** Same fields as saveDicomAnnotation, all optional (author only). */
export function updateDicomAnnotation(id, data) {
  return authRequest(`/radiology/dicom-annotations/${id}/`, { method: 'PATCH', body: annotationForm(data) })
}

export function deleteDicomAnnotation(id) {
  return authRequest(`/radiology/dicom-annotations/${id}/`, { method: 'DELETE' })
}

/** File the annotated image (with patient, measurements and note) in the patient's record. */
export const addDicomAnnotationToRecord = (id) => post(`dicom-annotations/${id}/add-to-record/`)

export async function fetchDicomAnnotationSnapshot(id) {
  const response = await authFetch(`/radiology/dicom-annotations/${id}/snapshot/`)
  if (!response.ok) throw new Error('The annotated image could not be loaded.')
  return response.blob()
}

function annotationForm(data) {
  const body = new FormData()
  Object.entries(data).forEach(([key, value]) => {
    if (value === undefined || value === null) return
    if (key === 'snapshot') body.append(key, value, 'annotation.png')
    else if (Array.isArray(value)) body.append(key, JSON.stringify(value))
    else body.append(key, typeof value === 'boolean' ? String(value) : value)
  })
  return body
}

export async function deleteDicomInstance(instanceId) {
  return authFetch(`/radiology/dicom-instances/${instanceId}/`, { method: 'DELETE' })
}
