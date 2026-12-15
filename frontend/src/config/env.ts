/**
 * Centralised API/WS base URLs.
 *
 * The URLs are resolved at runtime: in a browser they come from the Vite
 * environment variables, and inside the Tauri desktop shell they come from
 * the `get_backend_url` command — the backend picks a free localhost port
 * on startup, so the URL cannot be a build-time constant.
 *
 * Every network call in the app goes through `apiUrl()` / `wsUrl()`, so
 * this module is the single place that has to know about the runtime.
 */

const DEFAULT_API_BASE_URL = 'http://127.0.0.1:8000'

const rawApiBase = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? DEFAULT_API_BASE_URL

/** The base URL used until the runtime has resolved the real one. */
let apiBaseUrl: string = rawApiBase.replace(/\/+$/, '')

/** The WebSocket base URL used until the runtime has resolved the real one. */
let wsBaseUrl: string = (
  (import.meta.env.VITE_WS_BASE_URL as string | undefined) ?? apiBaseUrl.replace(/^http/, 'ws')
).replace(/\/+$/, '')

/** Whether the app runs inside the Tauri desktop shell. */
export function isTauri(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window
}

/** Base URL without a trailing slash, e.g. "http://127.0.0.1:8000". */
export function getApiBaseUrl(): string {
  return apiBaseUrl
}

/** WebSocket base URL derived from the HTTP base unless overridden. */
export function getWsBaseUrl(): string {
  return wsBaseUrl
}

/**
 * Point the app at another backend.
 *
 * The WebSocket URL follows the HTTP URL unless it was explicitly
 * overridden, so a Tauri backend on a dynamic port is picked up by both.
 */
export function setBackendBaseUrl(url: string): void {
  const cleaned = (url || '').trim().replace(/\/+$/, '')
  if (!cleaned) return
  apiBaseUrl = cleaned
  const explicitWs = import.meta.env.VITE_WS_BASE_URL as string | undefined
  wsBaseUrl = (explicitWs ?? cleaned.replace(/^http/, 'ws')).replace(/\/+$/, '')
}

interface TauriBackendUrl {
  url: string
  port: number
}

/**
 * Resolve the backend URL of the desktop shell.
 *
 * In a browser this is a no-op — the Vite environment variables stay in
 * place, so the regular dev mode is unaffected.
 */
export async function resolveBackendBaseUrl(): Promise<string> {
  if (!isTauri()) return apiBaseUrl
  try {
    const internals = (window as unknown as {
      __TAURI_INTERNALS__?: { invoke: (cmd: string) => Promise<TauriBackendUrl> }
    }).__TAURI_INTERNALS__
    if (!internals) return apiBaseUrl
    const result = await internals.invoke('get_backend_url')
    if (result?.url) setBackendBaseUrl(result.url)
  } catch {
    // The command is unavailable (a browser with a stray global, or an old
    // shell) — the default URL stays in place.
  }
  return apiBaseUrl
}

export function apiUrl(path: string): string {
  return `${apiBaseUrl}${path.startsWith('/') ? path : `/${path}`}`
}

export function wsUrl(path: string): string {
  return `${wsBaseUrl}${path.startsWith('/') ? path : `/${path}`}`
}

export const DEFAULT_PROFILE_ID = 'qwen35_9b_q8_64k'
