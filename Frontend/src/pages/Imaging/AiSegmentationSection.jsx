// The viewer's AI tab, shared by Stack and MPR / Volume rendering modes. `ai` comes from useAiSegmentation.
//   AI analysis   the radiologist runs the AI on this series (patient: liver and lesions; donor: also the Couinaud
//                 segments for the graft / remnant split); the run's status, and its error when it failed.
//   Results       the shown analysis' numbers: liver volume (AI, confirmed), lesions, model, warnings.
//   Segmentation  which segmentation is drawn (AI or a stored DICOM SEG file), show / hide, and the colour legend:
//                 liver, each Couinaud segment (with its volume) and each lesion, each one can be hidden.
//   Lesions       the same review form as the AI panel (decision, diameter, LI-RADS), done while looking at the images.
//   Donor volumetry  after the review, the graft / remnant split confirmed by the radiologist (CDSS GRWR, remnant).
// `note` says where the overlay is drawn; `series` and `study` are the viewer's.
import { useEffect, useState } from 'react'
import { getReport, reviewAnalysis } from '../../api/ai'
import { getErrorMessage } from '../../api/auth'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/Feedback'
import { formatDateTime } from '../../utils/format'
import { SEGMENT_KINDS, cssColor } from '../../viewer/aiOverlay'
import { DonorVolumetry, LesionTable, ReviewForm, SegmentVolumes } from './AiAnalysisPanel'

const STATUS_TEXT = { queued: 'queued', running: 'running', completed: 'completed', failed: 'failed' }
const TYPE_TEXT = { liver_lesion: 'Liver and lesions', donor_volumetry: 'Donor volumetry' }
const ml = (value) => (value === null || value === undefined || value === '' ? '—' : `${Number(value)} mL`)
const mm = (value) => (value === null || value === undefined || value === '' ? '—' : `${Number(value)} mm`)

export default function AiSegmentationSection({ ai, visible, onToggle, note = '', series = null, study = null }) {
  const { can } = useAuth()
  const manage = can('imaging.manage')
  const source = ai.source
  const analysis = source?.kind === 'ai' ? source.analysis : null
  const studyId = study?.study_id ?? analysis?.study ?? null

  // Signed report: the study is final (no new run, no review). Checked again after each run or review.
  const [signed, setSigned] = useState(null) // null until checked
  const reviewedAt = analysis?.reviewed_at
  useEffect(() => {
    if (!studyId) return undefined
    let active = true
    getReport(studyId)
      .then((report) => active && setSigned(report?.status === 'signed'))
      .catch(() => active && setSigned(false)) // the backend still refuses what a signed study does not allow
    return () => { active = false }
  }, [studyId, reviewedAt, ai.latest?.analysis_id])

  return (
    <>
      <RunSection ai={ai} series={series} study={study} manage={manage} signed={signed} />
      {analysis && (
        <ResultsSection analysis={analysis} manage={manage} onAddMasks={ai.addMasks}
          masks={ai.state === 'ready' ? ai.labelmap.segments.some((s) => s.kind === 'couinaud') : null} />
      )}

      <section className="dv-section">
        <h3 className="dv-section__title">Segmentation</h3>
        {ai.sources.length > 1 && (
          <label className="dv-field">
            <span>Show</span>
            <select value={source?.key || ''} onChange={(event) => ai.choose(event.target.value)}>
              {ai.sources.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
          </label>
        )}
        {ai.state === 'none' && (
          <p className="dv-note">
            {ai.running
              ? 'The segmentation appears here when the AI analysis finishes.'
              : 'No segmentation of this series (no completed AI analysis, no DICOM SEG file).'}
          </p>
        )}
        {ai.state === 'loading' && <p className="dv-note">Loading the segmentation…</p>}
        {ai.state === 'error' && <p className="dv-note" role="alert">{ai.error}</p>}
        {ai.state === 'ready' && (
          <>
            <label className="dv-check">
              <input type="checkbox" checked={visible} onChange={onToggle} />
              Show overlay
            </label>
            <Legend ai={ai} analysis={analysis} disabled={!visible} />
            <p className="dv-note">
              {source.kind === 'ai'
                ? `${source.label}. An AI suggestion; the radiologist's review decides.`
                : `${source.label}: a segmentation file stored with the study (not made by the LiverLink AI).`}
              {note ? ` ${note}` : ''}
            </p>
          </>
        )}
      </section>

      {analysis && (
        <section className="dv-section">
          <ViewerReview key={analysis.analysis_id} analysis={analysis} signed={signed} onSaved={ai.reload} />
        </section>
      )}
      {analysis?.analysis_type === 'donor_volumetry' && (
        <section className="dv-section">
          <h3 className="dv-section__title">Donor volumetry</h3>
          {['accepted', 'edited'].includes(analysis.review_status) ? (
            <div className="dv-review">
              <DonorVolumetry key={analysis.reviewed_at} analysis={analysis} manage={manage} segmentTable={false} />
            </div>
          ) : (
            <p className="dv-note">
              {analysis.review_status === 'rejected'
                ? 'The AI result was rejected: run the analysis again to get a split.'
                : 'Review the AI result first (Lesions above), then confirm the graft / remnant split here.'}
            </p>
          )}
        </section>
      )}
    </>
  )
}

/** Start an AI run on this series, and the state of the newest run (queued / running / failed). */
function RunSection({ ai, series, study, manage, signed }) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)
  const [confirming, setConfirming] = useState(false)
  const latest = ai.latest
  const donor = study?.patient?.category === 'donor' || latest?.analysis_type === 'donor_volumetry'
  const isCt = !series?.modality || series.modality === 'CT'
  const hasResult = ai.sources.some((s) => s.kind === 'ai')

  const act = async (action, done) => {
    setBusy(true)
    setMessage(null)
    try {
      await action()
      setMessage({ variant: 'success', text: done })
    } catch (err) {
      setMessage({ variant: 'error', text: getErrorMessage(err, 'The request failed.') })
    } finally {
      setBusy(false)
    }
  }
  const run = () => act(ai.run, 'AI analysis started. It runs in the background; this tab checks every 15 seconds and '
    + 'shows the segmentation when it finishes.')

  if (!manage && !latest) return null
  return (
    <section className="dv-section">
      <h3 className="dv-section__title">AI analysis</h3>
      <div className="dv-review">
        {message && <Alert variant={message.variant}>{message.text}</Alert>}
        {latest && (
          <p className="dv-note">
            Latest: #{latest.analysis_id} · {TYPE_TEXT[latest.analysis_type] || 'AI analysis'} ·{' '}
            <span className={`dv-status dv-status--${latest.status}`}>{STATUS_TEXT[latest.status] || latest.status}</span>
            {' '}· {latest.requested_by_name} · {formatDateTime(latest.created_at)}
          </p>
        )}
        {latest?.status === 'failed' && (
          <Alert variant="error">{latest.error_message || 'The AI job failed.'}</Alert>
        )}
        {ai.running ? (
          <>
            <p className="dv-note dv-note--busy">
              <span className="dv-spinner" aria-hidden="true" />
              The AI is working on this series. A CT takes a few minutes on a GPU, longer on a CPU.
            </p>
            {manage && (
              <Button size="sm" variant="secondary" disabled={busy}
                onClick={() => act(ai.refresh, 'Checked the AI service again.')}>Check again</Button>
            )}
          </>
        ) : manage && (
          signed ? (
            <p className="dv-note">The study&apos;s report is signed: no new AI run.</p>
          ) : !isCt ? (
            <p className="dv-note">The AI analyses CT series only; this series is {series.modality}.</p>
          ) : (
            <>
              <p className="dv-note">
                {donor
                  ? 'Donor: the AI segments the liver, its Couinaud segments I–VIII (for the graft / remnant split) and any lesion.'
                  : 'The AI segments the liver and its lesions, and gives the Couinaud segment of each lesion.'}
              </p>
              <Button size="sm" variant="primary" loading={busy} disabled={busy || signed === null}
                onClick={() => (hasResult ? setConfirming(true) : run())}>
                {hasResult ? 'Run AI analysis again' : 'Run AI analysis on this series'}
              </Button>
            </>
          )
        )}
        <ConfirmDialog open={confirming} title="Run the AI again?" confirmLabel="Run AI analysis" busy={busy}
          onCancel={() => setConfirming(false)}
          onConfirm={() => {
            setConfirming(false)
            run()
          }}>
          The new result is shown when it finishes and needs its own review. The earlier analyses are kept.
        </ConfirmDialog>
      </div>
    </section>
  )
}

/**
 * The shown analysis' numbers, with the Couinaud segment volumes. `masks`: the shown segmentation has the segment
 * masks (true), has not (false: a run made before the masks were saved), or is not loaded yet (null).
 */
function ResultsSection({ analysis, masks, manage, onAddMasks }) {
  const kept = analysis.lesions.filter((l) => l.review_status !== 'rejected')
  const reviewed = analysis.review_status !== 'pending'
  const segments = Object.keys(analysis.segment_volumes_ml || {}).length
  return (
    <section className="dv-section">
      <h3 className="dv-section__title">Results · #{analysis.analysis_id}</h3>
      <dl className="dv-meta">
        <div><dt>Type</dt><dd>{TYPE_TEXT[analysis.analysis_type] || analysis.analysis_type}</dd></div>
        <div><dt>Review</dt><dd><span className={`dv-status dv-status--${analysis.review_status}`}>{analysis.review_status}</span>
          {reviewed && analysis.reviewed_by_name ? ` · ${analysis.reviewed_by_name}` : ''}</dd></div>
        <div><dt>Liver (AI)</dt><dd>{ml(analysis.ai_liver_volume_ml)}</dd></div>
        <div><dt>Liver (confirmed)</dt><dd>{ml(analysis.confirmed_liver_volume_ml)}</dd></div>
        <div><dt>Lesions</dt><dd>{analysis.lesions.length} found{reviewed ? ` · ${kept.length} kept` : ''}</dd></div>
        <div><dt>Segments</dt><dd>{segments ? `Couinaud I–VIII (${segments})` : 'Not available for this run'}</dd></div>
        <div><dt>Model</dt><dd>{analysis.model_version || '—'}</dd></div>
        <div><dt>Finished</dt><dd>{analysis.finished_at ? formatDateTime(analysis.finished_at) : '—'}</dd></div>
      </dl>
      {segments > 0 && (
        <div className="dv-review">
          <SegmentVolumes volumes={analysis.segment_volumes_ml} />
        </div>
      )}
      {masks === false && (
        <AddMasks analysis={analysis} manage={manage} onAddMasks={onAddMasks} />
      )}
      {analysis.warnings.map((w) => <p key={w} className="dv-note dv-note--warn">{w}</p>)}
      {analysis.review_note && <p className="dv-note">Review note: {analysis.review_note}</p>}
    </section>
  )
}

/**
 * A run made before the segment masks were saved: its segments cannot be coloured. The radiologist can add them:
 * only the AI's segments model runs (a few minutes, not the whole analysis); the liver, lesions, volumes and review
 * stay. The overlay reloads by itself when the new segmentation is ready.
 */
function AddMasks({ analysis, manage, onAddMasks }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const state = analysis.segment_masks
  const working = ['queued', 'running'].includes(state?.status)
  const add = async () => {
    setBusy(true)
    setError('')
    try {
      await onAddMasks()
    } catch (err) {
      setError(getErrorMessage(err, 'Could not ask for the segment masks.'))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="dv-review">
      {working ? (
        <p className="dv-note dv-note--busy">
          <span className="dv-spinner" aria-hidden="true" />
          Making the segment masks (segments model only, a few minutes). The colours appear by themselves.
        </p>
      ) : (
        <p className="dv-note dv-note--warn">
          This run&apos;s segmentation has no Couinaud segment masks (it was made before they were saved), so the
          segments cannot be coloured on the images.
        </p>
      )}
      {state?.status === 'failed' && <Alert variant="error">{state.error || 'The segment masks could not be made.'}</Alert>}
      {error && <Alert variant="error">{error}</Alert>}
      {manage && !working && (
        <Button size="sm" variant="primary" loading={busy} disabled={busy} onClick={add}>
          Add segment masks (no new analysis)
        </Button>
      )}
    </div>
  )
}

/**
 * Colour legend, grouped by kind (liver, Couinaud segments, lesions, others). A check box shows or hides a whole
 * group or one segment. Couinaud segments show their AI volume (and share of the segments' total), lesions their
 * diameter and segment.
 */
function Legend({ ai, analysis, disabled }) {
  const { segments } = ai.labelmap
  const volumes = analysis?.segment_volumes_ml || {}
  const lesionOf = (label) => analysis?.lesions.find((l) => `Lesion ${l.lesion_no}` === label)

  const detail = (s) => {
    if (s.kind === 'liver') return ml(analysis?.confirmed_liver_volume_ml ?? analysis?.ai_liver_volume_ml)
    if (s.kind === 'couinaud' && volumes[s.couinaud] != null) return ml(volumes[s.couinaud])
    const lesion = s.kind === 'lesion' && lesionOf(s.label)
    if (lesion) {
      const diameter = lesion.confirmed_diameter_mm ?? lesion.ai_diameter_mm
      return [mm(diameter), lesion.couinaud_segment && `seg ${lesion.couinaud_segment}`,
        lesion.review_status === 'rejected' && 'rejected'].filter(Boolean).join(' · ')
    }
    return ''
  }

  return (
    <div className={`dv-legend${disabled ? ' is-disabled' : ''}`}>
      {SEGMENT_KINDS.map(({ kind, label }) => {
        const items = segments.filter((s) => s.kind === kind)
        if (!items.length) return null
        const values = items.map((s) => s.value)
        const allShown = values.every((v) => !ai.hidden.has(v))
        const single = items.length === 1 && kind === 'liver'
        return (
          <div key={kind} className="dv-legend__group">
            {!single && (
              <label className="dv-check dv-legend__head">
                <input type="checkbox" checked={allShown} disabled={disabled}
                  onChange={() => ai.setVisible(values, !allShown)} />
                {label} <span className="dv-legend__count">{items.length}</span>
              </label>
            )}
            <ul className={single ? '' : 'dv-legend__items'}>
              {items.map((s) => (
                <li key={s.value}>
                  <label className="dv-check">
                    <input type="checkbox" checked={!ai.hidden.has(s.value)} disabled={disabled}
                      onChange={(event) => ai.setVisible([s.value], event.target.checked)} />
                    <span className="dv-legend__swatch" style={{ background: cssColor(s) }} />
                    <span className="dv-legend__name">{s.name}</span>
                    <span className="dv-legend__meta">{detail(s)}</span>
                  </label>
                </li>
              ))}
            </ul>
          </div>
        )
      })}
    </div>
  )
}

/** The analysis' lesions and, for a radiologist while the report is not signed, the review form. */
function ViewerReview({ analysis, signed, onSaved }) {
  const { can } = useAuth()
  const [reviewing, setReviewing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)

  const submit = async (body) => {
    setBusy(true)
    setMessage(null)
    try {
      await reviewAnalysis(analysis.analysis_id, body)
      setReviewing(false)
      setMessage({ variant: 'success', text: 'Review saved. The CDSS was updated.' })
      onSaved()
    } catch (err) {
      setMessage({ variant: 'error', text: getErrorMessage(err, 'Could not save the review.') })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="dv-review">
      <h4 className="dv-section__title">Lesions · review: {analysis.review_status}</h4>
      {message && <Alert variant={message.variant}>{message.text}</Alert>}
      {reviewing ? (
        <ReviewForm analysis={analysis} busy={busy} onSubmit={submit} onCancel={() => setReviewing(false)} />
      ) : (
        <>
          <LesionTable lesions={analysis.lesions} />
          {can('imaging.manage') && signed === false && (
            <Button size="sm" variant="primary" onClick={() => setReviewing(true)}>
              {analysis.review_status === 'pending' ? 'Review AI result' : 'Change review'}
            </Button>
          )}
          {signed && <p className="dv-note">The report is signed: the review is final.</p>}
        </>
      )}
    </div>
  )
}
