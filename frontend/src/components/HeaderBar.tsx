import { useState } from 'react'
import { useAgentStore } from '../stores/agentStore'

function formatMb(value: number): string {
  if (value >= 1024) return `${(value / 1024).toFixed(1)} GB`
  return `${value} MB`
}

function CheckpointPill(): JSX.Element | null {
  const checkpoints = useAgentStore((s) => s.checkpoints)
  const rollbackBusy = useAgentStore((s) => s.rollbackBusy)
  const rollbackCheckpoint = useAgentStore((s) => s.rollbackCheckpoint)
  const [confirming, setConfirming] = useState(false)
  const latest = checkpoints[0]

  if (!latest) return null

  if (confirming) {
    return (
      <div className="checkpoint-pill checkpoint-confirm">
        <span className="checkpoint-text">Roll back to this checkpoint?</span>
        <button
          className="btn btn-small btn-danger"
          disabled={rollbackBusy}
          onClick={() => {
            void rollbackCheckpoint(latest.id)
            setConfirming(false)
          }}
        >
          {rollbackBusy ? 'Rolling back…' : 'Confirm'}
        </button>
        <button className="btn btn-small btn-reject" onClick={() => setConfirming(false)}>
          Cancel
        </button>
      </div>
    )
  }

  return (
    <div className="checkpoint-pill" title={`Checkpoint ${latest.commit_sha.slice(0, 8)}`}>
      <span className="checkpoint-dot" />
      <span className="checkpoint-text">Checkpoint</span>
      <button className="checkpoint-rollback" onClick={() => setConfirming(true)}>
        Rollback
      </button>
    </div>
  )
}

export function HeaderBar(): JSX.Element {
  const profiles = useAgentStore((s) => s.profiles)
  const activeProfileId = useAgentStore((s) => s.activeProfileId)
  const switchProfile = useAgentStore((s) => s.switchProfile)
  const switchingProfile = useAgentStore((s) => s.switchingProfile)
  const vram = useAgentStore((s) => s.vram)
  const backendOnline = useAgentStore((s) => s.backendOnline)
  const backendStarting = useAgentStore((s) => s.backendStarting)
  const wsStatus = useAgentStore((s) => s.wsStatus)
  const runStatus = useAgentStore((s) => s.runStatus)
  const projects = useAgentStore((s) => s.projects)
  const activeProjectId = useAgentStore((s) => s.activeProjectId)
  const enabledPacks = useAgentStore((s) => s.enabledPacks)
  const loadedSkills = useAgentStore((s) => s.loadedSkills)
  const setContextPreviewOpen = useAgentStore((s) => s.setContextPreviewOpen)
  const desktopStatus = useAgentStore((s) => s.desktopStatus)
  const desktopBusy = useAgentStore((s) => s.desktopBusy)
  const toggleDesktop = useAgentStore((s) => s.toggleDesktop)
  const emergencyStopDesktop = useAgentStore((s) => s.emergencyStopDesktop)

  const desktopLabel = desktopStatus.killed
    ? 'Desktop: KILLED'
    : desktopStatus.status === 'starting'
      ? 'Desktop: Starting'
      : desktopStatus.running
        ? 'Desktop: On'
        : 'Desktop: Off'
  const desktopClass = desktopStatus.killed
    ? 'desktop-pill desktop-pill-killed'
    : desktopStatus.running
      ? 'desktop-pill desktop-pill-on'
      : 'desktop-pill'

  const active = profiles.find((p) => p.id === activeProfileId)
  const providerBadge = active?.is_local ? 'Local' : 'Cloud'
  const usedPercent =
    vram && vram.total_mb > 0 ? Math.round((vram.used_mb / vram.total_mb) * 100) : 0

  const project = projects.find((p) => p.id === activeProjectId)
  const languages = project?.languages.slice(0, 2).join(' · ') ?? ''
  const hasVenv = Boolean(project?.python_env?.interpreter)
  const projectBadges = [languages, project?.is_git_repo ? 'Git' : '', hasVenv ? '.venv' : '']
    .filter(Boolean)
    .join(' · ')

  return (
    <header className="header-bar">
      <div className="header-left">
        <span className={`status-dot ${backendOnline ? 'status-dot-on' : 'status-dot-off'}`} />
        <span className="status-text">
          {backendOnline ? 'Online' : backendStarting ? 'Starting…' : 'Offline'}
          {wsStatus !== 'open' && backendOnline ? ` · ws ${wsStatus}` : ''}
        </span>
        {runStatus !== 'IDLE' && <span className="run-pill">{runStatus.toLowerCase()}</span>}
        {project && (
          <span className="project-badge" title={project.root}>
            <span className="project-name">{project.name}</span>
            {projectBadges && <span className="project-meta">{projectBadges}</span>}
            {project.git_branch && <span className="project-branch">{project.git_branch}</span>}
          </span>
        )}
        <CheckpointPill />
        {enabledPacks.length > 0 && (
          <span className="pack-pills" title="Active capability packs">
            {enabledPacks.map((pack) => (
              <span key={pack} className="pack-pill">
                {pack}
              </span>
            ))}
          </span>
        )}
        {loadedSkills.length > 0 && (
          <span className="skill-pill" title={`Loaded skills: ${loadedSkills.join(', ')}`}>
            {loadedSkills.length} skill{loadedSkills.length === 1 ? '' : 's'}
          </span>
        )}
      </div>

      <div className="header-right">
        <div className="desktop-controls">
          <button
            className={desktopClass}
            disabled={desktopBusy}
            onClick={() => void toggleDesktop()}
            title={
              desktopStatus.killed
                ? 'Emergency kill switch active — click to reset'
                : desktopStatus.running
                  ? 'Click to stop isolated desktop controller'
                  : 'Click to start isolated desktop controller'
            }
          >
            {desktopLabel}
          </button>
          {desktopStatus.running && !desktopStatus.killed && (
            <button
              className="btn btn-small desktop-stop-btn"
              disabled={desktopBusy}
              onClick={() => void emergencyStopDesktop()}
              title="Emergency stop desktop controller (Ctrl+Alt+F12)"
            >
              STOP
            </button>
          )}
        </div>
        <button
          className="btn btn-small context-button"
          onClick={() => setContextPreviewOpen(true)}
          title="Inspect the effective context of this session"
        >
          Context
        </button>
        <label className="model-select">
          <span className={`provider-badge ${active?.is_local ? 'badge-local' : 'badge-cloud'}`}>
            {providerBadge}
          </span>
          <select
            value={activeProfileId}
            disabled={switchingProfile}
            onChange={(event) => void switchProfile(event.target.value)}
          >
            {profiles.map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.label}
              </option>
            ))}
          </select>
        </label>

        <div className="vram-pill" title={vram?.error ?? 'GPU memory usage'}>
          <span className="vram-label">VRAM</span>
          <span className="vram-bar">
            <span className="vram-fill" style={{ width: `${Math.min(usedPercent, 100)}%` }} />
          </span>
          <span className="vram-text">
            {vram?.available
              ? `${formatMb(vram.used_mb)} / ${formatMb(vram.total_mb)}`
              : 'n/a'}
          </span>
        </div>
      </div>
    </header>
  )
}
