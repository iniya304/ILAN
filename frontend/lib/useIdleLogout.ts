// Client-side inactivity timeout. Supabase's own inactivity timeout and session time-box are
// paid-plan features, so this covers the free plan.
import { useEffect } from 'react'

const ACTIVITY = ['mousemove', 'keydown', 'click', 'scroll', 'touchstart'] as const

export function useIdleLogout(minutes: number, onIdle: () => void) {
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>
    const reset = () => {
      clearTimeout(timer)
      timer = setTimeout(onIdle, minutes * 60_000)
    }
    ACTIVITY.forEach((e) => window.addEventListener(e, reset, { passive: true }))
    reset()
    return () => {
      clearTimeout(timer)
      ACTIVITY.forEach((e) => window.removeEventListener(e, reset))
    }
  }, [minutes, onIdle])
}
