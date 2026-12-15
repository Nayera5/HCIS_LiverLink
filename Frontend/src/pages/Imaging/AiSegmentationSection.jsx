// Side-panel section of the viewer for the segmentation overlay: which segmentation (AI or a stored DICOM SEG file),
// status, show / hide, colour legend. `ai` comes from useAiSegmentation; `note` says where the overlay is drawn.
// For an AI analysis it also shows the lesions and the same review form as the AI panel (decision, diameter,
// LI-RADS), so the radiologist reviews while looking at the images.
import { useEffect, useState } from 'react'
import { getReport, reviewAnalysis } from '../../api/ai'
import { getErrorMessage } from '../../api/auth'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { segmentColor } from '../../viewer/aiOverlay'
import { LesionTable, ReviewForm } from './AiAnalysisPanel'

export default function AiSegmentationSection({ ai, visible, onToggle, note = '' }) {
  const source = ai.source
  return (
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
            ? 'The AI analysis of this series is running. The segmentation appears here when it finishes.'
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
          <ul className="dv-legend">
            {ai.labelmap.segments.map((s) => (
              <li key={s.value}>
                <span className="dv-legend__swatch" style={{ background: `rgb(${segmentColor(s.value).slice(0, 3).join(',')})` }} />
                {s.label}
              </li>
            ))}
          </ul>
          <p className="dv-note">
            {source.kind === 'ai'
              ? `${source.label}. An AI suggestion; the radiologist's review decides.`
              : `${source.label}: a segmentation file stored with the study (not made by the LiverLink AI).`}
            {note ? ` ${note}` : ''}
          </p>
        </>
      )}
      {source?.kind === 'ai' && <ViewerReview key={source.id} analysis={source.analysis} onSaved={ai.reload} />}
    </section>
  )
}

/** The analysis' lesions and, for a radiologist while the report is not signed, the review form. */
function ViewerReview({ analysis, onSaved }) {
  const { can } = useAuth()
  const [signed, setSigned] = useState(null) // null until the report was checked
  const [reviewing, setReviewing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)

  useEffect(() => {
    let active = true
    getReport(analysis.study)
      .then((report) => active && setSigned(report?.status === 'signed'))
      .catch(() => active && setSigned(false)) // the backend still refuses a review of a signed study
    return () => { active = false }
  }, [analysis.study])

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
