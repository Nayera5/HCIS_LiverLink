// AI liver analysis and radiology report of each DICOM study of a patient (modules 9 and 7, spec 4.22–4.24).
// Radiologist: run the AI on a CT series, review it (accept / edit / reject each lesion, LI-RADS category),
// write and sign the report. Doctors read. The CDSS (Milan check) uses only reviewed results and a signed report.
import { useCallback, useEffect, useState } from 'react'
import {
  HCC_LIRADS, LIRADS, downloadSegmentation, getReport, getStudyAnalyses, refreshAnalysis, reviewAnalysis, runAnalysis,
  saveReport, signReport,
} from '../../api/ai'
import { getErrorMessage } from '../../api/auth'
import { listDicomStudies } from '../../api/imaging'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Badge from '../../components/ui/Badge'
import Button from '../../components/ui/Button'
import { ConfirmDialog, EmptyState, LoadingBlock } from '../../components/ui/Feedback'
import Panel from '../../components/ui/Panel'
import SelectField from '../../components/ui/SelectField'
import TextAreaField from '../../components/ui/TextAreaField'
import TextField from '../../components/ui/TextField'
import { useApi } from '../../hooks/useApi'
import { ScanIcon } from '../../components/ui/icons'
import { formatDateTime } from '../../utils/format'
import './Imaging.css'

const POLL_MS = 15000
const RUN_TONE = { queued: 'info', running: 'info', completed: 'success', failed: 'danger' }
const REVIEW_TONE = { pending: 'warning', accepted: 'success', edited: 'teal', rejected: 'danger' }
const FINDING_OPTIONS = [
  { value: 'absent', label: 'Absent' }, { value: 'present', label: 'Present' },
  { value: 'indeterminate', label: 'Indeterminate' },
]
const LIRADS_OPTIONS = LIRADS.map((value) => ({ value, label: HCC_LIRADS.includes(value) ? `${value} (HCC)` : value }))
const REPORT_FIELDS = ['findings', 'impression', 'lirads_category', 'vascular_invasion', 'extrahepatic_spread']

const mm = (value) => (value === null || value === undefined || value === '' ? '—' : `${Number(value)} mm`)
const ml = (value) => (value === null || value === undefined || value === '' ? '—' : `${Number(value)} mL`)

/** The largest series of a study: usually the CT to analyse. */
const biggestSeries = (series = []) =>
  series.reduce((best, s) => (!best || s.images > best.images ? s : best), null)?.series_instance_uid || ''

export default function AiAnalysisPanel({ patientId, refreshKey = 0 }) {
  // refreshKey changes when images were uploaded: a new loader reloads the studies.
  const loader = useCallback(() => listDicomStudies(patientId), [patientId, refreshKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const { data: studies, error, reload } = useApi(loader)

  return (
    <Panel title="AI liver analysis and report"
      subtitle="AI measurements are suggestions: the CDSS uses only results a radiologist reviewed, with a signed report."
      action={<Button size="sm" variant="secondary" onClick={reload}>Reload</Button>}>
      {error && <Alert variant="error">{getErrorMessage(error, 'Could not load the studies.')}</Alert>}
      {studies === null ? <LoadingBlock label="Loading studies" /> : studies.length === 0 ? (
        <EmptyState icon={ScanIcon} title="No DICOM studies">Upload the CT images first.</EmptyState>
      ) : studies.map((study) => <StudySection key={study.study_id} study={study} refreshKey={refreshKey} />)}
    </Panel>
  )
}

function StudySection({ study, refreshKey }) {
  const { can } = useAuth()
  const manage = can('imaging.manage')
  const loader = useCallback(() => Promise.all([getStudyAnalyses(study.study_id), getReport(study.study_id)])
    .then(([analyses, report]) => ({ analyses, report })), [study.study_id, refreshKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const { data: loaded, error: loadError, reload } = useApi(loader)
  const data = loaded?.analyses ?? null
  const report = loaded ? loaded.report : undefined
  const [error, setError] = useState('')
  const [flash, setFlash] = useState('')
  const [chosen, setSeries] = useState('')
  const series = chosen || biggestSeries(data?.series)
  const [busy, setBusy] = useState(false)

  const running = data?.analyses.some((a) => a.status === 'queued' || a.status === 'running')
  useEffect(() => {
    if (!running) return undefined
    const timer = setInterval(reload, POLL_MS)
    return () => clearInterval(timer)
  }, [running, reload])

  const act = async (action, done) => {
    setBusy(true)
    setError('')
    setFlash('')
    try {
      await action()
      setFlash(done)
      reload()
      return true
    } catch (err) {
      setError(getErrorMessage(err, 'The request failed.'))
      return false
    } finally {
      setBusy(false)
    }
  }

  const signed = report?.status === 'signed'
  const title = `${study.modality || 'Study'} · ${study.study_description || 'DICOM study'}`

  return (
    <section className="ai-study">
      <h3 className="ai-study__title">{title} <span className="ai-muted">(study #{study.study_id})</span></h3>
      {flash && <Alert variant="success">{flash}</Alert>}
      {error && <Alert variant="error">{error}</Alert>}
      {loadError && <Alert variant="error">{getErrorMessage(loadError, 'Could not load the AI analyses.')}</Alert>}
      {data === null ? (!loadError && <LoadingBlock label="Loading AI analyses" />) : (
        <>
          {manage && !signed && (
            <div className="ai-run">
              <SelectField label="CT series" value={series} onChange={(e) => setSeries(e.target.value)}
                options={data.series.map((s) => ({
                  value: s.series_instance_uid,
                  label: `${s.series_description || 'Series'} · ${s.images} images`,
                }))} placeholder="Choose a series" />
              <Button variant="primary" disabled={!series || busy || running}
                onClick={() => act(() => runAnalysis(study.study_id, series),
                  'AI analysis started. It runs in the background; this page checks every 15 seconds.')}>
                {running ? 'AI running…' : 'Run AI analysis'}
              </Button>
            </div>
          )}
          {data.analyses.length === 0 ? (
            <p className="ai-muted">No AI analysis of this study yet.</p>
          ) : data.analyses.map((analysis) => (
            <AnalysisCard key={analysis.analysis_id} analysis={analysis} manage={manage} signed={signed}
              busy={busy} act={act} />
          ))}
          <ReportSection key={report?.updated_at || 'none'} study={study} report={report} manage={manage} busy={busy} act={act}
            pendingReview={data.analyses.some((a) => a.status === 'completed' && a.review_status === 'pending')} />
        </>
      )}
    </section>
  )
}

function AnalysisCard({ analysis, manage, signed, busy, act }) {
  const [reviewing, setReviewing] = useState(false)
  const done = analysis.status === 'completed'
  const reviewed = analysis.review_status !== 'pending'

  const download = async () => {
    const blob = await downloadSegmentation(analysis.analysis_id)
    const url = URL.createObjectURL(blob)
    const link = Object.assign(document.createElement('a'), { href: url,
      download: `ai-analysis-${analysis.analysis_id}-seg.dcm` })
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="ai-card">
      <div className="ai-card__head">
        <strong>AI analysis #{analysis.analysis_id}</strong>
        <Badge tone={RUN_TONE[analysis.status]}>{analysis.status}</Badge>
        {done && <Badge tone={REVIEW_TONE[analysis.review_status]}>review: {analysis.review_status}</Badge>}
        <span className="ai-muted">
          {analysis.model_version || 'AI model'} · started by {analysis.requested_by_name} · {formatDateTime(analysis.created_at)}
        </span>
      </div>

      {analysis.status === 'failed' && <Alert variant="error">{analysis.error_message || 'The AI job failed.'}</Alert>}
      {!done && analysis.status !== 'failed' && (
        <div className="ai-row">
          <span className="ai-muted">The AI is working. A CT takes a few minutes on a GPU, longer on a CPU.</span>
          {manage && (
            <Button size="sm" variant="secondary" disabled={busy}
              onClick={() => act(() => refreshAnalysis(analysis.analysis_id), 'Checked the AI service again.')}>
              Check again
            </Button>
          )}
        </div>
      )}

      {done && (
        <>
          <dl className="ai-facts">
            <div><dt>Liver volume (AI)</dt><dd>{ml(analysis.ai_liver_volume_ml)}</dd></div>
            <div><dt>Liver volume (confirmed)</dt><dd>{ml(analysis.confirmed_liver_volume_ml)}</dd></div>
            <div><dt>Lesions found</dt><dd>{analysis.lesions.length}</dd></div>
            {reviewed && <div><dt>Reviewed by</dt><dd>{analysis.reviewed_by_name} · {formatDateTime(analysis.reviewed_at)}</dd></div>}
          </dl>
          {analysis.warnings.map((w) => <Alert key={w} variant="warning">{w}</Alert>)}
          {analysis.review_note && <p className="ai-muted">Review note: {analysis.review_note}</p>}
          <LesionTable lesions={analysis.lesions} />
          <div className="ai-row">
            {analysis.segmentation_url && (
              <Button size="sm" variant="secondary" onClick={download}>Download segmentation (DICOM SEG)</Button>
            )}
            {manage && !signed && !reviewing && (
              <Button size="sm" variant="primary" onClick={() => setReviewing(true)}>
                {reviewed ? 'Change review' : 'Review AI result'}
              </Button>
            )}
          </div>
          {reviewing && (
            <ReviewForm analysis={analysis} busy={busy} onCancel={() => setReviewing(false)}
              onSubmit={async (body) => {
                if (await act(() => reviewAnalysis(analysis.analysis_id, body), 'Review saved. The CDSS was updated.')) {
                  setReviewing(false)
                }
              }} />
          )}
        </>
      )}
    </div>
  )
}

function LesionTable({ lesions }) {
  if (lesions.length === 0) return <p className="ai-muted">No lesion of 10 mm or more was found.</p>
  return (
    <div className="table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            <th>Lesion</th><th>Segment</th><th>AI diameter</th><th>AI volume</th>
            <th>Confirmed diameter</th><th>LI-RADS</th><th>Review</th>
          </tr>
        </thead>
        <tbody>
          {lesions.map((l) => (
            <tr key={l.lesion_id}>
              <td>{l.lesion_no}</td>
              <td>{l.couinaud_segment || '—'}</td>
              <td>{mm(l.ai_diameter_mm)}</td>
              <td>{ml(l.ai_volume_ml)}</td>
              <td>{mm(l.confirmed_diameter_mm)}</td>
              <td>{l.lirads_category || '—'}</td>
              <td><Badge tone={REVIEW_TONE[l.review_status]}>{l.review_status}</Badge></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** One row per lesion: keep / change diameter / reject, and its LI-RADS category. */
function ReviewForm({ analysis, busy, onSubmit, onCancel }) {
  const [rows, setRows] = useState(() => Object.fromEntries(analysis.lesions.map((l) => [l.lesion_id, {
    action: l.review_status === 'rejected' ? 'reject' : l.review_status === 'edited' ? 'edit' : 'keep',
    diameter: l.confirmed_diameter_mm ?? l.ai_diameter_mm,
    lirads: l.lirads_category || '',
  }])))
  const [volume, setVolume] = useState('')
  const [note, setNote] = useState(analysis.review_note || '')
  const [rejecting, setRejecting] = useState(false)
  const [error, setError] = useState('')

  const set = (id, field, value) => setRows((all) => ({ ...all, [id]: { ...all[id], [field]: value } }))

  const save = () => {
    const changed = analysis.lesions.filter((l) => rows[l.lesion_id].action !== 'keep')
    if (changed.some((l) => rows[l.lesion_id].action === 'edit' && !(Number(rows[l.lesion_id].diameter) > 0))) {
      setError('Give the confirmed diameter of each changed lesion.')
      return
    }
    const edited = changed.length > 0 || volume !== ''
    onSubmit({
      decision: edited ? 'edited' : 'accepted',
      note,
      ...(volume !== '' && { confirmed_liver_volume_ml: volume }),
      lesions: changed.map((l) => (rows[l.lesion_id].action === 'reject'
        ? { lesion_id: l.lesion_id, review_status: 'rejected' }
        : { lesion_id: l.lesion_id, review_status: 'edited', confirmed_diameter_mm: rows[l.lesion_id].diameter })),
      classifications: analysis.lesions.filter((l) => rows[l.lesion_id].action !== 'reject')
        .map((l) => ({ lesion_id: l.lesion_id, lirads_category: rows[l.lesion_id].lirads })),
    })
  }

  return (
    <div className="ai-review">
      <h4>Review AI analysis #{analysis.analysis_id}</h4>
      <p className="ai-muted">
        Check each lesion on the images. Keep the AI diameter, correct it, or reject a false finding. Give each kept
        lesion its LI-RADS category: LR-5 and LR-TIV count as HCC in the Milan check.
      </p>
      {error && <Alert variant="error">{error}</Alert>}
      {analysis.lesions.map((l) => (
        <div className="ai-review__row" key={l.lesion_id}>
          <strong>Lesion {l.lesion_no}</strong>
          <span className="ai-muted">AI {mm(l.ai_diameter_mm)}{l.couinaud_segment && ` · segment ${l.couinaud_segment}`}</span>
          <SelectField label="Decision" value={rows[l.lesion_id].action}
            onChange={(e) => set(l.lesion_id, 'action', e.target.value)}
            options={[{ value: 'keep', label: 'Keep AI value' }, { value: 'edit', label: 'Change diameter' },
              { value: 'reject', label: 'Reject (not a lesion)' }]} />
          {rows[l.lesion_id].action === 'edit' && (
            <TextField label="Confirmed diameter (mm)" type="number" min="0.1" step="0.1"
              value={rows[l.lesion_id].diameter} onChange={(e) => set(l.lesion_id, 'diameter', e.target.value)} />
          )}
          {rows[l.lesion_id].action !== 'reject' && (
            <SelectField label="LI-RADS" value={rows[l.lesion_id].lirads} placeholder="Not classified"
              onChange={(e) => set(l.lesion_id, 'lirads', e.target.value)} options={LIRADS_OPTIONS} />
          )}
        </div>
      ))}
      <div className="ai-review__row">
        <TextField label="Confirmed liver volume (mL)" type="number" min="0" step="0.1" value={volume}
          hint={`Leave empty to keep the AI value (${ml(analysis.ai_liver_volume_ml)}).`}
          onChange={(e) => setVolume(e.target.value)} />
      </div>
      <TextAreaField label="Note" optional value={note} onChange={(e) => setNote(e.target.value)} />
      <div className="ai-row">
        <Button variant="primary" disabled={busy} onClick={save}>Save review</Button>
        <Button variant="danger" disabled={busy} onClick={() => setRejecting(true)}>Reject whole result</Button>
        <Button variant="secondary" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
      <ConfirmDialog open={rejecting} title="Reject the whole AI result?" confirmLabel="Reject result" tone="danger"
        busy={busy} onCancel={() => setRejecting(false)}
        onConfirm={() => {
          if (!note.trim()) {
            setError('Write the reason in the note before rejecting.')
            setRejecting(false)
            return
          }
          setRejecting(false)
          onSubmit({ decision: 'rejected', note })
        }}>
        Nothing from this analysis will be used by the CDSS. The reason in the note is required and kept.
      </ConfirmDialog>
    </div>
  )
}

function ReportSection({ study, report, manage, busy, act, pendingReview }) {
  // Keyed by report.updated_at: a saved report remounts this form with the stored values.
  const [form, setForm] = useState(() => ({ ...Object.fromEntries(REPORT_FIELDS.map((f) => [f, ''])), ...pick(report) }))
  const [confirmSign, setConfirmSign] = useState(false)

  const signed = report?.status === 'signed'
  const set = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }))

  if (report === undefined) return null
  if (signed || !manage) {
    return (
      <div className="ai-report">
        <div className="ai-card__head">
          <strong>Radiology report</strong>
          {report && <Badge tone={signed ? 'success' : 'warning'}>{report.status}</Badge>}
          {signed && <span className="ai-muted">signed by {report.radiologist_name} · {formatDateTime(report.signed_at)}</span>}
        </div>
        {!report ? <p className="ai-muted">No report written yet.</p> : (
          <dl className="ai-facts">
            <div><dt>Findings</dt><dd className="imaging-pre">{report.findings || '—'}</dd></div>
            <div><dt>Impression</dt><dd className="imaging-pre">{report.impression || '—'}</dd></div>
            <div><dt>LI-RADS</dt><dd>{report.lirads_category || '—'}</dd></div>
            <div><dt>Macrovascular invasion</dt><dd>{report.vascular_invasion || '—'}</dd></div>
            <div><dt>Extrahepatic spread</dt><dd>{report.extrahepatic_spread || '—'}</dd></div>
          </dl>
        )}
      </div>
    )
  }

  return (
    <div className="ai-report">
      <div className="ai-card__head">
        <strong>Radiology report</strong>
        <Badge tone="warning">{report ? 'draft' : 'not written'}</Badge>
      </div>
      <TextAreaField label="Findings" optional rows={4} value={form.findings} onChange={set('findings')} />
      <TextAreaField label="Impression" rows={2} value={form.impression} onChange={set('impression')} />
      <div className="ai-review__row">
        <SelectField label="LI-RADS (overall)" optional placeholder="Not given" value={form.lirads_category}
          onChange={set('lirads_category')} options={LIRADS_OPTIONS} />
        <SelectField label="Macrovascular invasion" placeholder="Choose" value={form.vascular_invasion}
          onChange={set('vascular_invasion')} options={FINDING_OPTIONS} />
        <SelectField label="Extrahepatic spread" placeholder="Choose" value={form.extrahepatic_spread}
          onChange={set('extrahepatic_spread')} options={FINDING_OPTIONS} />
      </div>
      {pendingReview && <Alert variant="warning">Review the AI result before signing the report.</Alert>}
      <div className="ai-row">
        <Button variant="secondary" disabled={busy}
          onClick={() => act(() => saveReport(study.study_id, form), 'Report draft saved.')}>Save draft</Button>
        <Button variant="primary" disabled={busy || pendingReview} onClick={() => setConfirmSign(true)}>Sign report</Button>
      </div>
      <ConfirmDialog open={confirmSign} title="Sign the report?" confirmLabel="Sign report" busy={busy}
        onCancel={() => setConfirmSign(false)}
        onConfirm={async () => {
          setConfirmSign(false)
          await act(async () => {
            await saveReport(study.study_id, form)
            await signReport(study.study_id)
          }, 'Report signed. The CDSS Milan check was updated.')
        }}>
        A signed report and the AI review it is based on cannot be changed afterwards.
      </ConfirmDialog>
    </div>
  )
}

function pick(report) {
  return report ? Object.fromEntries(REPORT_FIELDS.map((f) => [f, report[f] || ''])) : {}
}
