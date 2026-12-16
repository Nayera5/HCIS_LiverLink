// AI liver analysis and radiology report of each DICOM study of a patient (modules 9 and 7, spec 4.22–4.24).
// Radiologist: run the AI on a CT series, see its review (done in the viewer's AI tab: accept / edit / reject each
// lesion, LI-RADS category), write and sign the report. Doctors read. The CDSS (Milan check) uses only reviewed results and a signed report.
// Donors: after the review, the radiologist confirms the graft / remnant split (CDSS GRWR and remnant checks).
import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import {
  GRAFT_TYPES, HCC_LIRADS, LIRADS, confirmVolumetry, downloadSegmentation, getReport, getStudyAnalyses, getVolumetry,
  refreshAnalysis, runAnalysis, saveReport, signReport,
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
import { ChevronDownIcon, ScanIcon } from '../../components/ui/icons'
import { formatDateTime } from '../../utils/format'
import { couinaudVolumes } from '../../viewer/aiOverlay'
import { viewerPath } from './dicomStudies'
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

export default function AiAnalysisPanel({ patientId, imagingOrderId = null, refreshKey = 0 }) {
  // refreshKey changes when images were uploaded: a new loader reloads the studies.
  const loader = useCallback(() => listDicomStudies(patientId, { imagingOrderId }), [patientId, imagingOrderId, refreshKey]) // eslint-disable-line react-hooks/exhaustive-deps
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
  // Each study is a drop-down: closed it is one line with a summary; opened it shows the analyses and the report.
  const [open, setOpen] = useState(false)
  const latest = data?.analyses[0]
  const bodyId = `ai-study-${study.study_id}`

  return (
    <section className={`ai-study${open ? ' is-open' : ''}`}>
      <button type="button" className="ai-study__head" aria-expanded={open} aria-controls={bodyId}
        onClick={() => setOpen((v) => !v)}>
        <ChevronDownIcon className="ai-chevron" size={18} />
        <span className="ai-study__title">{title} <span className="ai-muted">(study #{study.study_id})</span></span>
        {data && (
          <span className="ai-study__summary">
            <span className="ai-muted">{data.analyses.length} AI analys{data.analyses.length === 1 ? 'is' : 'es'}</span>
            {running && <Badge tone="info">AI running</Badge>}
            {latest && !running && <Badge tone={RUN_TONE[latest.status]}>latest: {latest.status}</Badge>}
            {latest?.status === 'completed' && <Badge tone={REVIEW_TONE[latest.review_status]}>review: {latest.review_status}</Badge>}
            {report && <Badge tone={signed ? 'success' : 'warning'}>report: {report.status}</Badge>}
          </span>
        )}
      </button>
      <div id={bodyId} className="ai-study__body" hidden={!open}>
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
          ) : data.analyses.map((analysis, index) => (
            <AnalysisCard key={analysis.analysis_id} analysis={analysis} manage={manage} signed={signed}
              busy={busy} act={act} defaultOpen={index === 0} />
          ))}
          <ReportSection key={report?.updated_at || 'none'} study={study} report={report} manage={manage} busy={busy} act={act}
            pendingReview={data.analyses.some((a) => a.status === 'completed' && a.review_status === 'pending')} />
        </>
      )}
      </div>
    </section>
  )
}

// `defaultOpen`: the newest analysis starts opened; older ones are one line until clicked.
// The review itself is done in the viewer (AI tab); here it is shown read-only.
function AnalysisCard({ analysis, manage, signed, busy, act, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen)
  const done = analysis.status === 'completed'
  const reviewed = analysis.review_status !== 'pending'
  const navigate = useNavigate()
  const location = useLocation()
  // The viewer opens on the analysed series with the segmentation drawn over the CT.
  const viewOnImages = () => navigate(
    `${viewerPath(analysis.study)}?series=${encodeURIComponent(analysis.series_instance_uid)}&panel=ai`,
    { state: { from: `${location.pathname}${location.search}` } },
  )

  const download = async () => {
    const blob = await downloadSegmentation(analysis.analysis_id)
    const url = URL.createObjectURL(blob)
    const link = Object.assign(document.createElement('a'), { href: url,
      download: `ai-analysis-${analysis.analysis_id}-seg.dcm` })
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className={`ai-card${open ? ' is-open' : ''}`}>
      <button type="button" className="ai-card__head ai-card__toggle" aria-expanded={open}
        onClick={() => setOpen((v) => !v)}>
        <ChevronDownIcon className="ai-chevron" size={16} />
        <strong>AI analysis #{analysis.analysis_id}</strong>
        <Badge tone={RUN_TONE[analysis.status]}>{analysis.status}</Badge>
        {done && <Badge tone={REVIEW_TONE[analysis.review_status]}>review: {analysis.review_status}</Badge>}
        <span className="ai-muted">
          {analysis.model_version || 'AI model'} · started by {analysis.requested_by_name} · {formatDateTime(analysis.created_at)}
        </span>
      </button>
      {open && (
      <>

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
          <SegmentVolumes volumes={analysis.segment_volumes_ml} />
          {['queued', 'running'].includes(analysis.segment_masks?.status) && (
            <p className="ai-muted">Making the Couinaud segment masks for the viewer (segments model only, a few minutes)…</p>
          )}
          {analysis.segment_masks?.status === 'failed' && (
            <Alert variant="error">Segment masks: {analysis.segment_masks.error || 'could not be made.'}</Alert>
          )}
          <div className="ai-row">
            {analysis.segmentation_url && (
              <>
                <Button size="sm" variant="primary" onClick={viewOnImages}>View segmentation on images</Button>
                <Button size="sm" variant="secondary" onClick={download}>Download segmentation (DICOM SEG)</Button>
              </>
            )}
            {manage && !signed && analysis.segmentation_url && (
              <Button size="sm" variant="primary" onClick={viewOnImages}>
                {reviewed ? 'Change review in viewer' : 'Review in viewer'}
              </Button>
            )}
          </div>
          {manage && !signed && (
            <p className="ai-muted">
              {analysis.review_status === 'pending' ? 'Not reviewed yet. ' : ''}
              The review (decision, diameter, LI-RADS) is done in the viewer, AI tab, while looking at the images.
            </p>
          )}
          {analysis.analysis_type === 'donor_volumetry' && (
            reviewed && analysis.review_status !== 'rejected'
              ? <DonorVolumetry key={analysis.reviewed_at} analysis={analysis} manage={manage} segmentTable={false} />
              : <p className="ai-muted">Donor volumetry: review the AI result first, then confirm the graft split.</p>
          )}
        </>
      )}
      </>
      )}
    </div>
  )
}

const graftLabel = (value) => GRAFT_TYPES.find((t) => t.value === value)?.label || value

/**
 * Donor graft / remnant split. The AI's Couinaud segment volumes give a proposal per graft type; the radiologist
 * can change it and confirms. Remounted (key) after each review, because the confirmed liver volume may change.
 * Also shown in the viewer's AI tab, which lists the segment volumes in its legend (`segmentTable` false).
 */
export function DonorVolumetry({ analysis, manage, segmentTable = true }) {
  const loader = useCallback(() => getVolumetry(analysis.analysis_id), [analysis.analysis_id])
  const { data, error, reload } = useApi(loader)
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)

  if (error) return <Alert variant="error">{getErrorMessage(error, 'Could not load the donor volumetry.')}</Alert>
  if (!data) return <LoadingBlock label="Loading donor volumetry" />

  const total = Number(data.total_volume_ml)
  const segments = Object.entries(data.segment_volumes_ml)
  const confirmed = data.volumetry
  const choose = (graftType, caseDonor) => {
    const proposal = data.proposals[graftType]
    setForm({
      graft_type: graftType, case_donor: caseDonor ?? form?.case_donor ?? data.cases[0]?.case_donor ?? '',
      graft: proposal ? String(Number(proposal.graft_volume_ml)) : '',
      remnant: proposal ? String(Number(proposal.remnant_volume_ml)) : '',
    })
  }
  const graft = Number(form?.graft)
  const remnant = Number(form?.remnant)
  const sumOff = form && form.graft !== '' && form.remnant !== '' && Math.abs(graft + remnant - total) > total * 0.02

  const submit = async () => {
    setBusy(true)
    setMessage(null)
    try {
      await confirmVolumetry(analysis.analysis_id, {
        graft_type: form.graft_type, graft_volume_ml: form.graft, remnant_volume_ml: form.remnant,
        case_donor: data.cases.length > 1 ? Number(form.case_donor) : null,
      })
      setForm(null)
      setMessage({ variant: 'success', text: 'Volumetry confirmed. The CDSS donor check (GRWR, remnant) was updated.' })
      reload()
    } catch (err) {
      setMessage({ variant: 'error', text: getErrorMessage(err, 'Could not confirm the volumetry.') })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="ai-review">
      <h4>Donor volumetry</h4>
      <p className="ai-muted">The CDSS uses the confirmed split for the GRWR and remnant checks.</p>
      {message && <Alert variant={message.variant}>{message.text}</Alert>}
      {confirmed && (
        <dl className="ai-facts">
          <div><dt>Graft</dt><dd>{graftLabel(confirmed.graft_type)} · {ml(confirmed.graft_volume_ml)}</dd></div>
          <div><dt>Remnant</dt><dd>{ml(confirmed.remnant_volume_ml)} ({Number(confirmed.remnant_percent)} %)</dd></div>
          <div><dt>Total liver</dt><dd>{ml(confirmed.total_volume_ml)}</dd></div>
          <div><dt>Confirmed by</dt><dd>{confirmed.confirmed_by_name} · {formatDateTime(confirmed.confirmed_at)} · case #{confirmed.case}</dd></div>
        </dl>
      )}
      {data.outdated && (
        <Alert variant="warning">The AI review changed after this split was confirmed. Confirm it again: until then the
          CDSS does not use it.</Alert>
      )}
      {segments.length > 0 ? segmentTable && (
        <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th scope="col">Segment</th>{segments.map(([name]) => <th key={name} scope="col">{name}</th>)}</tr></thead>
            <tbody><tr><td>AI volume</td>{segments.map(([name, value]) => <td key={name}>{ml(value)}</td>)}</tr></tbody>
          </table>
        </div>
      ) : (
        <p className="ai-muted">This AI run has no segment volumes: enter the graft and remnant volumes yourself.</p>
      )}
      {data.cases.length === 0 && <p className="ai-muted">Add this donor to a transplant case to confirm a volumetry.</p>}
      {manage && data.cases.length > 0 && !form && (
        <div className="ai-row">
          <Button size="sm" variant="primary" onClick={() => choose(confirmed?.graft_type || GRAFT_TYPES[0].value)}>
            {confirmed ? 'Change volumetry' : 'Confirm volumetry'}
          </Button>
        </div>
      )}
      {form && (
        <>
          <div className="ai-review__row">
            <SelectField label="Graft type" value={form.graft_type} options={GRAFT_TYPES}
              onChange={(e) => choose(e.target.value)} />
            {data.cases.length > 1 && (
              <SelectField label="Transplant case" value={String(form.case_donor)}
                options={data.cases.map((c) => ({ value: String(c.case_donor),
                  label: `Case #${c.case} · ${c.recipient_name} (${c.recipient_mrn})` }))}
                onChange={(e) => setForm({ ...form, case_donor: e.target.value })} />
            )}
            <TextField label="Graft volume (mL)" type="number" min="0.1" step="0.1" value={form.graft}
              onChange={(e) => setForm({ ...form, graft: e.target.value })} />
            <TextField label="Remnant volume (mL)" type="number" min="0.1" step="0.1" value={form.remnant}
              onChange={(e) => setForm({ ...form, remnant: e.target.value })}
              hint={form.remnant !== '' && total ? `Remnant ${(remnant / total * 100).toFixed(1)} % of ${ml(total)}` : undefined} />
          </div>
          {sumOff && <Alert variant="warning">Graft + remnant must match the confirmed liver volume ({ml(total)}) within 2%.</Alert>}
          <div className="ai-row">
            <Button size="sm" variant="secondary" onClick={() => setForm(null)} disabled={busy}>Cancel</Button>
            <Button size="sm" variant="primary" loading={busy} disabled={!form.graft || !form.remnant || sumOff}
              onClick={submit}>Confirm volumetry</Button>
          </div>
        </>
      )}
    </div>
  )
}

/**
 * The AI's volume of each Couinaud segment (I–VIII), in the same colours as the viewer overlay, with each segment's
 * share of the total. Shown for every completed run that has them, reviewed or not.
 */
export function SegmentVolumes({ volumes }) {
  const rows = couinaudVolumes(volumes)
  if (!rows.length) return null
  const total = rows.reduce((sum, r) => sum + r.ml, 0)
  return (
    <div className="table-wrap">
      <table className="data-table ai-segments">
        <thead><tr><th scope="col">Couinaud segment</th><th scope="col">AI volume</th><th scope="col">Share</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.name}>
              <td><span className="ai-swatch" style={{ background: r.color }} aria-hidden="true" />Segment {r.name}</td>
              <td>{r.ml.toFixed(1)} mL</td>
              <td>{r.percent.toFixed(1)} %</td>
            </tr>
          ))}
          <tr className="ai-segments__total"><td>All segments</td><td>{total.toFixed(1)} mL</td><td>100 %</td></tr>
        </tbody>
      </table>
    </div>
  )
}

export function LesionTable({ lesions }) {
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
export function ReviewForm({ analysis, busy, onSubmit, onCancel }) {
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
