import { useEffect, useState } from 'react'
import { useAgentStore } from '../stores/agentStore'
import type { AgentProfile, MemoryCategory } from '../types'

const MEMORY_CATEGORIES: MemoryCategory[] = [
  'architecture',
  'convention',
  'known_issue',
  'decision',
]

function MemoryTab(): JSX.Element {
  const facts = useAgentStore((s) => s.memoryFacts)
  const busy = useAgentStore((s) => s.memoryBusy)
  const compaction = useAgentStore((s) => s.compactionResult)
  const refresh = useAgentStore((s) => s.refreshMemoryFacts)
  const createFact = useAgentStore((s) => s.createMemoryFact)
  const updateFact = useAgentStore((s) => s.updateMemoryFact)
  const approveFact = useAgentStore((s) => s.approveMemoryFact)
  const rejectFact = useAgentStore((s) => s.rejectMemoryFact)
  const deleteFact = useAgentStore((s) => s.deleteMemoryFact)
  const compactSession = useAgentStore((s) => s.compactSession)
  const activeProjectId = useAgentStore((s) => s.activeProjectId)
  const activeSessionId = useAgentStore((s) => s.activeSessionId)

  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [category, setCategory] = useState<MemoryCategory>('architecture')
  const [editingId, setEditingId] = useState('')
  const [editTitle, setEditTitle] = useState('')
  const [editContent, setEditContent] = useState('')
  const [editCategory, setEditCategory] = useState<MemoryCategory>('architecture')

  useEffect(() => {
    void refresh()
  }, [refresh, activeProjectId])

  const submit = async (): Promise<void> => {
    if (!title.trim() || !content.trim()) return
    await createFact({ title: title.trim(), content: content.trim(), category })
    setTitle('')
    setContent('')
  }

  const startEdit = (fact: { id: string; title: string; content: string; category: MemoryCategory }): void => {
    setEditingId(fact.id)
    setEditTitle(fact.title)
    setEditContent(fact.content)
    setEditCategory(fact.category)
  }

  const saveEdit = async (): Promise<void> => {
    if (!editingId || !editTitle.trim() || !editContent.trim()) return
    await updateFact(editingId, {
      title: editTitle.trim(),
      content: editContent.trim(),
      category: editCategory,
    })
    setEditingId('')
  }

  return (
    <div className="settings-section">
      <h3>Project memory</h3>
      <p className="settings-hint">
        Durable facts about the workspace. Only the <strong>approved</strong> facts are
        injected into the agent context — a proposed fact is invisible to the model until
        you approve it.
      </p>

      {!activeProjectId && (
        <div className="settings-empty">Register a workspace to use the project memory.</div>
      )}

      {activeProjectId && (
        <>
          <div className="settings-form">
            <input
              className="settings-input"
              placeholder="Title (e.g. The gateway owns the redaction)"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
            <textarea
              className="settings-textarea"
              placeholder="The fact itself"
              rows={3}
              value={content}
              onChange={(event) => setContent(event.target.value)}
            />
            <div className="settings-form-row">
              <select
                className="settings-select"
                value={category}
                onChange={(event) => setCategory(event.target.value as MemoryCategory)}
              >
                {MEMORY_CATEGORIES.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
              <button className="btn btn-small" disabled={busy} onClick={() => void submit()}>
                Propose
              </button>
            </div>
          </div>

          <div className="settings-list">
            {facts.length === 0 && <div className="settings-empty">No facts yet</div>}
            {facts.map((fact) => (
              <div key={fact.id} className="settings-item">
                {editingId === fact.id ? (
                  <div className="settings-form">
                    <input
                      className="settings-input"
                      value={editTitle}
                      onChange={(event) => setEditTitle(event.target.value)}
                    />
                    <textarea
                      className="settings-textarea"
                      rows={3}
                      value={editContent}
                      onChange={(event) => setEditContent(event.target.value)}
                    />
                    <div className="settings-form-row">
                      <select
                        className="settings-select"
                        value={editCategory}
                        onChange={(event) => setEditCategory(event.target.value as MemoryCategory)}
                      >
                        {MEMORY_CATEGORIES.map((item) => (
                          <option key={item} value={item}>
                            {item}
                          </option>
                        ))}
                      </select>
                      <button className="btn btn-small" disabled={busy} onClick={() => void saveEdit()}>
                        Save
                      </button>
                      <button
                        className="btn btn-small btn-reject"
                        disabled={busy}
                        onClick={() => setEditingId('')}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="settings-item-head">
                      <span className={`settings-badge settings-badge-${fact.status}`}>
                        {fact.status}
                      </span>
                      <span className="settings-item-title">{fact.title}</span>
                      <span className="settings-item-meta">{fact.category}</span>
                    </div>
                    <div className="settings-item-body">{fact.content}</div>
                    <div className="settings-item-actions">
                      {fact.status === 'proposed' && (
                        <>
                          <button
                            className="btn btn-small"
                            disabled={busy}
                            onClick={() => void approveFact(fact.id)}
                          >
                            Approve
                          </button>
                          <button
                            className="btn btn-small btn-reject"
                            disabled={busy}
                            onClick={() => void rejectFact(fact.id)}
                          >
                            Reject
                          </button>
                        </>
                      )}
                      <button
                        className="btn btn-small"
                        disabled={busy}
                        onClick={() => startEdit(fact)}
                      >
                        Edit
                      </button>
                      <button
                        className="btn btn-small btn-reject"
                        disabled={busy}
                        onClick={() => void deleteFact(fact.id)}
                      >
                        Delete
                      </button>
                    </div>
                  </>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      {activeSessionId && (
        <>
          <div className="settings-subhead">
            <h4>Session compaction</h4>
            <button
              className="btn btn-small"
              disabled={busy}
              onClick={() => void compactSession(false)}
            >
              Compact session
            </button>
          </div>
          {compaction && (
            <div className="settings-hint">
              {compaction.compacted
                ? `Compacted ${compaction.compacted_messages ?? 0} turns (${compaction.source}).`
                : `Nothing to compact: ${compaction.reason ?? 'the session is short'}.`}
            </div>
          )}
        </>
      )}
    </div>
  )
}

function AgentProfileCard({
  profile,
  modelProfiles,
  onSave,
}: {
  profile: AgentProfile
  modelProfiles: Array<{ id: string; label: string; is_local: boolean; configured: boolean }>
  onSave: (patch: Partial<AgentProfile> & { id: string }) => Promise<boolean>
}): JSX.Element {
  const [profileId, setProfileId] = useState(profile.profile_id)
  const [packsText, setPacksText] = useState(profile.allowed_packs.join(', '))
  const [rolePrompt, setRolePrompt] = useState(profile.system_role_prompt)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)

  useEffect(() => {
    setProfileId(profile.profile_id)
    setPacksText(profile.allowed_packs.join(', '))
    setRolePrompt(profile.system_role_prompt)
  }, [profile.profile_id, profile.allowed_packs, profile.system_role_prompt])

  const dirty =
    profileId !== profile.profile_id ||
    packsText !== profile.allowed_packs.join(', ') ||
    rolePrompt !== profile.system_role_prompt

  const hasKnownProfile = modelProfiles.some((item) => item.id === profileId)

  const save = async (): Promise<void> => {
    setSaving(true)
    setSaved(false)
    try {
      const ok = await onSave({
        id: profile.id,
        profile_id: profileId.trim(),
        allowed_packs: packsText
          .split(',')
          .map((item) => item.trim())
          .filter(Boolean),
        system_role_prompt: rolePrompt,
      })
      if (ok) {
        setSaved(true)
        window.setTimeout(() => setSaved(false), 2000)
      }
    } finally {
      setSaving(false)
    }
  }

  const reset = (): void => {
    setProfileId(profile.profile_id)
    setPacksText(profile.allowed_packs.join(', '))
    setRolePrompt(profile.system_role_prompt)
  }

  return (
    <div className="settings-item">
      <div className="settings-item-head">
        <span className="settings-item-title">{profile.label || profile.id}</span>
        <span className="settings-item-meta">{profile.id}</span>
        <div className="settings-item-head-actions">
          {saved && !dirty && <span className="settings-saved">Saved</span>}
          {dirty && (
            <>
              <button className="btn btn-small btn-reject" disabled={saving} onClick={reset}>
                Reset
              </button>
              <button className="btn btn-small" disabled={saving} onClick={() => void save()}>
                {saving ? 'Saving…' : 'Save'}
              </button>
            </>
          )}
        </div>
      </div>
      <div className="settings-form-row">
        <label className="settings-field">
          <span>Model profile</span>
          <select
            className="settings-select"
            value={profileId}
            onChange={(event) => {
              setSaved(false)
              setProfileId(event.target.value)
            }}
          >
            {!hasKnownProfile && profileId && (
              <option value={profileId}>{profileId} (unconfigured)</option>
            )}
            {modelProfiles.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label} ({item.is_local ? 'local' : 'cloud'})
              </option>
            ))}
          </select>
        </label>
        <label className="settings-field">
          <span>Allowed packs</span>
          <input
            className="settings-input"
            value={packsText}
            onChange={(event) => {
              setSaved(false)
              setPacksText(event.target.value)
            }}
          />
        </label>
      </div>
      <label className="settings-field">
        <span>Role prompt</span>
        <textarea
          className="settings-textarea"
          rows={3}
          value={rolePrompt}
          onChange={(event) => {
            setSaved(false)
            setRolePrompt(event.target.value)
          }}
        />
      </label>
    </div>
  )
}

function AgentsTab(): JSX.Element {
  const profiles = useAgentStore((s) => s.agentProfiles)
  const modelProfiles = useAgentStore((s) => s.profiles)
  const updateProfile = useAgentStore((s) => s.updateAgentProfile)
  const refresh = useAgentStore((s) => s.refreshAgentProfiles)

  useEffect(() => {
    void refresh()
  }, [refresh])

  return (
    <div className="settings-section">
      <h3>Specialist profiles</h3>
      <p className="settings-hint">
        Specialists in the multi-agent workflow. A local specialist uses the single local GPU
        slot; a cloud specialist runs on a cloud slot concurrently.
      </p>
      <div className="settings-list">
        {profiles.length === 0 && <div className="settings-empty">No specialist profiles</div>}
        {profiles.map((profile) => (
          <AgentProfileCard
            key={profile.id}
            profile={profile}
            modelProfiles={modelProfiles}
            onSave={updateProfile}
          />
        ))}
      </div>
    </div>
  )
}

function SecretsTab(): JSX.Element {
  const secrets = useAgentStore((s) => s.secrets)
  const busy = useAgentStore((s) => s.secretsBusy)
  const refresh = useAgentStore((s) => s.refreshSecrets)
  const setSecret = useAgentStore((s) => s.setSecret)
  const deleteSecret = useAgentStore((s) => s.deleteSecret)

  const [name, setName] = useState('')
  const [value, setValue] = useState('')

  useEffect(() => {
    void refresh()
  }, [refresh])

  const submit = async (): Promise<void> => {
    if (!name.trim() || !value) return
    await setSecret(name.trim(), value)
    setName('')
    setValue('')
  }

  return (
    <div className="settings-section">
      <h3>Secret vault</h3>
      <p className="settings-hint">
        The keys are encrypted with the Windows DPAPI and bound to your Windows account —
        the file is useless to any other user. The values are never displayed and never
        leave the vault; only the names are listed here.
      </p>

      <div className="settings-form">
        <input
          className="settings-input"
          placeholder="DSH_API_KEY"
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
        <input
          className="settings-input"
          type="password"
          placeholder="The secret value"
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
        <button className="btn btn-small" disabled={busy} onClick={() => void submit()}>
          Store
        </button>
      </div>

      <div className="settings-list">
        {secrets.length === 0 && <div className="settings-empty">No secrets stored</div>}
        {secrets.map((entry) => (
          <div key={entry.name} className="settings-item settings-item-inline">
            <span className="settings-item-title">{entry.name}</span>
            <span className="settings-item-meta">{entry.masked}</span>
            <button
              className="btn btn-small btn-reject"
              disabled={busy}
              onClick={() => void deleteSecret(entry.name)}
            >
              Delete
            </button>
          </div>
        ))}
      </div>
    </div>
  )
}

function TelemetryTab(): JSX.Element {
  const telemetry = useAgentStore((s) => s.telemetry)
  const refresh = useAgentStore((s) => s.refreshTelemetry)
  const exportConfig = useAgentStore((s) => s.exportConfig)
  const importConfig = useAgentStore((s) => s.importConfig)

  useEffect(() => {
    void refresh()
  }, [refresh])

  return (
    <div className="settings-section">
      <h3>Telemetry</h3>
      <p className="settings-hint">
        The per-profile metrics of the finished runs. The token counts come from the
        provider when it reports them, and from the context builder's estimator
        otherwise.
      </p>

      <table className="settings-table">
        <thead>
          <tr>
            <th>Profile</th>
            <th>Runs</th>
            <th>Success</th>
            <th>TTFT</th>
            <th>Tok/s</th>
            <th>Peak VRAM</th>
          </tr>
        </thead>
        <tbody>
          {!telemetry?.profiles.length && (
            <tr>
              <td colSpan={6} className="settings-empty">
                No telemetry recorded yet
              </td>
            </tr>
          )}
          {telemetry?.profiles.map((profile) => (
            <tr key={profile.profile_id}>
              <td>{profile.profile_id}</td>
              <td>{profile.runs}</td>
              <td>{Math.round(profile.success_rate * 100)}%</td>
              <td>{Math.round(profile.avg_ttft_ms)} ms</td>
              <td>{profile.avg_tokens_per_sec.toFixed(1)}</td>
              <td>{profile.peak_vram_mb} MB</td>
            </tr>
          ))}
        </tbody>
      </table>
      {telemetry && (
        <div className="settings-hint">
          {telemetry.current_vram_mb} MB in use now · {telemetry.total_runs} runs recorded
        </div>
      )}

      <div className="settings-subhead">
        <h4>Configuration</h4>
        <div className="settings-form-row">
          <button className="btn btn-small" onClick={() => void exportConfig()}>
            Export
          </button>
          <button className="btn btn-small" onClick={() => void importConfig()}>
            Import
          </button>
        </div>
      </div>
      <div className="settings-hint">
        The export contains the model profiles, the agent profiles, the MCP server
        templates, the project memory and the permission policies — never a raw secret.
      </div>
    </div>
  )
}

const SETTINGS_TABS: Array<{
  id: 'memory' | 'agents' | 'secrets' | 'telemetry'
  label: string
}> = [
  { id: 'memory', label: 'Memory' },
  { id: 'agents', label: 'Agents' },
  { id: 'secrets', label: 'Secrets' },
  { id: 'telemetry', label: 'Telemetry' },
]

/** The tabbed settings panel (Phase 7). */
export function SettingsPanel(): JSX.Element {
  const tab = useAgentStore((s) => s.settingsTab)
  const setTab = useAgentStore((s) => s.setSettingsTab)

  return (
    <div className="settings-panel">
      <div className="settings-tabs" role="tablist">
        {SETTINGS_TABS.map((item) => (
          <button
            key={item.id}
            role="tab"
            aria-selected={tab === item.id}
            className={`settings-tab ${tab === item.id ? 'settings-tab-active' : ''}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>
      {tab === 'memory' && <MemoryTab />}
      {tab === 'agents' && <AgentsTab />}
      {tab === 'secrets' && <SecretsTab />}
      {tab === 'telemetry' && <TelemetryTab />}
    </div>
  )
}
