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

function isSafeHttpUrl(url: string): boolean {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'https:' || parsed.protocol === 'http:'
  } catch {
    return false
  }
}

interface ResearchReportPayload {
  verdict?: string
  confidence?: number | null
  artifact_id?: string
  primary_sources?: string[]
  primary_source_details?: Array<{ title?: string; url?: string; domain?: string }>
  unverified_citations?: string[]
  error?: string
}

function parseResearchPayload(card: ToolCard): ResearchReportPayload | null {
  if (card.name !== 'research.verify_claim' && card.name !== 'research.deep_brief') {
    return null
  }
  if (!card.result) return null
  let obj: unknown = card.result
  if (typeof obj === 'string') {
    try {
      obj = JSON.parse(obj)
    } catch {
      return null
    }
  }
  if (typeof obj !== 'object' || obj === null) return null
  const payload = obj as ResearchReportPayload
  if (payload.error) return null
  return payload
}

function ResearchCitationCard({ payload }: { payload: ResearchReportPayload }): JSX.Element {
  const details = Array.isArray(payload.primary_source_details) && payload.primary_source_details.length > 0
    ? payload.primary_source_details
    : (Array.isArray(payload.primary_sources) ? payload.primary_sources : []).map((url) => ({
        url,
        title: url,
        domain: '',
      }))
  const safeSources = details.filter((s) => typeof s.url === 'string' && isSafeHttpUrl(s.url))
  const unverified = Array.isArray(payload.unverified_citations) ? payload.unverified_citations : []

  return (
    <div className="tool-section" data-testid="research-citation-card">
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 6 }}>
        <span className="provider-badge badge-cloud">
          {payload.verdict || 'UNKNOWN'}
          {typeof payload.confidence === 'number' ? ` · ${Math.round(payload.confidence * 100)}%` : ''}
        </span>
        {payload.artifact_id && (
          <span className="tool-status">{payload.artifact_id}</span>
        )}
        {unverified.length > 0 && (
          <span className="tier-badge tier-2">
            {unverified.length} unverified citation{unverified.length === 1 ? '' : 's'}
          </span>
        )}
      </div>
      {safeSources.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12 }}>
          {safeSources.slice(0, 5).map((source) => (
            <li key={source.url}>
              <a
                href={source.url}
                target="_blank"
                rel="noopener noreferrer"
                style={{ color: 'var(--accent)' }}
              >
                {source.title || source.domain || source.url}
              </a>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function ToolCallCard({ card }: { card: ToolCard }): JSX.Element {
  const [open, setOpen] = useState(false)
  const researchPayload = parseResearchPayload(card)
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
      {researchPayload && (
        <div className="tool-card-body">
          <ResearchCitationCard payload={researchPayload} />
        </div>
      )}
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
  const streamingReasoning = useAgentStore((s) => s.streamingReasoning)
  const specialistSteps = useAgentStore((s) => s.specialistSteps)

  return (
    <div className="timeline">
      {timeline.length === 0 && !streamingText && !streamingReasoning && (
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
          {entry.reasoning && (
            <details className="tool-section" style={{ marginBottom: 8 }}>
              <summary style={{ cursor: 'pointer', fontSize: 12, color: 'var(--fg-muted)' }}>
                Thinking
              </summary>
              <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>{entry.reasoning}</pre>
            </details>
          )}
          {entry.content && <div className="entry-content">{entry.content}</div>}
          {entry.toolCards.map((card) => (
            <ToolCallCard key={card.id} card={card} />
          ))}
        </div>
      ))}

      {(streamingText || streamingReasoning) && (
        <div className="entry entry-assistant streaming">
          <div className="entry-role">Assistant</div>
          {streamingReasoning && (
            <details className="tool-section" style={{ marginBottom: 8 }}>
              <summary style={{ cursor: 'pointer', fontSize: 12, color: 'var(--fg-muted)' }}>
                Thinking…
              </summary>
              <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>{streamingReasoning}</pre>
            </details>
          )}
          {streamingText && (
            <div className="entry-content">
              {streamingText}
              <span className="cursor" />
            </div>
          )}
        </div>
      )}
    </div>
  )
}
