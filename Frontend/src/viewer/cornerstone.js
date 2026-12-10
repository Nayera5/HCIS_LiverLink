// Cornerstone3D setup for the DICOM viewer: initialised once per page load, shared by every viewer mount.
//
// Images are original DICOM files served by Django (GET /api/radiology/dicom-instances/<id>/download/), loaded
// with the WADO-URI loader ("wadouri:<absolute url>"). The loader sends its own XHRs, so the JWT is added in
// `beforeSend`, which the loader awaits: the token is refreshed first when it is about to expire.
import { cache, init as coreInit } from '@cornerstonejs/core'
import { init as dicomImageLoaderInit } from '@cornerstonejs/dicom-image-loader'
import {
  CrosshairsTool, PanTool, StackScrollTool, TrackballRotateTool, WindowLevelTool, ZoomTool, addTool, init as toolsInit,
} from '@cornerstonejs/tools'
import { ANNOTATION_TOOL_CLASSES } from './annotations'
import { getFreshAccessToken } from '../api/http'
import { SESSION_ENDED_EVENT } from '../auth/sessionEvents'
import { backendUrl } from '../api/imaging'

let ready = null

if (typeof window !== 'undefined') {
  window.addEventListener(SESSION_ENDED_EVENT, () => cache.purgeCache())
}

/** Resolves when Cornerstone, the DICOM image loader and the tools are ready. Safe to call many times. */
export function initCornerstone() {
  if (!ready) {
    ready = (async () => {
      await coreInit()
      dicomImageLoaderInit({
        maxWebWorkers: Math.max(1, Math.min(4, Math.floor((navigator.hardwareConcurrency || 2) / 2))),
        beforeSend: async () => ({ Authorization: `Bearer ${await getFreshAccessToken()}` }),
      })
      await toolsInit()
      ;[StackScrollTool, PanTool, ZoomTool, WindowLevelTool, CrosshairsTool, TrackballRotateTool, ...ANNOTATION_TOOL_CLASSES]
        .forEach((tool) => addTool(tool))
    })().catch((error) => {
      ready = null // let a later mount try again
      throw error
    })
  }
  return ready
}

/** Cornerstone image id of a stored DICOM instance (the backend's `file_url`). */
export function imageIdFor(fileUrl) {
  return `wadouri:${backendUrl(fileUrl)}`
}
