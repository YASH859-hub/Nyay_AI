import { createClient, type SupabaseClient } from '@supabase/supabase-js'

let client: SupabaseClient | null = null

export function isSupabaseConfigured(): boolean {
  const url = import.meta.env.VITE_SUPABASE_URL
  const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY
  return Boolean(url && key)
}

export function getSupabase(): SupabaseClient {
  if (client) return client

  const url = import.meta.env.VITE_SUPABASE_URL
  const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY

  if (!url || !key) {
    throw new Error('Supabase environment variables are missing.')
  }

  client = createClient(url, key, {
    auth: {
      persistSession: true,
      autoRefreshToken: true,
      detectSessionInUrl: true,
    },
  })

  return client
}

export async function signIn(email: string, password: string) {
  return getSupabase().auth.signInWithPassword({ email, password })
}

export async function signUp(
  email: string,
  password: string,
  displayName: string,
  preferredLanguage?: 'en' | 'hi' | 'mr',
) {
  return getSupabase().auth.signUp({
    email,
    password,
    options: {
      data: preferredLanguage
        ? { display_name: displayName, preferred_language: preferredLanguage }
        : { display_name: displayName },
    },
  })
}

export async function signOut() {
  const { error } = await getSupabase().auth.signOut()
  if (error) throw error
}

export async function refreshSession() {
  return getSupabase().auth.refreshSession()
}
