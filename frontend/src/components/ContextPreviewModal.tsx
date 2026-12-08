import { useEffect, useState } from 'react'
import { useAgentStore } from '../stores/agentStore'

type PreviewTab = 'prompt' | 'skills' | 'tools'

const SECTION_COLORS: Record<string, string> = {
  core_prompt: '#4c8dff',
  project_metadata: '#3fb950',
  skills: '#d29922',
  tool_schemas: '#a371f7',
  history: '#8b93a1',
}

function formatTokens(value: number): string {
  if (value >= 1000) return `${(value / 1000).toFixed(1)}K`
  return String(value)
}

export function ContextPreviewModal(): JSX.Element | null {
  const open = useAgentStore((s) => s.contextPreviewOpen)
  const preview = useAgentStore((s) => s.contextPreview)
  const setOpen = useAgentStore((s) => s.setContextPreviewOpen)
  const refresh = useAgentStore((s) => s.refreshContextPreview)
  const [tab, setTab] = useState<PreviewTab>('prompt')

  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, setOpen])

  if (!open) return null

  const tokens = preview?.tokens
  const sections = tokens
    ? [
        { key: 'core_prompt', label: 'Core', value: tokens.core_prompt },
        { key: 'project_metadata', label: 'Project', value: tokens.project_metadata },
        { key: 'skills', label: 'Skills', value: tokens.skills },
        { key: 'tool_schemas', label: 'Tool Schemas', value: tokens.tool_schemas },
        { key: 'history', label: 'History', value: tokens.history },
      ]
    : []
  const used = tokens?.total ?? 0
  const max = tokens?.max_context ?? 0

  return (
    <div className="modal-backdrop" onClick={() => setOpen(false)}>
      <div className="modal context-modal" onClick={(event) => event.stopPropagation()}>
        <div className="modal-head">
          <h2>Effective context</h2>
          <div className="modal-head-actions">
            <button className="btn btn-small" onClick={() => void refresh()}>
              Refresh
            </button>
            <button className="btn btn-small btn-reject" onClick={() => setOpen(false)}>
              Close
            </button>
          </div>
        </div>

        {!preview && <div className="modal-body">Loading the context preview…</div>}

        {preview && (
          <div className="modal-body">
            <div className="context-summary">
              <span className="context-summary-value">
                {formatTokens(used)} / {formatTokens(max)}
              </span>
              <span className="context-summary-label">
                estimated tokens · {tokens?.utilization_percent ?? 0}% of the window
              </span>
            </div>

            <div className="context-bar" role="img" aria-label="Context usage">
              {sections.map((section) => {
                const width = max > 0 ? Math.max(0, (section.value / max) * 100) : 0
                return (
                  <span
                    key={section.key}
                    className="context-bar-segment"
                    style={{
                      width: `${width}%`,
                      background: SECTION_COLORS[section.key] ?? '#4c8dff',
                    }}
                    title={`${section.label}: ${section.value} tokens`}
                  />
                )
              })}
            </div>

            <div className="context-legend">
              {sections.map((section) => (
                <span key={section.key} className="context-legend-item">
                  <span
                    className="context-legend-dot"
                    style={{ background: SECTION_COLORS[section.key] ?? '#4c8dff' }}
                  />
                  {section.label}
                  <span className="context-legend-value">{formatTokens(section.value)}</span>
                </span>
              ))}
            </div>

            <div className="context-meta">
              <span>
                Packs: <strong>{preview.enabled_packs.join(', ') || '—'}</strong>
              </span>
              <span>
                Skills: <strong>{preview.loaded_skills.join(', ') || '—'}</strong>
              </span>
              {preview.trimmed_messages > 0 && (
                <span>
                  Trimmed messages: <strong>{preview.trimmed_messages}</strong>
                </span>
              )}
            </div>

            <div className="context-tabs" role="tablist">
              <button
                role="tab"
                aria-selected={tab === 'prompt'}
                className={`context-tab ${tab === 'prompt' ? 'context-tab-active' : ''}`}
                onClick={() => setTab('prompt')}
              >
                System prompt
              </button>
              <button
                role="tab"
                aria-selected={tab === 'skills'}
                className={`context-tab ${tab === 'skills' ? 'context-tab-active' : ''}`}
                onClick={() => setTab('skills')}
              >
                Skills ({preview.skills.length})
              </button>
              <button
                role="tab"
                aria-selected={tab === 'tools'}
                className={`context-tab ${tab === 'tools' ? 'context-tab-active' : ''}`}
                onClick={() => setTab('tools')}
              >
                Tool schemas ({preview.tool_schemas.length})
              </button>
            </div>

            {tab === 'prompt' && (
              <pre className="context-code">{preview.system_prompt || '(empty)'}</pre>
            )}

            {tab === 'skills' && (
              <div className="context-list">
                {preview.skills.length === 0 && (
                  <div className="session-empty">No skills loaded</div>
                )}
                {preview.skills.map((skill) => (
                  <details key={skill.name} className="context-item">
                    <summary>
                      {skill.name}
                      <span className="context-item-meta">{skill.scope}</span>
                    </summary>
                    <pre className="context-code">{skill.instructions ?? skill.summary ?? ''}</pre>
                  </details>
                ))}
              </div>
            )}

            {tab === 'tools' && (
              <div className="context-list">
                {preview.tool_schemas.length === 0 && (
                  <div className="session-empty">No tool schemas exposed</div>
                )}
                {preview.tool_schemas.map((schema) => (
                  <details key={schema.name} className="context-item">
                    <summary>
                      {schema.name}
                      <span className="context-item-meta">
                        {Object.keys(schema.parameters?.properties ?? {}).length} params
                      </span>
                    </summary>
                    <div className="context-item-description">{schema.description}</div>
                    <pre className="context-code">
                      {JSON.stringify(schema.parameters ?? {}, null, 2)}
                    </pre>
                  </details>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
