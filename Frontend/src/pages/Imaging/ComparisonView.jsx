// Comparison mode of the DICOM viewer: two series side by side, for historical comparison (this scan against a prior
// scan of the same patient) or multi-modality comparison (e.g. CT against MRI, or two phases of one study).
//
// Each pane picks a study of the patient (GET /radiology/patients/<id>/dicom-studies/, newest first) and one of its
// series (GET /radiology/dicom-studies/<id>/), and shows it in a compact stack viewer with its own tools. The left
// pane opens on the series chosen in the sidebar; the right pane on the patient's most recent other study (or, with
// none, another series of the same study). "Link scrolling" moves both panes by the same number of slices; it does
// not match anatomical positions, since different studies rarely share a frame of reference.
import { useEffect, useRef, useState } from 'react'
import { getErrorMessage } from '../../api/auth'
import { getDicomStudy, listDicomStudies } from '../../api/imaging'
import { seriesLabel } from '../../viewer/stack'
import DicomStackViewport from './DicomStackViewport'
import {
  comparableSeries, comparisonStudyLabel, defaultComparisonSeries, defaultComparisonStudyId, sortStudiesNewestFirst,
} from './dicomStudies'

const SIDES = ['left', 'right']

/**
 * `study` and `seriesList`: the study open in the viewer (GET /dicom-studies/<id>/); `selectedUid`: the series chosen
 * in the sidebar (shown in the left pane); `toolbarStart`: the sidebar toggle; `onExit`: back to the single view.
 */
export default function ComparisonView({ study, seriesList, selectedUid, toolbarStart, onExit }) {
  const currentId = study.study_id
  const patientId = study.patient?.id
  // The patient's studies (rows of the study list), newest first; null while loading.
  const [studies, setStudies] = useState(patientId == null ? [] : null)
  const [listError, setListError] = useState('')
  // Study details by id ({ study, series } or { error }); the open study is already known.
  const [details, setDetails] = useState(() => ({ [currentId]: { study, series: seriesList } }))
  // What each pane shows: a study id and a series uid (null = that study's default series).
  const [panes, setPanes] = useState({
    left: { studyId: currentId, seriesUid: selectedUid },
    right: { studyId: patientId == null ? currentId : null, seriesUid: null },
  })
  const [linked, setLinked] = useState(false)
  const [requests, setRequests] = useState({ left: null, right: null })
  const requestId = useRef(0)

  // A series chosen in the sidebar while comparing opens in the left pane.
  const [sidebarUid, setSidebarUid] = useState(selectedUid)
  if (sidebarUid !== selectedUid) {
    setSidebarUid(selectedUid)
    setPanes((p) => ({ ...p, left: { studyId: currentId, seriesUid: selectedUid } }))
  }

  // --- The patient's studies; the right pane then opens on the most recent other one.
  useEffect(() => {
    if (patientId == null) return undefined
    let active = true
    listDicomStudies(patientId)
      .then((rows) => {
        if (!active) return
        const sorted = sortStudiesNewestFirst(rows)
        setStudies(sorted)
        setPanes((p) => (p.right.studyId != null ? p
          : { ...p, right: { studyId: defaultComparisonStudyId(sorted, currentId), seriesUid: null } }))
      })
      .catch((err) => {
        if (!active) return
        setListError(getErrorMessage(err, 'Could not load the patient\'s other studies.'))
        setStudies([])
        setPanes((p) => (p.right.studyId != null ? p : { ...p, right: { studyId: currentId, seriesUid: null } }))
      })
    return () => { active = false }
  }, [patientId, currentId])

  // --- Load the details (series) of each study shown, once.
  const wanted = SIDES.map((side) => panes[side].studyId).filter((id) => id != null && !details[id])
  const wantedKey = [...new Set(wanted)].join(',')
  useEffect(() => {
    if (!wantedKey) return undefined
    let active = true
    wantedKey.split(',').map(Number).forEach((id) => {
      getDicomStudy(id)
        .then((data) => active && setDetails((d) => ({ ...d, [id]: { study: data.study, series: data.series || [] } })))
        .catch((err) => active && setDetails((d) => ({
          ...d, [id]: { error: getErrorMessage(err, 'Could not load this DICOM study.') },
        })))
    })
    return () => { active = false }
  }, [wantedKey])

  // The series each pane shows; the right pane avoids the left one's series when both show the same study.
  const resolve = (side, avoidUid) => {
    const pane = panes[side]
    const list = details[pane.studyId]?.series
    if (!list) return null
    return comparableSeries(list).find((s) => s.series_instance_uid === pane.seriesUid)
      || defaultComparisonSeries(list, avoidUid)
  }
  const shown = { left: resolve('left', null) }
  shown.right = resolve('right', panes.right.studyId === panes.left.studyId ? shown.left?.series_instance_uid : null)

  const choose = (side, change) => setPanes((p) => ({ ...p, [side]: { ...p[side], ...change } }))
  // Linked scrolling: a slice change in one pane asks the other to move by the same number of slices.
  const onSliceChange = (side) => (delta) => {
    if (!linked) return
    const other = side === 'left' ? 'right' : 'left'
    requestId.current += 1
    setRequests((r) => ({ ...r, [other]: { id: requestId.current, delta } }))
  }

  // The open study is always offered, even when it is not in the patient's list (e.g. not linked to a patient).
  const options = studies?.some((s) => s.study_id === currentId) ? studies : [study, ...(studies || [])]
  const noOtherStudy = studies != null && !options.some((s) => s.study_id !== currentId)

  return (
    <>
      <div className="dv-modebar">
        {toolbarStart}
        <button type="button" className="dv-mode is-active" aria-pressed="true" onClick={onExit}
          title="Back to the single view (Stack, MPR, Volume rendering)">Compare</button>
        <label className="dv-check dv-compare__link" title="Move both panes by the same number of slices">
          <input type="checkbox" checked={linked} onChange={(event) => setLinked(event.target.checked)} />
          Link scrolling
        </label>
        <span className="dv-modebar__note">
          {noOtherStudy
            ? 'This patient has no other DICOM study: compare two series of this study.'
            : 'Choose a study and a series for each side.'}
        </span>
      </div>
      {listError && <div className="dv-compare__error" role="alert">{listError}</div>}
      <div className="dv-compare">
        {SIDES.map((side) => {
          const pane = panes[side]
          const detail = details[pane.studyId]
          const series = shown[side]
          const choices = detail?.series ? comparableSeries(detail.series) : []
          return (
            <section key={side} className="dv-compare__pane" aria-label={`${side === 'left' ? 'Left' : 'Right'} image`}>
              <div className="dv-compare__head">
                <label className="dv-field">
                  <span>Study</span>
                  <select value={pane.studyId ?? ''} disabled={pane.studyId == null}
                    onChange={(event) => choose(side, { studyId: Number(event.target.value), seriesUid: null })}>
                    {pane.studyId == null && <option value="">Loading studies…</option>}
                    {options.map((s) => (
                      <option key={s.study_id} value={s.study_id}>
                        {comparisonStudyLabel(s)}{s.study_id === currentId ? ' (current)' : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="dv-field">
                  <span>Series</span>
                  <select value={series?.series_instance_uid ?? ''} disabled={!choices.length}
                    onChange={(event) => choose(side, { seriesUid: event.target.value })}>
                    {!choices.length && <option value="">{detail?.series ? 'No viewable series' : 'Loading…'}</option>}
                    {choices.map((s) => (
                      <option key={s.series_instance_uid} value={s.series_instance_uid}>
                        {seriesLabel(s)}{s.modality ? ` · ${s.modality}` : ''}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              {detail?.error ? (
                <div className="dv-state dv-state--error" role="alert">{detail.error}</div>
              ) : !detail?.series ? (
                <div className="dv-state" role="status">Loading study…</div>
              ) : !series ? (
                <div className="dv-state" role="status">This study has no series that can be shown.</div>
              ) : (
                <DicomStackViewport key={`${pane.studyId}-${series.series_instance_uid}`} series={series}
                  study={detail.study} compact onSliceChange={onSliceChange(side)} scrollRequest={requests[side]} />
              )}
            </section>
          )
        })}
      </div>
    </>
  )
}
