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

interface TauriBackendStatus extends TauriBackendUrl {
  ready: boolean
  error?: string | null
}

/**
 * Resolve the backend URL of the desktop shell and wait for it to boot.
 *
 * The Tauri shell starts the Python backend in a background thread so the
 * native window stays responsive while dependencies import.
 */
export async function resolveBackendBaseUrl(): Promise<string> {
  if (!isTauri()) return apiBaseUrl
  const internals = (window as unknown as {
    __TAURI_INTERNALS__?: { invoke: <T = unknown>(cmd: string) => Promise<T> }
  }).__TAURI_INTERNALS__
  if (!internals) return apiBaseUrl

  try {
    const deadline = Date.now() + 65_000
    while (Date.now() < deadline) {
      const status = await internals.invoke<TauriBackendStatus>('get_backend_status')
      if (status?.url) setBackendBaseUrl(status.url)
      if (status?.error) {
        throw new Error(status.error)
      }
      if (status?.ready) {
        return apiBaseUrl
      }
      await new Promise((resolve) => window.setTimeout(resolve, 200))
    }
    throw new Error('Timed out waiting for the local backend to become healthy.')
  } catch (err) {
    // Re-throw real backend startup failures; only fall back to get_backend_url
    // if an older desktop shell does not expose get_backend_status.
    const msg = err instanceof Error ? err.message : String(err)
    if (!/not found|unknown command/i.test(msg)) {
      throw err
    }
  }

  try {
    const result = await internals.invoke<TauriBackendUrl>('get_backend_url')
    if (result?.url) setBackendBaseUrl(result.url)
  } catch {
    // The command is unavailable — the default URL stays in place.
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
