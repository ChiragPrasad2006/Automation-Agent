import { useState } from 'react'
import { useAgentStore } from '../stores/agentStore'
import type { ToolCard } from '../types'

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
        <span className="tool-caret">{open ? '▾' : '▸'}</span>
        <span className="tool-name">{card.name}</span>
        <span className="tool-status">{card.status}</span>
        {card.tier >= 2 && <span className="tool-tier">tier {card.tier}</span>}
      </button>
      {open && (
        <div className="tool-card-body">
          {Object.keys(card.arguments).length > 0 && (
            <div className="tool-section">
              <div className="tool-section-label">arguments</div>
              <pre>{pretty(card.arguments)}</pre>
            </div>
          )}
          {card.result !== undefined && card.result !== null && (
            <div className="tool-section">
              <div className="tool-section-label">result</div>
              <pre>{pretty(card.result)}</pre>
            </div>
          )}
          {card.description && <div className="tool-description">{card.description}</div>}
        </div>
      )}
    </div>
  )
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
            Ask a question to start. Phase 1 ships four safe tools: the clock, VRAM status,
            the model list, and an approval-gated echo.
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
                {step.status === 'running' ? 'working' : step.status}
              </span>
              {step.isLocal && <span className="specialist-local">local GPU</span>}
            </div>
          ))}
        </div>
      )}

      {timeline.map((entry) => (
        <div key={entry.id} className={`entry entry-${entry.role}`}>
          {entry.role !== 'tool' && (
            <div className="entry-role">{entry.role === 'user' ? 'You' : entry.role}</div>
          )}
          {entry.content && <div className="entry-content">{entry.content}</div>}
          {entry.toolCards.map((card) => (
            <ToolCallCard key={card.id} card={card} />
          ))}
        </div>
      ))}

      {streamingText && (
        <div className="entry entry-assistant streaming">
          <div className="entry-role">assistant</div>
          <div className="entry-content">
            {streamingText}
            <span className="cursor" />
          </div>
        </div>
      )}
    </div>
  )
}
