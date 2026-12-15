// DICOM viewer workstation: /imaging/studies/:studyId/viewer, opened in the same tab from a study's eye button.
// A full-screen workspace of its own, outside the LiverLink app shell (same app, origin and session).
// Study and series come from GET /api/radiology/dicom-studies/<id>/; the backend groups the series and returns
// each one's slices in spatial order.
//
// Layout: a slim header (back, brand); a collapsible left sidebar with Patient, Series and Metadata sections; the
// viewer of the selected series (Stack / MPR / Volume rendering). The sidebar is opened and closed from the viewer's
// tool bar; it only hides (stays mounted), so the selected series and the viewer state are kept.
import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { getErrorMessage } from '../../api/auth'
import { fetchDicomPreview, getDicomStudy } from '../../api/imaging'
import { useApi } from '../../hooks/useApi'
import { formatDate, formatDateTime } from '../../utils/format'
import { BackIcon, ChevronIcon, SidebarIcon } from '../../viewer/icons'
import { ORDERING_LABELS, defaultSeries, dicomDate, displayInstances, mprStatus, seriesLabel, viewModeFor } from '../../viewer/stack'
import { useAiSegmentation } from '../../viewer/useAiSegmentation'
import ComparisonView from './ComparisonView'
import DicomWorkstation from './DicomWorkstation'
import DicomStackViewport from './DicomStackViewport'
import './DicomStudyViewer.css'

const TRANSFER_SYNTAX_NAMES = {
  '1.2.840.10008.1.2': 'Implicit VR Little Endian',
  '1.2.840.10008.1.2.1': 'Explicit VR Little Endian',
  '1.2.840.10008.1.2.2': 'Explicit VR Big Endian',
}

/** Where "Back to LiverLink" goes: the page that opened the viewer, else the study's order or patient. */
function backTarget(study, state) {
  if (state?.from) return state.from
  if (study?.imaging_order) return `/imaging/orders/${study.imaging_order}`
  if (study?.patient) return `/patients/${study.patient.id}`
  return '/imaging/orders'
}

export default function DicomStudyViewerPage() {
  const { studyId } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const loader = useCallback(() => getDicomStudy(studyId), [studyId])
  const { data, error, loading } = useApi(loader)
  // ?series=<uid> (e.g. "View on images" of an AI analysis) opens that series first.
  const [chosen, setChosen] = useState(() => searchParams.get('series'))
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [sections, setSections] = useState({ patient: true, series: true, metadata: false })
  // Comparison mode: two series side by side (this study's or the patient's other studies).
  const [comparing, setComparing] = useState(false)

  const study = data?.study
  const seriesList = data?.series || []
  // A DICOM SEG (AI segmentation) is not shown on its own: choosing it opens the CT series it segments, where the
  // segmentation is drawn as an overlay.
  const targetOf = (uid) => {
    const source = seriesList.find((s) => s.series_instance_uid === uid)?.source_series_uid
    return source && seriesList.some((s) => s.series_instance_uid === source) ? source : uid
  }
  const selected = seriesList.find((s) => s.series_instance_uid === targetOf(chosen)) || defaultSeries(seriesList)
  const toggleSection = (key) => setSections((s) => ({ ...s, [key]: !s[key] }))

  useEffect(() => {
    const previous = document.title
    document.title = 'DICOM Viewer · LiverLink'
    return () => { document.title = previous }
  }, [])

  // The sidebar toggle lives in the viewer's tool bar (and in the bar above any message), never across the top.
  const sidebarToggle = (
    <button type="button" className={`dv-tool${sidebarOpen ? ' is-active' : ''}`} aria-pressed={sidebarOpen}
      aria-controls="dv-sidebar" onClick={() => setSidebarOpen((open) => !open)}
      title={`${sidebarOpen ? 'Hide' : 'Show'} the sidebar (patient, series, metadata)${selected ? ` · ${seriesLabel(selected)}` : ''}`}>
      <SidebarIcon /><span>Series</span>
    </button>
  )
  const message = (content, tone = '') => (
    <>
      <div className="dv-toolbar">{sidebarToggle}</div>
      <div className={`dv-state${tone ? ` dv-state--${tone}` : ''}`} role={tone === 'error' ? 'alert' : 'status'}>{content}</div>
    </>
  )

  return (
    <div className="dv-app">
      <header className="dv-header">
        <button type="button" className="dv-back" onClick={() => {
          if (location.state?.backgroundLocation) navigate(-1)
          else navigate(backTarget(study, location.state))
        }}>
          <BackIcon size={16} /> Back to LiverLink
        </button>
        <div className="dv-brand" aria-hidden="true">
          <span className="dv-brand__mark">LL</span>
          <span className="dv-brand__name">LiverLink <em>DICOM Viewer</em></span>
        </div>
      </header>

      <div className={`dv-body${sidebarOpen ? '' : ' is-series-closed'}`}>
        <aside id="dv-sidebar" className="dv-panel dv-panel--left dv-sidebar" aria-label="Study sidebar" hidden={!sidebarOpen}>
          <SidebarSection id="dv-side-patient" title="Patient" open={sections.patient} onToggle={() => toggleSection('patient')}>
            {study ? <PatientInfo study={study} /> : <p className="dv-note">Loading…</p>}
          </SidebarSection>
          <SidebarSection id="dv-side-series" title="Series" count={seriesList.length} open={sections.series}
            onToggle={() => toggleSection('series')}>
            <div className="dv-series">
              {seriesList.map((series) => (
                <SeriesCard key={series.series_instance_uid} series={series}
                  overlayOf={targetOf(series.series_instance_uid) !== series.series_instance_uid
                    ? seriesList.find((s) => s.series_instance_uid === targetOf(series.series_instance_uid)) : null}
                  active={selected?.series_instance_uid === series.series_instance_uid}
                  onSelect={() => setChosen(series.series_instance_uid)} />
              ))}
            </div>
          </SidebarSection>
          <SidebarSection id="dv-side-metadata" title="Metadata" open={sections.metadata}
            onToggle={() => toggleSection('metadata')}>
            {study ? <StudyMetadata study={study} seriesList={seriesList} selected={selected} /> : <p className="dv-note">Loading…</p>}
          </SidebarSection>
        </aside>

        <main className="dv-main" aria-label="Image">
          {error ? (
            message(getErrorMessage(error, 'Could not load this DICOM study.'), 'error')
          ) : !study ? (
            loading && message('Loading study…')
          ) : seriesList.length === 0 ? (
            message('This study has no stored DICOM images.')
          ) : !selected ? (
            message('None of this study\'s series can be shown yet. Open the sidebar and choose a series to see why.')
          ) : comparing ? (
            <ComparisonView study={study} seriesList={seriesList} selectedUid={selected.series_instance_uid}
              toolbarStart={sidebarToggle} onExit={() => setComparing(false)} />
          ) : (
            <SeriesView key={selected.series_instance_uid} onCompare={() => setComparing(true)} series={selected} study={study} toolbarStart={sidebarToggle}
              segFiles={seriesList.filter((s) => s.source_series_uid === selected.series_instance_uid && s.instances?.length)
                .map((s) => ({ seriesUid: s.series_instance_uid, instanceId: s.instances[0].instance_id, label: seriesLabel(s) }))}
              preferredSeg={targetOf(chosen) === selected.series_instance_uid && targetOf(chosen) !== chosen ? chosen : null} />
          )}
        </main>
      </div>
    </div>
  )
}

/** A sidebar section with a chevron header that expands and collapses its body. */
function SidebarSection({ id, title, count = null, open, onToggle, children }) {
  return (
    <section className="dv-side">
      <button type="button" className="dv-side__head" aria-expanded={open} aria-controls={id} onClick={onToggle}>
        <ChevronIcon open={open} size={14} />
        <span className="dv-side__title">{title}</span>
        {count != null && <span className="dv-count">{count}</span>}
      </button>
      <div id={id} className="dv-side__body" hidden={!open}>{children}</div>
    </section>
  )
}

function PatientInfo({ study }) {
  const patient = study.patient
  if (!patient) return <p className="dv-note">This study is not linked to a patient.</p>
  return (
    <dl className="dv-meta">
      <div><dt>Name</dt><dd>{patient.full_name}</dd></div>
      <div><dt>MRN</dt><dd>{patient.mrn}</dd></div>
      {study.imaging_order && <div><dt>Imaging order</dt><dd>#{study.imaging_order}</dd></div>}
    </dl>
  )
}

/** The selected study's metadata (and the selected series'), from the study API. */
function StudyMetadata({ study, seriesList, selected }) {
  const date = dicomDate(study.study_date)
  const images = seriesList.reduce((sum, s) => sum + (s.image_count || 0), 0)
  const volume = selected?.volume
  return (
    <>
      <h4 className="dv-meta__group">Study</h4>
      <dl className="dv-meta">
        <div><dt>Description</dt><dd>{study.study_description || '—'}</dd></div>
        <div><dt>Study date</dt><dd>{date ? formatDate(date) : 'Unknown'}</dd></div>
        <div><dt>Modality</dt><dd>{study.modality || '—'}</dd></div>
        <div><dt>Series / images</dt><dd>{seriesList.length} / {images}</dd></div>
        {study.imaging_order && <div><dt>Imaging order</dt><dd>#{study.imaging_order}</dd></div>}
        {study.created_at && <div><dt>Uploaded</dt><dd>{formatDateTime(study.created_at)}</dd></div>}
        <div><dt>Study Instance UID</dt><dd className="dv-meta__uid">{study.study_instance_uid || '—'}</dd></div>
      </dl>
      {selected && (
        <>
          <h4 className="dv-meta__group">Selected series</h4>
          <dl className="dv-meta">
            <div><dt>Series</dt><dd>{seriesLabel(selected)}</dd></div>
            <div><dt>Modality</dt><dd>{selected.modality || '—'}</dd></div>
            <div><dt>Images</dt><dd>{selected.image_count}{selected.number_of_frames > 1 ? ` (${selected.number_of_frames} frames each)` : ''}</dd></div>
            {volume?.dimensions && <div><dt>Matrix</dt><dd>{volume.dimensions[0]} × {volume.dimensions[1]}</dd></div>}
            {volume?.pixel_spacing_mm && <div><dt>Pixel spacing</dt><dd>{volume.pixel_spacing_mm.join(' × ')} mm</dd></div>}
            {selected.slice_spacing_mm != null && <div><dt>Slice spacing</dt><dd>{selected.slice_spacing_mm} mm</dd></div>}
            <div><dt>Slice order</dt><dd>{ORDERING_LABELS[selected.ordering] || selected.ordering}</dd></div>
            <div><dt>Transfer syntax</dt><dd>{(selected.transfer_syntax_uids || [])
              .map((uid) => TRANSFER_SYNTAX_NAMES[uid] || uid).join(', ') || '—'}</dd></div>
            <div><dt>MPR / 3D</dt><dd>{volume?.eligible ? 'Available' : (volume?.reasons?.[0] || 'Not available')}</dd></div>
            <div><dt>Series Instance UID</dt><dd className="dv-meta__uid">{selected.series_instance_uid || '—'}</dd></div>
          </dl>
        </>
      )}
    </>
  )
}

const VIEW_MODES = [
  { key: 'stack', label: 'Stack', hint: 'One axial slice at a time' },
  { key: 'mpr', label: 'MPR', hint: 'Axial, sagittal and coronal, linked by crosshairs' },
  { key: 'vr', label: 'Volume rendering', hint: 'Axial, sagittal, coronal and 3D volume rendering' },
]

/**
 * Three viewing modes for one series: Stack (default; the original single-view viewer), MPR (three linked 2D views)
 * and Volume rendering (the three 2D views + 3D). MPR and Volume rendering need a series that can form a volume; for
 * other series only Stack is offered, with the reason. Remounted per series (key = series uid), so every series opens
 * in Stack mode.
 *
 * No reloading between modes: the Stack view stays mounted (hidden in the other modes), and the workstation is
 * mounted the first time MPR or Volume rendering is chosen and then kept, so its volume is built once per series.
 * `toolbarStart` (the sidebar toggle) is placed at the start of the viewer's tool bar.
 */
// `segFiles`: the stored DICOM SEG series of this series; `preferredSeg`: the one the user opened, shown first.
// `onCompare`: opens comparison mode (two series side by side).
function SeriesView({ series, study, toolbarStart, segFiles = [], preferredSeg = null, onCompare }) {
  const [mode, setMode] = useState('stack')
  const [workstationOpened, setWorkstationOpened] = useState(false)
  // The segmentation shown on this series (AI or a stored SEG file), on every mode; kept up to date while the AI runs.
  const ai = useAiSegmentation(study?.study_id, series.series_instance_uid, segFiles, preferredSeg)
  const [aiVisible, setAiVisible] = useState(true)
  const aiProps = { ai, aiVisible, onToggleAi: () => setAiVisible((v) => !v) }
  const usable = series.supported && displayInstances(series).length > 0
  const volume = mprStatus(series)
  if (!usable) {
    return (
      <>
        <div className="dv-toolbar">{toolbarStart}</div>
        <div className="dv-state dv-state--error" role="alert">
          <strong>{seriesLabel(series)}</strong>
          <span>{series.unsupported_reason || 'This series has no image file available.'}</span>
        </div>
      </>
    )
  }
  const current = viewModeFor(mode, series)
  const choose = (next) => {
    if (next !== 'stack') setWorkstationOpened(true)
    setMode(next)
  }
  return (
    <>
      <div className="dv-modebar" role="radiogroup" aria-label="Viewing mode">
        {VIEW_MODES.map((m) => {
          const disabled = m.key !== 'stack' && !volume.available
          return (
            <button key={m.key} type="button" role="radio" aria-checked={current === m.key}
              className={`dv-mode${current === m.key ? ' is-active' : ''}`} disabled={disabled}
              title={disabled ? volume.reason : m.hint} onClick={() => choose(m.key)}>{m.label}</button>
          )
        })}
        <button type="button" className="dv-mode" aria-pressed="false" onClick={onCompare}
          title="Compare side by side with another series or a prior study (e.g. CT vs MRI)">Compare</button>
        <span className="dv-modebar__note">
          {volume.available
            ? VIEW_MODES.find((m) => m.key === current).hint
            : `MPR and volume rendering unavailable: ${volume.reason}`}
        </span>
      </div>
      {series.warnings.length > 0 && (
        <ul className="dv-warnings" aria-label="Series warnings">
          {series.warnings.map((warning) => <li key={warning}>{warning}</li>)}
        </ul>
      )}
      <div className={`dv-modeview${current === 'stack' ? '' : ' is-hidden'}`}>
        <DicomStackViewport series={series} study={study} toolbarStart={current === 'stack' ? toolbarStart : null}
          active={current === 'stack'} {...aiProps} />
      </div>
      {volume.available && workstationOpened && (
        <div className={`dv-modeview${current === 'stack' ? ' is-hidden' : ''}`}>
          <DicomWorkstation series={series} study={study} show3d={current === 'vr'} active={current !== 'stack'}
            toolbarStart={current === 'stack' ? null : toolbarStart} {...aiProps} />
        </div>
      )}
    </>
  )
}

/** Series card with a real thumbnail: the existing server preview of the series' middle slice. */
// `overlayOf`: for a DICOM SEG, the CT series it segments (choosing the card opens that series with the overlay).
function SeriesCard({ series, overlayOf = null, active, onSelect }) {
  const instances = displayInstances(series)
  const usable = series.supported && instances.length > 0
  const middleId = usable ? instances[Math.floor(instances.length / 2)].instance_id : null
  const [thumb, setThumb] = useState('')

  useEffect(() => {
    if (!middleId) return undefined
    let alive = true
    let url = ''
    fetchDicomPreview(middleId)
      .then((blob) => {
        if (!alive) return
        url = URL.createObjectURL(blob)
        setThumb(url)
      })
      .catch(() => {}) // the card works without a thumbnail
    return () => {
      alive = false
      if (url) URL.revokeObjectURL(url)
    }
  }, [middleId])

  return (
    <button type="button" className={`dv-card${active ? ' is-active' : ''}${usable || overlayOf ? '' : ' is-unsupported'}`}
      aria-pressed={active} onClick={onSelect}
      title={overlayOf ? `AI segmentation: opens ${seriesLabel(overlayOf)} with the segmentation drawn over it`
        : usable ? ORDERING_LABELS[series.ordering] || '' : series.unsupported_reason}>
      <span className="dv-card__thumb">
        {thumb ? <img src={thumb} alt="" /> : <span className="dv-card__placeholder">{usable ? '…' : overlayOf ? 'AI' : 'N/A'}</span>}
        <span className="dv-card__badge">{series.modality || '?'}</span>
      </span>
      <span className="dv-card__text">
        <span className="dv-card__name">{seriesLabel(series)}</span>
        <span className="dv-card__meta">{series.image_count} image{series.image_count === 1 ? '' : 's'}
          {series.slice_spacing_mm != null && ` · ${series.slice_spacing_mm} mm`}</span>
        {overlayOf && <span className="dv-card__flag dv-card__flag--ok">Overlay on {seriesLabel(overlayOf)}</span>}
        {!usable && !overlayOf && <span className="dv-card__flag dv-card__flag--error">Not viewable</span>}
        {usable && mprStatus(series).available && <span className="dv-card__flag dv-card__flag--ok">MPR · 3D</span>}
        {usable && series.warnings.length > 0 && (
          <span className="dv-card__flag" title={series.warnings.join('\n')}>
            {series.warnings.length} warning{series.warnings.length === 1 ? '' : 's'}
          </span>
        )}
      </span>
    </button>
  )
}
