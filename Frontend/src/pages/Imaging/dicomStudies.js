// Summaries of DICOM studies for the study list (Patient and Imaging Order pages). No React, so node --test can run it.
import { defaultSeries, dicomDate, displayInstances } from '../../viewer/stack.js'

/** Series and image counts of a study row from GET /radiology/patients/<id>/dicom-studies/. */
export function studySummary(study) {
  const instances = study?.instances || []
  const series = new Set(instances.map((item) => item.series_instance_uid || ''))
  return { seriesCount: instances.length ? series.size : 0, imageCount: instances.length }
}

export function studyTitle(study) {
  return study?.study_description || 'DICOM study'
}

/** "1999-02-02" from the DICOM date "19990202", or '' when unknown. */
export function studyIsoDate(study) {
  const value = dicomDate(study?.study_date)
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : ''
}

export function viewerPath(studyId) {
  return `/imaging/studies/${studyId}/viewer`
}

export function plural(count, word, pluralWord = `${word}s`) {
  return `${count} ${count === 1 ? word : pluralWord}`
}

// --- Comparison mode (two series side by side in the DICOM viewer).

/** A patient's studies for the comparison picker: newest first (study date, then upload time). */
export function sortStudiesNewestFirst(studies = []) {
  const key = (study) => `${studyIsoDate(study) || '0000-00-00'} ${study?.created_at || ''}`
  return [...studies].sort((a, b) => key(b).localeCompare(key(a)))
}

/** The study opened next to the current one: the most recent other study, else the current study itself. */
export function defaultComparisonStudyId(studies = [], currentStudyId) {
  const other = sortStudiesNewestFirst(studies).find((study) => study.study_id !== currentStudyId)
  return other ? other.study_id : currentStudyId
}

/** Series that can be shown in a comparison pane: viewable images, not a DICOM SEG (AI segmentation). */
export function comparableSeries(seriesList = []) {
  return seriesList.filter((series) => series.supported && displayInstances(series).length > 0
    && !series.source_series_uid && series.modality !== 'SEG')
}

/** The series a pane opens: the study's default series, but not `avoidUid` (the other pane's) when another exists. */
export function defaultComparisonSeries(seriesList = [], avoidUid = null) {
  const list = comparableSeries(seriesList)
  const others = list.filter((series) => series.series_instance_uid !== avoidUid)
  return defaultSeries(others.length ? others : list)
}

/** "2024-03-01 · CT · Liver triphasic" option label of a study. */
export function comparisonStudyLabel(study) {
  return [studyIsoDate(study) || 'No date', study?.modality, studyTitle(study)].filter(Boolean).join(' · ')
}
