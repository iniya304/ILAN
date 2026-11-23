// Supabase Auth client for the Next.js dashboard.
// Only the project URL and the ANON key belong here: both are public by design and the data
// is protected by Row Level Security. NEVER put the service-role key, Anthropic key, or any
// database connection string in frontend code or in NEXT_PUBLIC_* variables.
import { createClient } from '@supabase/supabase-js'

export const supabase = createClient(
  process.env.NEXT_PUBLIC_SUPABASE_URL!,
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!
)

// Normal logout ends this device's session; "log out everywhere" ends all of them.
export async function logout(everywhere = false) {
  await supabase.auth.signOut({ scope: everywhere ? 'global' : 'local' })
  window.location.assign('/login')
}

// Redirect when the session ends for any reason (logout elsewhere, expiry, revoked).
export function watchSignOut() {
  const { data } = supabase.auth.onAuthStateChange((event) => {
    if (event === 'SIGNED_OUT') window.location.assign('/login')
  })
  return () => data.subscription.unsubscribe()
}

// Call the FastAPI backend with the user's access token.
export async function apiFetch(path: string, init: RequestInit = {}) {
  const { data } = await supabase.auth.getSession()
  const token = data.session?.access_token
  if (!token) throw new Error('not_authenticated')
  return fetch(`${process.env.NEXT_PUBLIC_API_URL}${path}`, {
    ...init,
    headers: { ...init.headers, Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
  })
}
