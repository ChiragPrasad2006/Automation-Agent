import { useState } from 'react'
import { useAgentStore } from '../stores/agentStore'

export function ModelPanel(): JSX.Element {
  const profiles = useAgentStore((s) => s.profiles)
  const activeProfileId = useAgentStore((s) => s.activeProfileId)
  const switchProfile = useAgentStore((s) => s.switchProfile)
  const error = useAgentStore((s) => s.error)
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
      {profiles.map((profile) => {
        const active = profile.id === activeProfileId
        return (
          <div key={profile.id} className={`profile-row ${active ? 'profile-row-active' : ''}`}>
            <div className="profile-main">
              <div className="profile-label">
                {profile.label}
                {active && <span className="profile-active-tag">active</span>}
              </div>
              <div className="profile-meta">
                <span className={`provider-badge ${profile.is_local ? 'badge-local' : 'badge-cloud'}`}>
                  {profile.is_local ? 'LOCAL' : 'CLOUD'}
                </span>
                {profile.kv_cache && <span>KV {profile.kv_cache}</span>}
                {profile.ctx_size && <span>ctx {profile.ctx_size.toLocaleString()}</span>}
                {profile.circuit_breaker.state !== 'closed' && (
                  <span className="breaker-open">breaker {profile.circuit_breaker.state}</span>
                )}
                {!profile.configured && <span className="profile-unconfigured">not configured</span>}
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
      {error && <div className="panel-error">{error}</div>}
    </section>
  )
}
