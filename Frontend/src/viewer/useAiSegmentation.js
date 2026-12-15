// The segmentations of one CT series for the viewer overlay, and the one shown:
// - the latest completed AI analysis of the series;
// - the DICOM SEG files stored in the study that segment this series (e.g. the expert segmentation of a dataset).
//   A stored copy of an AI result is left out (the AI analysis already offers it).
// While an AI analysis of the series is queued or running, the study is checked again every POLL_MS, so a result
// that finishes while the viewer is open appears on the images by itself.
import { useEffect, useState } from 'react'
import { getStudyAnalyses } from '../api/ai'
import { getErrorMessage } from '../api/auth'
import { loadSegmentation } from './aiOverlay'

const POLL_MS = 15000

const fileKey = (seriesUid) => `file-${seriesUid}`

/**
 * `segFiles`: [{ seriesUid, instanceId, label }], the stored SEG series of this CT series.
 * `preferredSeriesUid`: a SEG series to show first (the user opened it from the series list), or null.
 *
 * Returns { sources: [{ key, kind: 'ai' | 'file', id, label, analysis? }], source (the shown one), choose(key),
 *   state: 'none' | 'loading' | 'ready' | 'error', labelmap (see loadSegmentation), error, running,
 *   reload() (check the analyses again) }.
 */
export function useAiSegmentation(studyId, seriesUid, segFiles = [], preferredSeriesUid = null) {
  const [found, setFound] = useState({ analysis: null, aiSeriesUids: [], running: false, error: '' })
  const [chosen, setChosen] = useState(preferredSeriesUid ? fileKey(preferredSeriesUid) : null)
  const [loaded, setLoaded] = useState({ key: null, labelmap: null, error: '' })
  const [version, setVersion] = useState(0) // bumped by reload(), e.g. after the review was saved in the viewer

  // Another SEG series opened from the series list: show it.
  const [preferred, setPreferred] = useState(preferredSeriesUid)
  if (preferred !== preferredSeriesUid) {
    setPreferred(preferredSeriesUid)
    if (preferredSeriesUid) setChosen(fileKey(preferredSeriesUid))
  }

  // Which AI analysis to offer (and whether one is still running): checked now, then while one runs.
  useEffect(() => {
    if (!studyId || !seriesUid) return undefined
    let active = true
    let timer = null
    const check = () => getStudyAnalyses(studyId)
      .then(({ analyses }) => {
        if (!active) return
        const ofSeries = analyses.filter((a) => a.series_instance_uid === seriesUid) // newest first
        const analysis = ofSeries.find((a) => a.status === 'completed' && a.segmentation_url) || null
        const running = ofSeries.some((a) => a.status === 'queued' || a.status === 'running')
        const aiSeriesUids = analyses.map((a) => a.seg_series_uid).filter(Boolean)
        setFound((previous) => (previous.analysis?.analysis_id === analysis?.analysis_id
          && previous.analysis?.review_status === analysis?.review_status
          && previous.analysis?.reviewed_at === analysis?.reviewed_at && previous.running === running
          && previous.aiSeriesUids.join() === aiSeriesUids.join() && !previous.error
          ? previous : { analysis, aiSeriesUids, running, error: '' }))
        if (running) timer = setTimeout(check, POLL_MS)
      })
      .catch((error) => {
        if (active) setFound({ analysis: null, aiSeriesUids: [], running: false, error: getErrorMessage(error, 'Could not load the AI analyses.') })
      })
    check()
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [studyId, seriesUid, version])

  const sources = []
  if (found.analysis) {
    const a = found.analysis
    sources.push({ key: `ai-${a.analysis_id}`, kind: 'ai', id: a.analysis_id, analysis: a,
      label: `AI analysis #${a.analysis_id} (review: ${a.review_status})` })
  }
  segFiles.filter((f) => !found.aiSeriesUids.includes(f.seriesUid))
    .forEach((f) => sources.push({ key: fileKey(f.seriesUid), kind: 'file', id: f.instanceId, label: f.label }))
  const source = sources.find((s) => s.key === chosen)
    // a stored copy of the AI result, opened from the series list: show the AI analysis
    || (chosen?.startsWith('file-') && found.aiSeriesUids.includes(chosen.slice(5)) && sources.find((s) => s.kind === 'ai'))
    || sources[0] || null

  // The shown segmentation, loaded when it changes.
  const key = source?.key ?? null
  const kind = source?.kind
  const id = source?.id
  useEffect(() => {
    if (!key) return undefined
    let active = true
    loadSegmentation({ kind, id })
      .then((labelmap) => active && setLoaded({ key, labelmap, error: '' }))
      .catch((error) => active && setLoaded({ key, labelmap: null,
        error: getErrorMessage(error, 'The segmentation could not be loaded.') }))
    return () => { active = false }
  }, [key, kind, id])

  const reload = () => setVersion((v) => v + 1)
  const base = { sources, source, choose: setChosen, reload, running: found.running, labelmap: null, error: '' }
  if (!source) return found.error ? { ...base, state: 'error', error: found.error } : { ...base, state: 'none' }
  if (loaded.key !== key) return { ...base, state: 'loading' }
  if (loaded.error) return { ...base, state: 'error', error: loaded.error }
  return { ...base, state: 'ready', labelmap: loaded.labelmap }
}
