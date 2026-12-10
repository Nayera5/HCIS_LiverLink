// Side-panel section of the viewer for the segmentation overlay: which segmentation (AI or a stored DICOM SEG file),
// status, show / hide, colour legend. `ai` comes from useAiSegmentation; `note` says where the overlay is drawn.
import { segmentColor } from '../../viewer/aiOverlay'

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
    </section>
  )
}
