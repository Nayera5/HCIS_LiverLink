// AI image analysis and radiology report API (backend: apps/ai_analysis, mounted at /api/ai/).
// Radiologists run, review and sign (only for scans they acquired); clinical staff read. Enforced server-side.
import { authFetch, authRequest } from './http'

/** { series: [{ series_instance_uid, series_description, images }], analyses: [analysis] } */
export function getStudyAnalyses(studyId) {
  return authRequest(`/ai/studies/${studyId}/analyses/`)
}

/** Start an AI run on one CT series. */
export function runAnalysis(studyId, seriesInstanceUid, acquisitionNumber = '') {
  return authRequest(`/ai/studies/${studyId}/analyses/`, {
    method: 'POST', body: { series_instance_uid: seriesInstanceUid, acquisition_number: acquisitionNumber },
  })
}

export function getAnalysis(id) {
  return authRequest(`/ai/analyses/${id}/`)
}

/** Ask the AI service again (e.g. the server restarted during the run). */
export function refreshAnalysis(id) {
  return authRequest(`/ai/analyses/${id}/refresh/`, { method: 'POST' })
}

/**
 * Add the Couinaud segment masks to the segmentation of a run made before they were saved: only the AI's segments
 * model runs (a few minutes); the measurements and the review stay. Progress: the analysis' segment_masks.status.
 */
export function addSegmentMasks(id) {
  return authRequest(`/ai/analyses/${id}/segment-masks/`, { method: 'POST' })
}

/**
 * data: { decision: 'accepted' | 'edited' | 'rejected', note?, confirmed_liver_volume_ml?,
 *         lesions?: [{ lesion_id, review_status: 'edited' | 'rejected', confirmed_diameter_mm? }],
 *         classifications?: [{ lesion_id, lirads_category }] }
 */
export function reviewAnalysis(id, data) {
  return authRequest(`/ai/analyses/${id}/review/`, { method: 'POST', body: data })
}

/**
 * Donor volumetry of a reviewed AI analysis: { segment_volumes_ml, total_volume_ml, proposals: {graft_type:
 * {graft_volume_ml, remnant_volume_ml, remnant_percent}}, cases: [{case_donor, case, recipient_name, ...}],
 * reviewed, volumetry (confirmed split or null), outdated }.
 */
export function getVolumetry(id) {
  return authRequest(`/ai/analyses/${id}/volumetry/`)
}

/** data: { graft_type, graft_volume_ml, remnant_volume_ml, case_donor? }. The CDSS donor check re-runs. */
export function confirmVolumetry(id, data) {
  return authRequest(`/ai/analyses/${id}/volumetry/`, { method: 'POST', body: data })
}

/** Graft types and their Couinaud segments (same as the backend). Segment I stays with the donor. */
export const GRAFT_TYPES = [
  { value: 'right_lobe', label: 'Right lobe (V–VIII)' },
  { value: 'left_lobe', label: 'Left lobe (II–IV)' },
  { value: 'left_lateral_segment', label: 'Left lateral segment (II–III)' },
]

/** The DICOM SEG file (liver + lesions) as a Blob. */
export async function downloadSegmentation(id) {
  const response = await authFetch(`/ai/analyses/${id}/segmentation/`)
  if (!response.ok) throw new Error('Could not download the segmentation file.')
  return response.blob()
}

/** The segmentation as label images per CT slice, for the viewer overlay:
 *  { rows, columns, segments: [{ value, label }], slices: [{ instance_id, data }] } (data: base64 of zlib bytes). */
export function getLabelmap(id) {
  return authRequest(`/ai/analyses/${id}/labelmap/`)
}

/** A DICOM SEG file stored in a study (e.g. the expert segmentation of a dataset), same format as getLabelmap. */
export function getSegFileLabelmap(instanceId) {
  return authRequest(`/ai/seg-files/${instanceId}/labelmap/`)
}

/** The study's report, or null when none is written yet. */
export function getReport(studyId) {
  return authRequest(`/ai/studies/${studyId}/report/`)
}

/** data: { findings, impression, lirads_category, vascular_invasion, extrahepatic_spread } (draft only) */
export function saveReport(studyId, data) {
  return authRequest(`/ai/studies/${studyId}/report/`, { method: 'PUT', body: data })
}

export function signReport(studyId) {
  return authRequest(`/ai/studies/${studyId}/report/sign/`, { method: 'POST' })
}

export const LIRADS = ['LR-1', 'LR-2', 'LR-3', 'LR-4', 'LR-5', 'LR-M', 'LR-TIV']
/** LI-RADS categories counted as HCC by the Milan check (same as the backend). */
export const HCC_LIRADS = ['LR-5', 'LR-TIV']
