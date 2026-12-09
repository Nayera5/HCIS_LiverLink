// Display rules for decision support (pure functions, unit-tested in cdssDisplay.test.js).
// Every status is shown with a symbol AND text, never colour alone.

export const DISCLAIMER = 'Decision support only. Clinical judgment applies.'
export const DONOR_LABEL = 'Meets configured volume and basic criteria'

// Generic meaning of a rule status: badge tone and a symbol that survives greyscale / colour blindness.
const STATUS_META = {
  pass: { tone: 'success', symbol: '✓', text: 'Met' },
  fail: { tone: 'danger', symbol: '✗', text: 'Not met' },
  borderline: { tone: 'warning', symbol: '!', text: 'Borderline' },
  indeterminate: { tone: 'neutral', symbol: '?', text: 'Cannot assess' },
  not_applicable: { tone: 'neutral', symbol: '–', text: 'Not applicable' },
}

// Rule-specific wording of the same statuses.
const RULE_TEXT = {
  MELD: { pass: 'Below review value', fail: 'At or above review value', indeterminate: 'Cannot calculate',
    not_applicable: 'Not applicable (under 18)' },
  MILAN: { pass: 'Within Milan criteria', fail: 'Outside Milan criteria', indeterminate: 'Cannot assess',
    not_applicable: 'No HCC lesion' },
  AFP: { pass: 'Within limits', borderline: 'Above relative limit or rising', fail: 'Above transplant threshold',
    indeterminate: 'No recent AFP' },
  ABNORMAL_LAB: { pass: 'No abnormal results', fail: 'Abnormal results' },
  MISSING_TEST: { pass: 'Checklist complete', indeterminate: 'Items pending', not_applicable: 'No open work-up' },
  DONOR: { pass: DONOR_LABEL, borderline: 'Borderline: team review', fail: 'Does not meet configured criteria',
    indeterminate: 'Cannot assess yet' },
}

export const RULE_TITLES = {
  MELD: 'MELD', MILAN: 'Milan criteria', AFP: 'AFP', ABNORMAL_LAB: 'Abnormal labs',
  MISSING_TEST: 'Missing tests', DONOR: 'Donor criteria',
}

/** { tone, symbol, text } for a rule result status. */
export function statusMeta(status, ruleCode) {
  const base = STATUS_META[status] || STATUS_META.indeterminate
  return { ...base, text: RULE_TEXT[ruleCode]?.[status] || base.text }
}

export const SEVERITY_META = {
  critical: { tone: 'danger', symbol: '‼', text: 'Critical', rank: 0 },
  warning: { tone: 'warning', symbol: '!', text: 'Warning', rank: 1 },
  info: { tone: 'info', symbol: 'i', text: 'Info', rank: 2 },
}

export const ALERT_TYPE_LABELS = {
  abnormal_lab: 'Abnormal lab', rising_afp: 'Rising AFP', criteria_not_met: 'Criteria not met',
  missing_test: 'Missing test', review_needed: 'Review needed',
}

export const ALERT_STATUS_LABELS = { open: 'Open', acknowledged: 'Acknowledged', resolved: 'Resolved' }

export const ALERT_STATUS_OPTIONS = [
  { value: 'open', label: 'Open' },
  { value: 'acknowledged', label: 'Acknowledged' },
  { value: 'resolved', label: 'Resolved' },
  { value: 'all', label: 'All alerts' },
]
export const SEVERITY_OPTIONS = Object.entries(SEVERITY_META).map(([value, m]) => ({ value, label: m.text }))
export const ALERT_TYPE_OPTIONS = Object.entries(ALERT_TYPE_LABELS).map(([value, label]) => ({ value, label }))

/** Most severe first, then newest first. */
export function sortAlerts(alerts) {
  return [...alerts].sort((a, b) => (SEVERITY_META[a.severity]?.rank ?? 9) - (SEVERITY_META[b.severity]?.rank ?? 9)
    || new Date(b.created_at) - new Date(a.created_at))
}

/** Whether this user may acknowledge the alert (mirrors the backend rule). */
export function canAcknowledge(alert, can) {
  if (alert.acknowledged_at) return false
  return can('cdss.acknowledge') || (alert.alert_type === 'missing_test' && can('cdss.acknowledge_missing_test'))
}

/** Rounded for display only (rules compare unrounded values). */
export function formatNumber(value, digits = 1) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (Number.isNaN(number)) return '—'
  return number.toLocaleString('en-GB', { maximumFractionDigits: digits })
}

export const DECISION_LABELS = { accepted: 'Accepted', overridden: 'Overridden' }

/** Text for the decision line of an assessment. */
export function decisionText(assessment) {
  if (!assessment.decision) return 'Decision pending'
  const who = assessment.decided_by_name ? ` by ${assessment.decided_by_name}` : ''
  return `${DECISION_LABELS[assessment.decision]}${who}`
}

/** Error text for a decision: requires a reason only when overriding. '' when valid. */
export function decisionError(decision, reason) {
  if (!decision) return 'Choose accept or override.'
  if (decision === 'overridden' && !reason.trim()) return 'A reason is required to override the suggestion.'
  return ''
}

// Thresholds that matter for each rule (shown in the "Why?" section).
export const RULE_THRESHOLDS = {
  MELD: ['meld_high_alert', 'lab_max_age_days'],
  AFP: ['afp_absolute_ng_ml', 'afp_relative_ng_ml', 'afp_after_downstaging_ng_ml', 'afp_rise_percent',
    'lab_max_age_days'],
  ABNORMAL_LAB: ['lab_max_age_days'],
  DONOR: ['min_grwr', 'min_grwr_borderline', 'min_remnant_pct', 'min_donor_age', 'max_donor_age', 'max_donor_bmi',
    'graft_density_g_per_ml'],
}

export const THRESHOLD_LABELS = {
  min_grwr: 'Minimum GRWR', min_grwr_borderline: 'Borderline GRWR floor', min_remnant_pct: 'Minimum remnant',
  min_donor_age: 'Minimum donor age', max_donor_age: 'Maximum donor age', max_donor_bmi: 'Maximum donor BMI',
  graft_density_g_per_ml: 'Graft density', afp_absolute_ng_ml: 'AFP absolute limit',
  afp_relative_ng_ml: 'AFP relative limit', afp_after_downstaging_ng_ml: 'AFP limit after downstaging',
  afp_rise_percent: 'AFP rise', lab_max_age_days: 'Lab results valid for',
  imaging_max_age_days: 'Imaging valid for', meld_high_alert: 'MELD review value',
}

/** [{ name, label, value }] of the thresholds a rule used, read from the assessment's snapshot. */
export function thresholdsFor(ruleCode, snapshotThresholds = {}) {
  return (RULE_THRESHOLDS[ruleCode] || [])
    .filter((name) => snapshotThresholds[name] !== undefined)
    .map((name) => ({ name, label: THRESHOLD_LABELS[name] || name, value: snapshotThresholds[name] }))
}

/** Changed thresholds: [{ name, label, from, to }] comparing edited text values to the saved rows. */
export function thresholdChanges(rows, edited) {
  return rows
    .filter((row) => edited[row.rule_name] !== undefined && edited[row.rule_name] !== ''
      && Number(edited[row.rule_name]) !== Number(row.value))
    .map((row) => ({ name: row.rule_name, label: THRESHOLD_LABELS[row.rule_name] || row.rule_name,
      unit: row.unit, from: Number(row.value), to: Number(edited[row.rule_name]) }))
}

/** Headline number of a rule card, e.g. "MELD-Na 28". null when there is nothing to show. */
export function headline(ruleCode, result) {
  const v = result?.values || {}
  switch (ruleCode) {
    case 'MELD': return v.meld_na != null ? `MELD-Na ${v.meld_na}` : v.meld != null ? `MELD ${v.meld}` : null
    case 'AFP': return v.latest != null ? `${formatNumber(v.latest)} ng/mL` : null
    case 'ABNORMAL_LAB': return v.count ? `${v.count} abnormal` : null
    case 'MISSING_TEST': return v.pending ? `${v.pending} pending` : null
    case 'MILAN': return v.hcc_count != null ? `${v.hcc_count} HCC lesion${v.hcc_count === 1 ? '' : 's'}` : null
    default: return null
  }
}

/** Lab tests (code -> series) that have at least one point, in display order. */
export function chartableTests(labs = {}) {
  return Object.entries(labs).filter(([, series]) => series.points?.length)
    .map(([code, series]) => ({ code, ...series }))
}
