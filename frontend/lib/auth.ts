// Supabase Auth client for the Next.js dashboard.
// Only the project URL and the ANON key belong here: both are public by design and the data
// is protected by Row Level Security. NEVER put the service-role key, Anthropic key, or any
// database connection string in frontend code or in NEXT_PUBLIC_* variables.
import { createClient } from '@supabase/supabase-js'

export const supabase = createClient(
  process.env.NEXT_PUBLIC_SUPABASE_URL!,
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!
)

export async function logout(everywhere = false) {
  const { error } = await supabase.auth.signOut({ scope: everywhere ? 'global' : 'local' })
  if (error) throw error
}

export function watchSignOut(onSignOut: () => void) {
  const { data } = supabase.auth.onAuthStateChange((event) => {
    if (event === 'SIGNED_OUT') onSignOut()
  })
  return () => data.subscription.unsubscribe()
}

// Call the FastAPI backend with the user's access token.
export async function apiFetch(path: string, init: RequestInit = {}) {
  const { data } = await supabase.auth.getSession()
  const token = data.session?.access_token
  if (!token) throw new Error('not_authenticated')
  const apiUrl = process.env.NEXT_PUBLIC_API_URL
  if (!apiUrl) throw new Error('api_url_not_configured')
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${token}`)
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  return fetch(`${apiUrl.replace(/\/+$/, '')}${path.startsWith('/') ? path : `/${path}`}`, {
    ...init,
    headers,
  })
}
