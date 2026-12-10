// Pure helpers for the stack viewer (no Cornerstone import, so they can be unit-tested with node --test).

/**
 * The slices of one series as the viewer shows them. The backend returns them in spatial order,
 * ascending along the slice normal. For an axial series (normal mostly along +z, feet to head) the
 * viewer shows them cranial first (head to feet), the usual radiology reading direction. Other
 * orderings (InstanceNumber or upload-order fallbacks, sagittal, coronal) are shown as returned.
 * Slices whose file is missing from storage are left out.
 */
export function displayInstances(series) {
  const available = (series?.instances || []).filter((item) => item.file_available !== false)
  return isCranialFirstReversal(series) ? [...available].reverse() : available
}

export function isCranialFirstReversal(series) {
  const normal = series?.slice_normal
  if (series?.ordering !== 'geometry' || !Array.isArray(normal) || normal.length !== 3) return false
  const [x, y, z] = normal.map(Math.abs)
  return z > x && z > y && normal[2] > 0
}

/**
 * MPR: the slices of ONE series for its volume, in the backend's spatial order (ascending along the slice normal).
 * Cornerstone3D keeps this order for file-based (WADO-URI) images, so it must not be the display order or mixed
 * with another series. Slices whose file is missing are left out (the backend then marks the series ineligible).
 */
export function volumeInstances(series) {
  return (series?.instances || []).filter((item) => item.file_available !== false)
}

/** One volume per SeriesInstanceUID: series that share positions (e.g. two reconstructions) never merge. */
export function volumeIdFor(series) {
  return `cornerstoneStreamingImageVolume:liverlink-${series.series_instance_uid}`
}

/** { available, reason } of MPR for a series, from the backend's volume eligibility. */
export function mprStatus(series) {
  const volume = series?.volume
  if (!volume) return { available: false, reason: 'The server did not report whether this series can be shown in MPR.' }
  if (volume.eligible && volumeInstances(series).length > 0) return { available: true, reason: '' }
  return { available: false, reason: volume.reasons?.[0] || 'This series cannot be shown as a volume.' }
}

/**
 * The series the viewer opens first: a series that can be shown as a volume (four-view workstation) before one that
 * can only be shown slice by slice; then the one with the most images. Null when none can be shown.
 */
export function defaultSeries(seriesList = []) {
  const rank = (s) => [mprStatus(s).available ? 1 : 0, s.image_count || 0]
  return seriesList
    .filter((s) => s.supported && displayInstances(s).length > 0)
    .reduce((best, s) => {
      if (!best) return s
      const [a, b] = [rank(s), rank(best)]
      return a[0] > b[0] || (a[0] === b[0] && a[1] > b[1]) ? s : best
    }, null)
}

/**
 * True when the series was acquired axially (slice normal mostly along z): the workstation's axial view then shows
 * the stored slices themselves, so the server-side enhancement of a stored slice can be offered for it.
 */
export function isAxialAcquisition(series) {
  const normal = series?.slice_normal
  if (!Array.isArray(normal) || normal.length !== 3) return false
  const [x, y, z] = normal.map(Math.abs)
  return z > x && z > y
}

/**
 * The stored instance shown at `index` of a volume whose image ids are `volumeImageIds`, or null.
 * `imageIdOf(instance)` gives an instance's image id (the volume keeps its own order of the same ids).
 */
export function instanceAtVolumeIndex(series, volumeImageIds, index, imageIdOf) {
  const imageId = volumeImageIds?.[index]
  if (!imageId) return null
  return volumeInstances(series).find((item) => imageIdOf(item) === imageId) || null
}

/**
 * The viewing mode actually shown: 'stack' (default), 'mpr' or 'vr'. MPR and volume rendering need a series that can
 * form a volume; for any other series (or an unknown mode) the Stack view is shown.
 */
export function viewModeFor(requested, series) {
  if (requested === 'mpr' || requested === 'vr') return mprStatus(series).available ? requested : 'stack'
  return 'stack'
}

/** Splitter position as a fraction of the grid, kept away from the edges so no panel disappears. */
export function clampSplit(fraction, min = 0.2, max = 0.8) {
  if (!Number.isFinite(fraction)) return 0.5
  return Math.min(max, Math.max(min, fraction))
}

/** Cornerstone VOI range <-> window width / level (centre), in modality units (HU for CT). */
export function windowFromVoi(voiRange) {
  if (!voiRange) return null
  return { width: voiRange.upper - voiRange.lower, center: (voiRange.upper + voiRange.lower) / 2 }
}

export function voiFromWindow({ center, width }) {
  const half = Math.max(1, width) / 2
  return { lower: center - half, upper: center + half }
}

/** "Series 4 · LIVER 3 PHASE" style label. */
export function seriesLabel(series) {
  const parts = []
  if (series.series_number != null) parts.push(`Series ${series.series_number}`)
  if (series.series_description) parts.push(series.series_description)
  if (!parts.length) parts.push(`Series …${(series.series_instance_uid || '').slice(-8) || '?'}`)
  return parts.join(' · ')
}

export const ORDERING_LABELS = {
  geometry: 'Ordered by slice position',
  instance_number: 'Ordered by image number',
  upload_order: 'Ordered by upload',
}

/** "19990202" -> "1999-02-02" (DICOM DA), anything else unchanged. */
export function dicomDate(value) {
  return /^\d{8}$/.test(value || '') ? `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)}` : value || ''
}
