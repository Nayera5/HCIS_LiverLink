// Stroke icons for the DICOM viewer toolbar (24×24 grid, currentColor).
const Svg = ({ size = 18, children, ...rest }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" {...rest}>
    {children}
  </svg>
)

export const BackIcon = (p) => <Svg {...p}><path d="M15 18l-6-6 6-6" /></Svg>
export const WindowLevelIcon = (p) => (
  <Svg {...p}><circle cx="12" cy="12" r="8.5" /><path d="M12 3.5v17" /><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor" stroke="none" /></Svg>
)
export const PanIcon = (p) => (
  <Svg {...p}><path d="M12 3v18M3 12h18M12 3l-2.5 2.5M12 3l2.5 2.5M12 21l-2.5-2.5M12 21l2.5-2.5M3 12l2.5-2.5M3 12l2.5 2.5M21 12l-2.5-2.5M21 12l-2.5 2.5" /></Svg>
)
export const ZoomIcon = (p) => <Svg {...p}><circle cx="11" cy="11" r="6.5" /><path d="M20 20l-4.4-4.4" /></Svg>
export const ZoomInIcon = (p) => <Svg {...p}><circle cx="11" cy="11" r="6.5" /><path d="M20 20l-4.4-4.4M11 8v6M8 11h6" /></Svg>
export const ZoomOutIcon = (p) => <Svg {...p}><circle cx="11" cy="11" r="6.5" /><path d="M20 20l-4.4-4.4M8 11h6" /></Svg>
export const RotateLeftIcon = (p) => <Svg {...p}><path d="M4 4v5h5" /><path d="M4.6 9A8 8 0 1 1 6 17.7" /></Svg>
export const RotateRightIcon = (p) => <Svg {...p}><path d="M20 4v5h-5" /><path d="M19.4 9A8 8 0 1 0 18 17.7" /></Svg>
export const InvertIcon = (p) => (
  <Svg {...p}><rect x="4" y="4" width="16" height="16" rx="2" /><path d="M4 20L20 4v14a2 2 0 0 1-2 2z" fill="currentColor" stroke="none" /></Svg>
)
export const ResetIcon = (p) => <Svg {...p}><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5" /></Svg>
export const PrevIcon = (p) => <Svg {...p}><path d="M15 18l-6-6 6-6" /></Svg>
export const NextIcon = (p) => <Svg {...p}><path d="M9 18l6-6-6-6" /></Svg>
export const FirstIcon = (p) => <Svg {...p}><path d="M17 18l-6-6 6-6M7 6v12" /></Svg>
export const LastIcon = (p) => <Svg {...p}><path d="M7 18l6-6-6-6M17 6v12" /></Svg>
export const ChevronIcon = ({ open = false, ...p }) => (
  <Svg {...p} style={{ transform: open ? 'rotate(90deg)' : 'none', transition: 'transform 120ms ease' }}>
    <path d="M9 6l6 6-6 6" />
  </Svg>
)
export const SidebarIcon = (p) => <Svg {...p}><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" /></Svg>
export const LayersIcon =(p) => <Svg {...p}><path d="M12 3l9 5-9 5-9-5z" /><path d="M3 13l9 5 9-5" /></Svg>
export const SlidersIcon = (p) => (
  <Svg {...p}><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0" /><circle cx="16" cy="6" r="2" /><circle cx="10" cy="12" r="2" /><circle cx="18" cy="18" r="2" /></Svg>
)
