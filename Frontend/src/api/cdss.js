// Clinical decision support API (backend: apps/cdss, /api/cdss/). Permissions are enforced server-side.
import { authRequest, toQuery } from './http'

/** Everything the Decision Support page shows for one patient. */
export function getCdssSummary(patientId) {
  return authRequest(`/cdss/patients/${patientId}/summary/`)
}

/** Assessment history, newest first. params: { page, page_size } */
export function listAssessments(patientId, params = {}) {
  return authRequest(`/cdss/patients/${patientId}/assessments/${toQuery(params)}`)
}

/** Manual recalculation. dialysis: true / false / null (not recorded). Returns the current assessments. */
export function runAssessments(patientId, dialysis = null) {
  return authRequest(`/cdss/patients/${patientId}/assessments/run/`, {
    method: 'POST', body: dialysis === null ? {} : { dialysis_twice_past_week: dialysis },
  })
}

export function getAssessment(id) {
  return authRequest(`/cdss/assessments/${id}/`)
}

/** decision: 'accepted' | 'overridden'. A reason is required to override. */
export function decideAssessment(id, decision, reason) {
  return authRequest(`/cdss/assessments/${id}/decision/`, {
    method: 'POST', body: { decision, decision_reason: reason },
  })
}

export function getDonorComparison(caseId) {
  return authRequest(`/cdss/cases/${caseId}/donor-comparison/`)
}

/** params: { status ('' = needs attention, 'all'), severity, alert_type, patient, page, page_size } */
export function listAlerts(params = {}) {
  return authRequest(`/cdss/alerts/${toQuery(params)}`)
}

/** { count, critical }: alerts that need attention (navigation badge). */
export function getAlertCount() {
  return authRequest('/cdss/alerts/count/')
}

export function acknowledgeAlert(id) {
  return authRequest(`/cdss/alerts/${id}/acknowledge/`, { method: 'POST' })
}

export function listThresholds() {
  return authRequest('/cdss/thresholds/')
}

/** values: { rule_name: value }. Returns the updated list. */
export function updateThresholds(values) {
  return authRequest('/cdss/thresholds/', { method: 'PATCH', body: { values } })
}

export function listThresholdHistory() {
  return authRequest('/cdss/thresholds/history/')
}
