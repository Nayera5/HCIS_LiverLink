// Shared decision-support components: status badges, rule cards, decision dialog, alert list,
// donor comparison and the summary panel shown on the medical record page.
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { getErrorMessage } from '../../api/auth'
import { acknowledgeAlert, decideAssessment, getCdssSummary, getDonorComparison } from '../../api/cdss'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Badge from '../../components/ui/Badge'
import Button from '../../components/ui/Button'
import { EmptyState, LoadingBlock } from '../../components/ui/Feedback'
import { CheckCircleIcon, TargetIcon } from '../../components/ui/icons'
import Panel from '../../components/ui/Panel'
import TextAreaField from '../../components/ui/TextAreaField'
import { useApi } from '../../hooks/useApi'
import { formatDateTime } from '../../utils/format'
import {
  ALERT_STATUS_LABELS, ALERT_TYPE_LABELS, DISCLAIMER, DONOR_LABEL, RULE_TITLES, SEVERITY_META, canAcknowledge,
  decisionError, decisionText, formatNumber, headline, sortAlerts, statusMeta, thresholdsFor,
} from './cdssDisplay'
import './CDSS.css'

export function Disclaimer() {
  return <Alert variant="info" className="cdss-disclaimer">{DISCLAIMER}</Alert>
}

/** Rule status with a symbol and text (never colour alone). */
export function StatusBadge({ status, rule }) {
  const meta = statusMeta(status, rule)
  return (
    <Badge tone={meta.tone}>
      <span aria-hidden="true" className="cdss-symbol">{meta.symbol}</span> {meta.text}
    </Badge>
  )
}

export function SeverityBadge({ severity }) {
  const meta = SEVERITY_META[severity] || SEVERITY_META.info
  return (
    <Badge tone={meta.tone}>
      <span aria-hidden="true" className="cdss-symbol">{meta.symbol}</span> {meta.text}
    </Badge>
  )
}

function List({ items, className = '' }) {
  if (!items?.length) return null
  return <ul className={`cdss-list ${className}`}>{items.map((item) => <li key={item}>{item}</li>)}</ul>
}

/**
 * One rule result: headline, status, and a "Why?" expander with the criteria, warnings, missing inputs,
 * thresholds used, source, rule version and data time.
 */
export function RuleCard({ rule, result, assessment, children }) {
  if (!result) return null
  const title = RULE_TITLES[rule] || rule
  const thresholds = thresholdsFor(rule, assessment?.input_snapshot?.thresholds)
  const top = headline(rule, result)
  return (
    <article className="cdss-card" aria-label={title}>
      <header className="cdss-card__header">
        <h3 className="cdss-card__title">{title}</h3>
        <StatusBadge status={result.status} rule={rule} />
      </header>
      {top && <p className="cdss-card__headline">{top}</p>}
      {children}
      {result.warnings?.length > 0 && (
        <Alert variant="warning" className="cdss-card__note"><List items={result.warnings} /></Alert>
      )}
      {result.missing?.length > 0 && (
        <div className="cdss-card__missing">
          <span className="cdss-card__label">Missing or out of date</span>
          <List items={result.missing} />
        </div>
      )}
      <details className="cdss-why">
        <summary>Why?</summary>
        <div className="cdss-why__body">
          <span className="cdss-card__label">Criteria</span>
          <List items={result.explanation} />
          {thresholds.length > 0 && (
            <>
              <span className="cdss-card__label">Thresholds used</span>
              <ul className="cdss-list">
                {thresholds.map((t) => (
                  <li key={t.name}>
                    {t.label}: {formatNumber(t.value, 3)}
                    {t.name === 'lab_max_age_days' ? ' days' : ''}
                  </li>
                ))}
              </ul>
            </>
          )}
          {result.source && <p className="cdss-why__meta"><strong>Source:</strong> {result.source}</p>}
          {assessment && (
            <p className="cdss-why__meta">
              Calculated {formatDateTime(assessment.created_at)} · rules {assessment.ruleset_version}
              {' · '}assessment #{assessment.id}
            </p>
          )}
        </div>
      </details>
    </article>
  )
}

/** Accept or override a suggestion. Built on the native <dialog>, like ConfirmDialog. */
export function DecisionDialog({ assessment, open, onClose, onDecided }) {
  const ref = useRef(null)
  const titleId = useId()
  const [decision, setDecision] = useState('')
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) {
      setDecision(''); setReason(''); setError('')
      dialog.showModal()
    }
    if (!open && dialog.open) dialog.close()
  }, [open])

  const submit = async (event) => {
    event.preventDefault()
    const problem = decisionError(decision, reason)
    if (problem) { setError(problem); return }
    setBusy(true); setError('')
    try {
      await decideAssessment(assessment.id, decision, reason.trim())
      onDecided()
    } catch (err) {
      setError(getErrorMessage(err, 'Could not save the decision.'))
      if (err.status === 409) onDecided()   // someone decided first, or newer data arrived: refresh
    } finally {
      setBusy(false)
    }
  }

  return (
    <dialog ref={ref} className="dialog cdss-dialog" aria-labelledby={titleId}
      onCancel={(event) => { event.preventDefault(); if (!busy) onClose() }}>
      <form onSubmit={submit} noValidate>
        <div className="dialog__body">
          <h2 id={titleId} className="dialog__title">Record your decision</h2>
          <div className="dialog__text">
            {assessment?.recommendation && (
              <div className="cdss-dialog__suggestion">
                <span className="cdss-card__label">Suggestion</span>
                <List items={assessment.recommendation.split('\n')} />
              </div>
            )}
            <fieldset className="cdss-choice">
              <legend className="field__label">Decision</legend>
              <label><input type="radio" name="decision" value="accepted" checked={decision === 'accepted'}
                onChange={() => setDecision('accepted')} /> Accept the suggestion</label>
              <label><input type="radio" name="decision" value="overridden" checked={decision === 'overridden'}
                onChange={() => setDecision('overridden')} /> Override the suggestion</label>
            </fieldset>
            <TextAreaField label="Reason" rows={3} value={reason} optional={decision !== 'overridden'}
              hint={decision === 'overridden' ? 'Required when overriding.' : 'Recommended.'}
              onChange={(event) => setReason(event.target.value)} maxLength={2000} />
            {error && <Alert variant="error">{error}</Alert>}
          </div>
        </div>
        <div className="dialog__actions">
          <Button variant="secondary" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="submit" loading={busy}>Save decision</Button>
        </div>
      </form>
    </dialog>
  )
}

/** Decision state of an assessment, with the button that opens the dialog. */
export function DecisionBar({ assessment, canDecide, onDecided }) {
  const [open, setOpen] = useState(false)
  const decided = Boolean(assessment.decision)
  return (
    <div className={`cdss-decision ${decided ? 'cdss-decision--done' : ''}`}>
      <div>
        <p className="cdss-decision__state">
          {decided ? <CheckCircleIcon size={16} aria-hidden="true" /> : null} {decisionText(assessment)}
          {decided && <span className="muted-text"> · {formatDateTime(assessment.decided_at)}</span>}
        </p>
        {decided && assessment.decision_reason && (
          <p className="cdss-decision__reason">Reason: {assessment.decision_reason}</p>
        )}
      </div>
      {!decided && canDecide && (
        <Button size="sm" onClick={() => setOpen(true)}>Accept or override</Button>
      )}
      {!decided && canDecide && (
        <DecisionDialog assessment={assessment} open={open} onClose={() => setOpen(false)}
          onDecided={() => { setOpen(false); onDecided() }} />
      )}
    </div>
  )
}

/** Alerts with acknowledge buttons. `showPatient` adds the patient column (inbox). */
export function AlertTable({ alerts, onChanged, showPatient = false }) {
  const { can } = useAuth()
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState('')

  const acknowledge = async (alert) => {
    setBusyId(alert.id); setError('')
    try {
      await acknowledgeAlert(alert.id)
      onChanged()
    } catch (err) {
      setError(getErrorMessage(err, 'Could not acknowledge this alert.'))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <>
      {error && <div className="panel-inset"><Alert variant="error">{error}</Alert></div>}
      <div className="table-wrap">
        <table className="data-table cdss-alerts">
          <thead>
            <tr>
              <th scope="col">Severity</th>
              {showPatient && <th scope="col">Patient</th>}
              <th scope="col">Alert</th>
              <th scope="col" className="hide-sm">Raised</th>
              <th scope="col">Status</th>
              <th scope="col"><span className="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {sortAlerts(alerts).map((alert) => (
              <tr key={alert.id}>
                <td><SeverityBadge severity={alert.severity} /></td>
                {showPatient && (
                  <td>
                    <Link className="cell-primary" to={`/patients/${alert.patient}/decision-support`}>
                      {alert.patient_name}
                    </Link>
                    <div className="cell-secondary">{alert.patient_mrn}</div>
                  </td>
                )}
                <td>
                  <div className="cell-primary">{ALERT_TYPE_LABELS[alert.alert_type] || alert.alert_type}</div>
                  <div className="cdss-alerts__message">{alert.message}</div>
                </td>
                <td className="hide-sm">{formatDateTime(alert.created_at)}</td>
                <td>
                  <div>{ALERT_STATUS_LABELS[alert.status]}</div>
                  {alert.acknowledged_at && (
                    <div className="cell-secondary">by {alert.acknowledged_by_name || 'staff'}</div>
                  )}
                  {alert.status === 'resolved' && !alert.acknowledged_at && alert.severity === 'critical' && (
                    <div className="cell-secondary">Resolved, not acknowledged</div>
                  )}
                </td>
                <td className="cell-actions">
                  {canAcknowledge(alert, can) && (
                    <Button size="sm" variant="secondary" loading={busyId === alert.id}
                      onClick={() => acknowledge(alert)}>
                      Acknowledge
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

/** Donor checks of a case side by side (transplant case page, "Decision support" tab). */
export function DonorComparison({ caseId }) {
  const loader = useCallback(() => getDonorComparison(caseId), [caseId])
  const { data, error, loading } = useApi(loader)

  if (loading && !data) return <LoadingBlock label="Loading donor comparison" />
  if (error) return <Alert variant="error">{getErrorMessage(error, 'Could not load the donor comparison.')}</Alert>

  const cell = (row, code, render) => {
    const check = row.checks[code]
    if (!check) return <span className="muted-text">—</span>
    return (
      <>
        <StatusBadge status={check.status} />
        <div className="cell-secondary">{render(check)}</div>
      </>
    )
  }

  return (
    <Panel title="Donor comparison" subtitle={`${DONOR_LABEL}. Anatomy, steatosis, psychosocial and medical `
      + 'evaluation are outside this check.'} flush>
      <div className="panel-inset"><Disclaimer /></div>
      {data.donors.length === 0 ? (
        <EmptyState icon={TargetIcon} title="No candidate donors">Add donors in the Donors tab.</EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Donor</th><th scope="col">ABO</th><th scope="col">GRWR</th>
                <th scope="col">Remnant</th><th scope="col">Age</th><th scope="col">BMI</th>
                <th scope="col">Overall</th>
              </tr>
            </thead>
            <tbody>
              {data.donors.map((row) => (
                <tr key={row.case_donor_id}>
                  <td>
                    <Link className="cell-primary" to={`/patients/${row.donor_id}/decision-support`}>{row.donor_name}</Link>
                    <div className="cell-secondary">{row.donor_mrn} · {row.status.replace('_', ' ')}</div>
                  </td>
                  <td>{cell(row, 'ABO', () => `${row.blood_group || '?'} → ${data.recipient.blood_group || '?'}`)}</td>
                  <td>{cell(row, 'GRWR', (c) => (c.value != null ? `${formatNumber(c.value, 2)}%` : c.missing))}</td>
                  <td>{cell(row, 'REMNANT', (c) => (c.value != null ? `${formatNumber(c.value)}%` : c.missing))}</td>
                  <td>{cell(row, 'AGE', (c) => (c.value != null ? `${c.value} years` : c.missing))}</td>
                  <td>{cell(row, 'BMI', (c) => (c.value != null ? formatNumber(c.value) : c.missing))}</td>
                  <td>
                    {row.assessment ? (
                      <>
                        <StatusBadge status={row.assessment.overall_status} rule="DONOR" />
                        <div className="cell-secondary">{decisionText(row.assessment)}</div>
                      </>
                    ) : <span className="muted-text">Not assessed yet</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  )
}

/** Compact summary for the medical record page, linking to the full Decision Support page. */
export function DecisionSupportPanel({ patientId }) {
  const loader = useCallback(() => getCdssSummary(patientId), [patientId])
  const { data, error, loading } = useApi(loader)
  const link = <Link to={`/patients/${patientId}/decision-support`}>Open decision support</Link>

  if (loading && !data) return <Panel title="Decision support"><LoadingBlock label="Loading decision support" /></Panel>
  if (error) {
    return (
      <Panel title="Decision support" action={link}>
        <Alert variant="error">{getErrorMessage(error, 'Could not load decision support.')}</Alert>
      </Panel>
    )
  }
  const liver = data.assessments.find((a) => a.assessment_type === 'liver_assessment')
  const critical = data.alerts.filter((a) => a.severity === 'critical').length
  return (
    <Panel title="Decision support" subtitle={DISCLAIMER} action={link}>
      {liver ? (
        <dl className="detail-list cdss-mini">
          <div><dt>MELD-Na</dt><dd>{liver.meld_na_score ?? '—'} <StatusBadge status={liver.results.MELD.status} rule="MELD" /></dd></div>
          <div><dt>Milan</dt><dd><StatusBadge status={liver.results.MILAN.status} rule="MILAN" /></dd></div>
          <div><dt>AFP</dt><dd><StatusBadge status={liver.results.AFP.status} rule="AFP" /></dd></div>
          <div><dt>Decision</dt><dd>{decisionText(liver)}</dd></div>
        </dl>
      ) : (
        <p className="muted-text">No assessment yet. It is created when lab results arrive.</p>
      )}
      <p className="cdss-mini__alerts">
        {data.alerts.length
          ? `${data.alerts.length} alert${data.alerts.length === 1 ? '' : 's'} need attention${critical ? ` (${critical} critical)` : ''}.`
          : 'No alerts need attention.'}
      </p>
    </Panel>
  )
}
