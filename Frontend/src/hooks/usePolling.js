import { useEffect } from 'react'

/**
 * Calls `callback` every `intervalMs` while `enabled` and the browser tab is visible
 * (a hidden tab is not polled; it refreshes as soon as it becomes visible again).
 */
export function usePolling(callback, intervalMs, enabled = true) {
  useEffect(() => {
    if (!enabled) return undefined
    const tick = () => {
      if (document.visibilityState === 'visible') callback()
    }
    const timer = setInterval(tick, intervalMs)
    const onVisible = () => document.visibilityState === 'visible' && callback()
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [callback, intervalMs, enabled])
}
