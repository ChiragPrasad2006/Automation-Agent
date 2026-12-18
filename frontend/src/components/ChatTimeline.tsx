import { useState } from 'react'
import { useAgentStore } from '../stores/agentStore'
import type { ToolCard } from '../types'
import { ChevronIcon } from './Icons'

function pretty(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') {
    try {
      return JSON.stringify(JSON.parse(value), null, 2)
    } catch {
      return value
    }
  }
  return JSON.stringify(value, null, 2)
}

function ToolCallCard({ card }: { card: ToolCard }): JSX.Element {
  const [open, setOpen] = useState(false)
  return (
    <div className={`tool-card tool-card-${card.status}`}>
      <button className="tool-card-head" onClick={() => setOpen((value) => !value)}>
        <span className="tool-caret">
          <ChevronIcon size={13} open={open} />
        </span>
        <span className="tool-name">{card.name}</span>
        <span className="tool-status">{card.status}</span>
        {card.tier >= 2 && <span className="tool-tier">Tier {card.tier}</span>}
      </button>
      {open && (
        <div className="tool-card-body">
          {Object.keys(card.arguments).length > 0 && (
            <div className="tool-section">
              <div className="tool-section-label">Arguments</div>
              <pre>{pretty(card.arguments)}</pre>
            </div>
          )}
          {card.result !== undefined && card.result !== null && (
            <div className="tool-section">
              <div className="tool-section-label">Result</div>
              <pre>{pretty(card.result)}</pre>
            </div>
          )}
          {card.description && <div className="tool-description">{card.description}</div>}
        </div>
      )}
    </div>
  )
}

function roleLabel(role: string): string {
  if (role === 'user') return 'You'
  if (role === 'assistant') return 'Assistant'
  if (role === 'system') return 'System'
  return role
}

export function ChatTimeline(): JSX.Element {
  const timeline = useAgentStore((s) => s.timeline)
  const streamingText = useAgentStore((s) => s.streamingText)
  const specialistSteps = useAgentStore((s) => s.specialistSteps)

  return (
    <div className="timeline">
      {timeline.length === 0 && !streamingText && (
        <div className="timeline-empty">
          <h2>Local-first agent</h2>
          <p>
            Select a workspace and ask a question or give a task. Supports local llama.cpp
            and cloud models, codebase tools, web fetch, MCP servers, and approval-gated execution.
          </p>
        </div>
      )}

      {specialistSteps.length > 0 && (
        <div className="specialist-steps">
          {specialistSteps.map((step) => (
            <div
              key={step.specialist}
              className={`specialist-step specialist-step-${step.status}`}
            >
              <span className="specialist-dot" />
              <span className="specialist-name">{step.specialist}</span>
              {step.profileId && (
                <span className="specialist-profile">{step.profileId}</span>
              )}
              <span className="specialist-status">
                {step.status === 'running' ? 'Working' : step.status}
              </span>
              {step.isLocal && <span className="specialist-local">Local GPU</span>}
            </div>
          ))}
        </div>
      )}

      {timeline.map((entry) => (
        <div key={entry.id} className={`entry entry-${entry.role}`}>
          {entry.role !== 'tool' && (
            <div className="entry-role">{roleLabel(entry.role)}</div>
          )}
          {entry.content && <div className="entry-content">{entry.content}</div>}
          {entry.toolCards.map((card) => (
            <ToolCallCard key={card.id} card={card} />
          ))}
        </div>
      ))}

      {streamingText && (
        <div className="entry entry-assistant streaming">
          <div className="entry-role">Assistant</div>
          <div className="entry-content">
            {streamingText}
            <span className="cursor" />
          </div>
        </div>
      )}
    </div>
  )
}
