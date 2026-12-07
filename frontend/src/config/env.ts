/**
 * Centralised API/WS base URLs.
 *
 * A future Tauri wrapper can inject a dynamic sidecar port by rebuilding these
 * values at runtime — every network call in the app goes through here.
 */

const DEFAULT_API_BASE_URL = 'http://127.0.0.1:8000'

const rawApiBase = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? DEFAULT_API_BASE_URL

/** Base URL without a trailing slash, e.g. "http://127.0.0.1:8000". */
export const API_BASE_URL: string = rawApiBase.replace(/\/+$/, '')

/** WebSocket base URL derived from the HTTP base unless overridden. */
export const WS_BASE_URL: string =
  ((import.meta.env.VITE_WS_BASE_URL as string | undefined) ?? API_BASE_URL.replace(/^http/, 'ws')).replace(
    /\/+$/,
    '',
  )

export function apiUrl(path: string): string {
  return `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`
}

export function wsUrl(path: string): string {
  return `${WS_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`
}

export const DEFAULT_PROFILE_ID = 'qwen35_9b_q8_64k'
