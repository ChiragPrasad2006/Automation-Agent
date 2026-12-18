import { useState } from 'react'
import { useAgentStore } from '../stores/agentStore'
import { AlertIcon, CloseIcon } from './Icons'

export function ModelPanel(): JSX.Element {
  const profiles = useAgentStore((s) => s.profiles)
  const activeProfileId = useAgentStore((s) => s.activeProfileId)
  const switchProfile = useAgentStore((s) => s.switchProfile)
  const modelError = useAgentStore((s) => s.modelError)
  const clearModelError = useAgentStore((s) => s.clearModelError)
  const [busy, setBusy] = useState(false)

  const onSwitch = async (profileId: string): Promise<void> => {
    setBusy(true)
    try {
      await switchProfile(profileId)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="model-panel">
      <div className="section-label">Model profiles</div>
      {modelError && (
        <div className="panel-error" role="status">
          <AlertIcon size={14} className="error-icon" />
          <span className="error-text">{modelError}</span>
          <button
            className="error-dismiss"
            onClick={clearModelError}
            aria-label="Dismiss model warning"
            title="Dismiss"
          >
            <CloseIcon size={14} />
          </button>
        </div>
      )}
      <div className="profile-list">
        {profiles.map((profile) => {
          const active = profile.id === activeProfileId
          return (
            <div key={profile.id} className={`profile-row ${active ? 'profile-row-active' : ''}`}>
              <div className="profile-main">
                <div className="profile-label">
                  <span>{profile.label}</span>
                  {active && <span className="profile-active-tag">Active</span>}
                </div>
                <div className="profile-meta">
                  <span className={`provider-badge ${profile.is_local ? 'badge-local' : 'badge-cloud'}`}>
                    {profile.is_local ? 'Local' : 'Cloud'}
                  </span>
                  {profile.kv_cache && <span className="mono-meta">KV {profile.kv_cache}</span>}
                  {profile.ctx_size && (
                    <span className="mono-meta">{profile.ctx_size.toLocaleString()} ctx</span>
                  )}
                  {profile.circuit_breaker.state !== 'closed' && (
                    <span className="breaker-open">Breaker {profile.circuit_breaker.state}</span>
                  )}
                  {!profile.configured && <span className="profile-unconfigured">Not configured</span>}
                </div>
              </div>
              <button
                className="btn btn-small"
                disabled={active || busy}
                onClick={() => void onSwitch(profile.id)}
              >
                {active ? 'Selected' : 'Switch'}
              </button>
            </div>
          )
        })}
      </div>
    </section>
  )
}
