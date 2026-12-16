// The segmentations of one CT series for the viewer overlay, and the one shown:
// - the latest completed AI analysis of the series;
// - the DICOM SEG files stored in the study that segment this series (e.g. the expert segmentation of a dataset).
//   A stored copy of an AI result is left out (the AI analysis already offers it).
// While an AI analysis of the series is queued or running, the study is checked again every POLL_MS, so a result
// that finishes while the viewer is open appears on the images by itself.
// The radiologist can also start a run (run()) from the viewer; the new run is then followed the same way.
import { useEffect, useState } from 'react'
import { addSegmentMasks, getStudyAnalyses, refreshAnalysis, runAnalysis } from '../api/ai'
import { getErrorMessage } from '../api/auth'
import { loadSegmentation } from './aiOverlay'

const POLL_MS = 15000
const NONE_HIDDEN = new Set()

const fileKey = (seriesUid) => `file-${seriesUid}`

/**
 * `segFiles`: [{ seriesUid, instanceId, label }], the stored SEG series of this CT series.
 * `preferredSeriesUid`: a SEG series to show first (the user opened it from the series list), or null.
 *
 * Returns { sources: [{ key, kind: 'ai' | 'file', id, label, analysis? }], source (the shown one), choose(key),
 *   state: 'none' | 'loading' | 'ready' | 'error', labelmap (see loadSegmentation), error, running,
 *   latest (the newest AI analysis of this series, any status, or null), reload() (check the analyses again),
 *   run() (start an AI analysis of this series), refresh() (ask the AI service again about a queued / running run),
 *   hidden (Set of segment values not drawn), setVisible(values, visible),
 *   addMasks() (add the Couinaud segment masks to the shown AI analysis; the overlay reloads when they are ready) }.
 * run() and refresh() return a promise that rejects with the server's error.
 */
export function useAiSegmentation(studyId, seriesUid, segFiles = [], preferredSeriesUid = null) {
  const [found, setFound] = useState({ analysis: null, latest: null, aiSeriesUids: [], running: false, error: '' })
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
        const latest = ofSeries[0] || null
        const running = ofSeries.some((a) => a.status === 'queued' || a.status === 'running')
        const masking = ofSeries.some((a) => ['queued', 'running'].includes(a.segment_masks?.status))
        const aiSeriesUids = analyses.map((a) => a.seg_series_uid).filter(Boolean)
        setFound((previous) => (previous.analysis?.analysis_id === analysis?.analysis_id
          && previous.analysis?.review_status === analysis?.review_status
          && previous.analysis?.reviewed_at === analysis?.reviewed_at
          && previous.analysis?.confirmed_liver_volume_ml === analysis?.confirmed_liver_volume_ml
          && previous.analysis?.seg_series_uid === analysis?.seg_series_uid
          && previous.analysis?.segment_masks?.status === analysis?.segment_masks?.status
          && previous.latest?.analysis_id === latest?.analysis_id && previous.latest?.status === latest?.status
          && previous.running === running
          && previous.aiSeriesUids.join() === aiSeriesUids.join() && !previous.error
          ? previous : { analysis, latest, aiSeriesUids, running, error: '' }))
        if (running || masking) timer = setTimeout(check, POLL_MS)
      })
      .catch((error) => {
        if (active) setFound({ analysis: null, latest: null, aiSeriesUids: [], running: false, error: getErrorMessage(error, 'Could not load the AI analyses.') })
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
    sources.push({ key: `ai-${a.analysis_id}`, kind: 'ai', id: a.analysis_id, analysis: a, rev: a.seg_series_uid,
      label: `AI analysis #${a.analysis_id} (review: ${a.review_status})` })
  }
  segFiles.filter((f) => !found.aiSeriesUids.includes(f.seriesUid))
    .forEach((f) => sources.push({ key: fileKey(f.seriesUid), kind: 'file', id: f.instanceId, label: f.label }))
  const source = sources.find((s) => s.key === chosen)
    // a stored copy of the AI result, opened from the series list: show the AI analysis
    || (chosen?.startsWith('file-') && found.aiSeriesUids.includes(chosen.slice(5)) && sources.find((s) => s.kind === 'ai'))
    || sources[0] || null

  // The shown segmentation, loaded when it changes (also when its file was replaced, e.g. segment masks added).
  const key = source?.key ?? null
  const kind = source?.kind
  const id = source?.id
  const loadKey = key && `${key}|${source?.rev || ''}`
  useEffect(() => {
    if (!loadKey) return undefined
    let active = true
    loadSegmentation({ kind, id })
      .then((labelmap) => active && setLoaded({ key: loadKey, labelmap, error: '' }))
      .catch((error) => active && setLoaded({ key: loadKey, labelmap: null,
        error: getErrorMessage(error, 'The segmentation could not be loaded.') }))
    return () => { active = false }
  }, [loadKey, kind, id])

  // Segments the user hid (legend check boxes); all are shown again when another segmentation is shown.
  const [hiddenOf, setHiddenOf] = useState({ key: null, values: NONE_HIDDEN })
  const hidden = hiddenOf.key === key ? hiddenOf.values : NONE_HIDDEN
  const setVisible = (values, visible) => setHiddenOf((current) => {
    const next = new Set(current.key === key ? current.values : [])
    values.forEach((value) => (visible ? next.delete(value) : next.add(value)))
    return { key, values: next }
  })

  const reload = () => setVersion((v) => v + 1)
  // A new run becomes the shown segmentation when it finishes (the newest completed analysis is offered first).
  const run = () => runAnalysis(studyId, seriesUid).then((analysis) => {
    setChosen(null)
    reload()
    return analysis
  })
  const addMasks = () => (source?.kind === 'ai' ? addSegmentMasks(source.id).then(reload) : Promise.resolve())
  const refresh = () => (found.latest ? refreshAnalysis(found.latest.analysis_id).finally(reload) : Promise.resolve())
  const base = {
    sources, source, choose: setChosen, reload, run, refresh, latest: found.latest, running: found.running,
    hidden, setVisible, addMasks, labelmap: null, error: '',
  }
  if (!source) return found.error ? { ...base, state: 'error', error: found.error } : { ...base, state: 'none' }
  // While a replaced file loads, the previous one stays on screen.
  if (loaded.key !== loadKey) {
    return loaded.key?.startsWith(`${key}|`) && loaded.labelmap
      ? { ...base, state: 'ready', labelmap: loaded.labelmap } : { ...base, state: 'loading' }
  }
  if (loaded.error) return { ...base, state: 'error', error: loaded.error }
  return { ...base, state: 'ready', labelmap: loaded.labelmap }
}
