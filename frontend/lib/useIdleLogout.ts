// Client-side inactivity timeout. Supabase's own inactivity timeout and session time-box are
// paid-plan features, so this covers the free plan. Use it in the dashboard layout:
//   useIdleLogout(30)
import { useEffect } from 'react'
import { logout } from './auth'

const ACTIVITY = ['mousemove', 'keydown', 'click', 'scroll', 'touchstart'] as const

export function useIdleLogout(minutes = 30) {
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>
    const reset = () => {
      clearTimeout(timer)
      timer = setTimeout(() => void logout(), minutes * 60_000)
    }
    ACTIVITY.forEach((e) => window.addEventListener(e, reset, { passive: true }))
    reset()
    return () => {
      clearTimeout(timer)
      ACTIVITY.forEach((e) => window.removeEventListener(e, reset))
    }
  }, [minutes])
}
