// Tabs at the top of the viewer's right panel: "Image" (window / level, enhancement, annotations…) and "AI"
// (segmentation overlay and lesion review). The hidden tab stays mounted, so its state and tools are kept.
import { useState } from 'react'

export default function PanelTabs({ image, ai }) {
  // ?panel=ai in the address (the AI panel's "Review in viewer") opens the AI tab first
  const [tab, setTab] = useState(() => (new URLSearchParams(window.location.search).get('panel') === 'ai' ? 'ai' : 'image'))
  const tabs = [{ key: 'image', label: 'Image', body: image }, { key: 'ai', label: 'AI', body: ai }]
  return (
    <>
      <div className="dv-tabs" role="tablist" aria-label="Side panel">
        {tabs.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={tab === t.key}
            className={`dv-tab${tab === t.key ? ' is-active' : ''}`} onClick={() => setTab(t.key)}>
            {t.label}
          </button>
        ))}
      </div>
      {tabs.map((t) => (
        <div key={t.key} role="tabpanel" hidden={tab !== t.key}>{t.body}</div>
      ))}
    </>
  )
}
