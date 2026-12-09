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
 * data: { decision: 'accepted' | 'edited' | 'rejected', note?, confirmed_liver_volume_ml?,
 *         lesions?: [{ lesion_id, review_status: 'edited' | 'rejected', confirmed_diameter_mm? }],
 *         classifications?: [{ lesion_id, lirads_category }] }
 */
export function reviewAnalysis(id, data) {
  return authRequest(`/ai/analyses/${id}/review/`, { method: 'POST', body: data })
}

/** The DICOM SEG file (liver + lesions) as a Blob. */
export async function downloadSegmentation(id) {
  const response = await authFetch(`/ai/analyses/${id}/segmentation/`)
  if (!response.ok) throw new Error('Could not download the segmentation file.')
  return response.blob()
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
