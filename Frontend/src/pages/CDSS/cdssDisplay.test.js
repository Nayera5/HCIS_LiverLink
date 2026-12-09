import assert from 'node:assert/strict'
import test from 'node:test'
import {
  DONOR_LABEL, canAcknowledge, chartableTests, decisionError, decisionText, formatNumber, headline, sortAlerts,
  statusMeta, thresholdChanges, thresholdsFor,
} from './cdssDisplay.js'

test('statusMeta always gives a symbol and text, with rule-specific wording', () => {
  assert.deepEqual(statusMeta('pass', 'MILAN'), { tone: 'success', symbol: '✓', text: 'Within Milan criteria' })
  assert.equal(statusMeta('fail', 'MELD').text, 'At or above review value')
  assert.equal(statusMeta('pass', 'DONOR').text, DONOR_LABEL)
  assert.equal(statusMeta('borderline', 'UNKNOWN').text, 'Borderline')
  assert.equal(statusMeta('weird').symbol, '?')   // unknown status falls back to indeterminate
})

test('sortAlerts puts critical first, then newest', () => {
  const alerts = [
    { id: 1, severity: 'info', created_at: '2026-12-09T10:00:00Z' },
    { id: 2, severity: 'critical', created_at: '2026-12-01T10:00:00Z' },
    { id: 3, severity: 'warning', created_at: '2026-12-08T10:00:00Z' },
    { id: 4, severity: 'critical', created_at: '2026-12-05T10:00:00Z' },
  ]
  assert.deepEqual(sortAlerts(alerts).map((a) => a.id), [4, 2, 3, 1])
})

test('canAcknowledge mirrors the backend rule', () => {
  const doctor = (cap) => cap === 'cdss.acknowledge'
  const coordinator = (cap) => cap === 'cdss.acknowledge_missing_test'
  const lab = { alert_type: 'abnormal_lab', acknowledged_at: null }
  const missing = { alert_type: 'missing_test', acknowledged_at: null }
  assert.equal(canAcknowledge(lab, doctor), true)
  assert.equal(canAcknowledge(lab, coordinator), false)
  assert.equal(canAcknowledge(missing, coordinator), true)
  assert.equal(canAcknowledge({ ...lab, acknowledged_at: '2026-12-09' }, doctor), false)
})

test('decisionError requires a reason only to override', () => {
  assert.equal(decisionError('accepted', ''), '')
  assert.match(decisionError('overridden', '  '), /reason is required/)
  assert.equal(decisionError('overridden', 'Dialysis not captured'), '')
  assert.match(decisionError('', ''), /Choose/)
})

test('decisionText', () => {
  assert.equal(decisionText({ decision: null }), 'Decision pending')
  assert.equal(decisionText({ decision: 'overridden', decided_by_name: 'Dr Hoda' }), 'Overridden by Dr Hoda')
})

test('formatNumber rounds for display and handles empty values', () => {
  assert.equal(formatNumber(0.7142857), '0.7')
  assert.equal(formatNumber('33.3333', 1), '33.3')
  assert.equal(formatNumber(1200), '1,200')
  assert.equal(formatNumber(null), '—')
  assert.equal(formatNumber('abc'), '—')
})

test('headline per rule', () => {
  assert.equal(headline('MELD', { values: { meld: 24, meld_na: 28 } }), 'MELD-Na 28')
  assert.equal(headline('MELD', { values: { meld: 24, meld_na: null } }), 'MELD 24')
  assert.equal(headline('AFP', { values: { latest: 1200 } }), '1,200 ng/mL')
  assert.equal(headline('MILAN', { values: { hcc_count: 1 } }), '1 HCC lesion')
  assert.equal(headline('MELD', { values: {} }), null)
})

test('thresholdsFor reads only the rule thresholds present in the snapshot', () => {
  const rows = thresholdsFor('MELD', { meld_high_alert: 15, min_grwr: 0.8 })
  assert.deepEqual(rows, [{ name: 'meld_high_alert', label: 'MELD review value', value: 15 }])
  assert.deepEqual(thresholdsFor('MILAN', { meld_high_alert: 15 }), [])
})

test('thresholdChanges lists only real edits', () => {
  const rows = [{ rule_name: 'min_grwr', value: '0.800', unit: '%' }, { rule_name: 'max_donor_age', value: '55.000' }]
  assert.deepEqual(thresholdChanges(rows, { min_grwr: '0.8', max_donor_age: '50' }),
    [{ name: 'max_donor_age', label: 'Maximum donor age', unit: undefined, from: 55, to: 50 }])
  assert.deepEqual(thresholdChanges(rows, { min_grwr: '' }), [])
})

test('chartableTests keeps tests with data', () => {
  const labs = { a: { name: 'A', points: [{ value: 1 }] }, b: { name: 'B', points: [] } }
  assert.deepEqual(chartableTests(labs).map((t) => t.code), ['a'])
})
