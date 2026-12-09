// Decision support thresholds (super admin only). Changes are validated, confirmed, audited, and every
// current assessment is recalculated with the new values. Formulas and Milan limits are fixed in code.
import { useCallback, useState } from 'react'
import { getErrorMessage } from '../../api/auth'
import { listThresholdHistory, listThresholds, updateThresholds } from '../../api/cdss'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { ConfirmDialog, LoadingBlock } from '../../components/ui/Feedback'
import PageHeader from '../../components/ui/PageHeader'
import Panel from '../../components/ui/Panel'
import { useApi } from '../../hooks/useApi'
import { formatDateTime } from '../../utils/format'
import { THRESHOLD_LABELS, formatNumber, thresholdChanges } from './cdssDisplay'
import './CDSS.css'

/** Remounted (new key) after a save, so it reloads. */
function History() {
  const loader = useCallback(() => listThresholdHistory(), [])
  const { data, error } = useApi(loader)
  return (
    <Panel title="Change history" subtitle="From the audit log." flush>
      {error && <div className="panel-inset"><Alert variant="error">{getErrorMessage(error)}</Alert></div>}
      {data?.length ? (
        <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th scope="col">When</th><th scope="col">By</th><th scope="col">Change</th></tr></thead>
            <tbody>
              {data.map((log, index) => (
                <tr key={`${log.timestamp}-${index}`}>
                  <td>{formatDateTime(log.timestamp)}</td>
                  <td>{log.actor}</td>
                  <td>
                    {Object.entries(log.changes || {}).map(([name, change]) => (
                      <div key={name}>{THRESHOLD_LABELS[name] || name}: {formatNumber(change.from, 3)} → {formatNumber(change.to, 3)}</div>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : data && <p className="panel-inset muted-text">No changes yet: all values are the defaults.</p>}
    </Panel>
  )
}

export default function ThresholdsPage() {
  const { data: rows, error, loading, setData } = useApi(listThresholds)
  const [edited, setEdited] = useState({})
  const [confirming, setConfirming] = useState(false)
  const [saving, setSaving] = useState(false)
  const [fieldErrors, setFieldErrors] = useState({})
  const [message, setMessage] = useState(null)
  const [historyKey, setHistoryKey] = useState(0)

  if (loading && !rows) return <LoadingBlock label="Loading thresholds" />
  if (error && !rows) return <Alert variant="error">{getErrorMessage(error, 'Could not load thresholds.')}</Alert>

  const changes = thresholdChanges(rows, edited)

  const save = async () => {
    setSaving(true); setMessage(null); setFieldErrors({})
    try {
      const updated = await updateThresholds(Object.fromEntries(changes.map((c) => [c.name, String(c.to)])))
      setData(updated)
      setEdited({})
      setHistoryKey((k) => k + 1)
      setMessage({ variant: 'success', text: 'Saved. Current assessments are being recalculated with the new values.' })
    } catch (err) {
      setFieldErrors(err.data?.values || {})
      setMessage({ variant: 'error', text: getErrorMessage(err, 'Some values are not valid. Check the highlighted rows.') })
    } finally {
      setSaving(false)
      setConfirming(false)
    }
  }

  return (
    <>
      <PageHeader eyebrow="Administration" title="Decision support thresholds" />
      <Alert variant="warning" className="cdss-disclaimer">
        Prototype values. Every rule and threshold needs sign-off by a clinician before real use. Score formulas
        and Milan limits are fixed in code.
      </Alert>
      {message && <Alert variant={message.variant} className="cdss-disclaimer">{message.text}</Alert>}

      <div className="content-stack">
        <Panel title="Thresholds" flush
          action={(
            <Button disabled={!changes.length} onClick={() => setConfirming(true)}>
              Review {changes.length || ''} change{changes.length === 1 ? '' : 's'}
            </Button>
          )}>
          <div className="table-wrap">
            <table className="data-table cdss-thresholds">
              <thead>
                <tr><th scope="col">Setting</th><th scope="col">Value</th><th scope="col" className="hide-sm">Default</th>
                  <th scope="col" className="hide-sm">Basis</th><th scope="col" className="hide-sm">Last changed</th></tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const inputId = `threshold-${row.rule_name}`
                  const problem = fieldErrors[row.rule_name]
                  return (
                    <tr key={row.rule_name}>
                      <td><label htmlFor={inputId} className="cell-primary">{THRESHOLD_LABELS[row.rule_name] || row.rule_name}</label>
                        <div className="cell-secondary">{row.rule_name}</div></td>
                      <td>
                        <div className="cdss-threshold-input">
                          <input id={inputId} type="number" step="any" min="0" className="field__input"
                            aria-invalid={problem ? 'true' : undefined}
                            value={edited[row.rule_name] ?? Number(row.value)}
                            onChange={(event) => setEdited((prev) => ({ ...prev, [row.rule_name]: event.target.value }))} />
                          <span className="muted-text">{row.unit}</span>
                        </div>
                        {problem && <p className="field__error">{problem}</p>}
                      </td>
                      <td className="hide-sm">{formatNumber(row.default, 3)}</td>
                      <td className="hide-sm cell-secondary">{row.basis}</td>
                      <td className="hide-sm cell-secondary">
                        {row.updated_by ? `${row.updated_by}, ${formatDateTime(row.updated_at)}` : 'Default (seeded)'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </Panel>
        <History key={historyKey} />
      </div>

      <ConfirmDialog open={confirming} title="Save threshold changes?" confirmLabel="Save changes" busy={saving}
        onConfirm={save} onCancel={() => setConfirming(false)}>
        <ul className="cdss-list">
          {changes.map((c) => (
            <li key={c.name}>{c.label}: {formatNumber(c.from, 3)} → {formatNumber(c.to, 3)} {c.unit}</li>
          ))}
        </ul>
        <p>Every current assessment will be recalculated. The change is recorded in the audit log.</p>
      </ConfirmDialog>
    </>
  )
}
