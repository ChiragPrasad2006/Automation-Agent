/** Reconnecting WebSocket client for typed agent events. */

import { wsUrl } from '../config/env'
import type { AgentEvent } from '../types'

export type WsStatus = 'idle' | 'connecting' | 'open' | 'closed'

export class WsClient {
  private socket: WebSocket | null = null
  private reconnectTimer: number | null = null
  private attempts = 0
  private closedByUser = false

  constructor(
    private readonly sessionId: string,
    private readonly onEvent: (event: AgentEvent) => void,
    private readonly onStatus: (status: WsStatus) => void,
  ) {}

  connect(): void {
    this.closedByUser = false
    this.open()
  }

  private open(): void {
    this.onStatus('connecting')
    const socket = new WebSocket(wsUrl(`/ws/sessions/${this.sessionId}`))
    this.socket = socket

    socket.onopen = () => {
      this.attempts = 0
      this.onStatus('open')
    }

    socket.onmessage = (message: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(message.data) as AgentEvent
        if (parsed && typeof parsed.type === 'string') {
          this.onEvent(parsed)
        }
      } catch {
        /* ignore malformed frames */
      }
    }

    socket.onclose = () => {
      this.onStatus('closed')
      if (!this.closedByUser) this.scheduleReconnect()
    }

    socket.onerror = () => {
      socket.close()
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null) return
    const delay = Math.min(1000 * 2 ** this.attempts, 15000)
    this.attempts += 1
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null
      this.open()
    }, delay)
  }

  close(): void {
    this.closedByUser = true
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    this.socket?.close()
    this.socket = null
  }
}
