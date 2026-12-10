// Loading fallback and error boundary of the full-screen DICOM viewer route. They render outside the app shell and
// before (or without) the viewer's own stylesheet, so their small dark styling is inline.
import { Component } from 'react'

const screen = {
  position: 'fixed', inset: 0, zIndex: 50, display: 'flex', flexDirection: 'column', alignItems: 'center',
  justifyContent: 'center', gap: 16, padding: 24, background: '#050615', color: '#e1e1e1',
  font: '14px Inter, system-ui, sans-serif', textAlign: 'center',
}
const button = {
  padding: '8px 14px', borderRadius: 6, border: '1px solid #2a3561', background: '#0b1f54', color: '#e1e1e1',
  font: 'inherit', cursor: 'pointer',
}

export function ViewerLoading() {
  return <div style={screen} role="status">Loading the DICOM viewer…</div>
}

export default class ViewerErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, info) {
    console.error('DICOM viewer failed', error, info?.componentStack)
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children
    return (
      <div style={screen} role="alert">
        <p style={{ margin: 0, color: '#ffb4b4' }}>The DICOM viewer could not be opened: {error?.message || String(error)}</p>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" style={button} onClick={() => window.location.reload()}>Retry</button>
          <button type="button" style={button} onClick={() => window.history.back()}>Back to LiverLink</button>
        </div>
      </div>
    )
  }
}
