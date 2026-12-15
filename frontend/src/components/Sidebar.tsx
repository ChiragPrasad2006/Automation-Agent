import { useState } from 'react'
import { useAgentStore } from '../stores/agentStore'

function WorkspaceList(): JSX.Element {
  const projects = useAgentStore((s) => s.projects)
  const activeProjectId = useAgentStore((s) => s.activeProjectId)
  const selectProject = useAgentStore((s) => s.selectProject)
  const removeProject = useAgentStore((s) => s.removeProject)
  const rescanProject = useAgentStore((s) => s.rescanProject)
  const addingProject = useAgentStore((s) => s.addingProject)
  const addProject = useAgentStore((s) => s.addProject)
  const [adding, setAdding] = useState(false)
  const [rootPath, setRootPath] = useState('')

  const submit = async (): Promise<void> => {
    const value = rootPath.trim()
    if (!value) return
    await addProject(value)
    setRootPath('')
    setAdding(false)
  }

  return (
    <div className="workspace-list">
      <div className="section-label">Workspaces</div>
      {projects.length === 0 && !adding && (
        <div className="session-empty">No workspace registered</div>
      )}
      {projects.map((project) => (
        <div
          key={project.id}
          className={`workspace-item ${project.id === activeProjectId ? 'workspace-item-active' : ''}`}
        >
          <button className="workspace-name" onClick={() => void selectProject(project.id)}>
            <span className="workspace-title">{project.name}</span>
            <span className="workspace-meta">
              {project.languages.slice(0, 2).join(' · ') || 'project'}
              {project.git_branch ? ` · ${project.git_branch}` : ''}
            </span>
          </button>
          <div className="workspace-actions">
            <button
              className="workspace-action"
              title="Rescan project"
              onClick={() => void rescanProject(project.id)}
            >
              ↻
            </button>
            <button
              className="workspace-action workspace-action-danger"
              title="Remove workspace"
              onClick={() => void removeProject(project.id)}
            >
              ×
            </button>
          </div>
        </div>
      ))}

      {adding ? (
        <div className="workspace-add">
          <input
            className="workspace-input"
            placeholder="C:\\path\\to\\project"
            value={rootPath}
            autoFocus
            onChange={(event) => setRootPath(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void submit()
              if (event.key === 'Escape') setAdding(false)
            }}
          />
          <div className="workspace-add-actions">
            <button className="btn btn-small" disabled={addingProject} onClick={() => void submit()}>
              {addingProject ? 'Adding…' : 'Add'}
            </button>
            <button className="btn btn-small btn-reject" onClick={() => setAdding(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <button className="workspace-add-button" onClick={() => setAdding(true)}>
          + Add workspace
        </button>
      )}
    </div>
  )
}

export function Sidebar(): JSX.Element {
  const sessions = useAgentStore((s) => s.sessions)
  const activeSessionId = useAgentStore((s) => s.activeSessionId)
  const newSession = useAgentStore((s) => s.newSession)
  const selectSession = useAgentStore((s) => s.selectSession)
  const deleteSession = useAgentStore((s) => s.deleteSession)
  const view = useAgentStore((s) => s.view)
  const setView = useAgentStore((s) => s.setView)
  const unreadNotifications = useAgentStore((s) => s.automationUnreadCount)

  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <span className="brand-mark">◈</span>
        <span className="brand-text">Local Agent</span>
        <span className="brand-phase">Phase 7</span>
      </div>

      <button className="new-chat" onClick={() => void newSession()}>
        + New chat
      </button>

      <nav className="sidebar-nav">
        <button
          className={`nav-item ${view === 'chat' ? 'nav-item-active' : ''}`}
          onClick={() => setView('chat')}
        >
          Chat
        </button>
        <button
          className={`nav-item ${view === 'models' ? 'nav-item-active' : ''}`}
          onClick={() => setView('models')}
        >
          Models
        </button>
        <button
          className={`nav-item ${view === 'skills' ? 'nav-item-active' : ''}`}
          onClick={() => setView('skills')}
        >
          Skills
        </button>
        <button
          className={`nav-item ${view === 'mcp' ? 'nav-item-active' : ''}`}
          onClick={() => setView('mcp')}
        >
          MCP Servers
        </button>
        <button
          className={`nav-item ${view === 'automations' ? 'nav-item-active' : ''}`}
          onClick={() => setView('automations')}
        >
          Automations
          {unreadNotifications > 0 && (
            <span className="nav-badge" title={`${unreadNotifications} unread notifications`}>
              {unreadNotifications}
            </span>
          )}
        </button>
        <button
          className={`nav-item ${view === 'settings' ? 'nav-item-active' : ''}`}
          onClick={() => setView('settings')}
        >
          Settings
        </button>
      </nav>

      <WorkspaceList />

      <div className="session-list">
        <div className="section-label">Recent sessions</div>
        {sessions.length === 0 && <div className="session-empty">No sessions yet</div>}
        {sessions.map((session) => (
          <div
            key={session.id}
            className={`session-item ${session.id === activeSessionId ? 'session-item-active' : ''}`}
          >
            <button className="session-title" onClick={() => void selectSession(session.id)}>
              {session.title || 'Untitled'}
            </button>
            <button
              className="session-delete"
              title="Delete session"
              onClick={() => void deleteSession(session.id)}
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </aside>
  )
}
