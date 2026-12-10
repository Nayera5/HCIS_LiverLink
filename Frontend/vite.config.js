import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // DICOM viewer (Cornerstone3D): the image loader runs its decoder in an ES-module web worker and
  // must not be pre-bundled, so in dev its own imports are served as-is. Pre-bundle the ones that need it:
  // - CommonJS/UMD files it imports with a default import (dicom-parser, loglevel via @dcmjs-org/core,
  //   and the WASM codec wrappers), which the browser cannot import natively;
  // - @cornerstonejs/metadata and utils, so the loader and the pre-bundled core/tools share one copy.
  optimizeDeps: {
    exclude: ['@cornerstonejs/dicom-image-loader'],
    include: [
      'dicom-parser',
      'loglevel',
      '@cornerstonejs/metadata',
      '@cornerstonejs/utils',
      '@cornerstonejs/codec-libjpeg-turbo-8bit/decodewasmjs',
      '@cornerstonejs/codec-charls/decodewasmjs',
      '@cornerstonejs/codec-openjpeg/decodewasmjs',
      '@cornerstonejs/codec-openjph/wasmjs',
    ],
  },
  worker: {
    format: 'es',
  },
  resolve: {
    alias: [
      // vtk.js (used by Cornerstone3D) pins xmlbuilder2 4.0.3, which no longer declares its browser build
      // (3.x had "browser": "./lib/xmlbuilder2.min.js"). Its default Node build extends Node's
      // events.EventEmitter, which does not exist in the browser ("Class extends value undefined").
      // Point the bare import back to the package's own self-contained browser build.
      { find: /^xmlbuilder2$/, replacement: 'xmlbuilder2/lib/xmlbuilder2.min.js' },
    ],
  },
})
