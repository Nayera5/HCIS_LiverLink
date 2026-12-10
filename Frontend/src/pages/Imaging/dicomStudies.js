// Summaries of DICOM studies for the study list (Patient and Imaging Order pages). No React, so node --test can run it.
import { dicomDate } from '../../viewer/stack.js'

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
