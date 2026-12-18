import { useEffect, useState } from 'react'
import { ApprovalCard } from './components/ApprovalCard'
import { AutomationsPanel } from './components/AutomationsPanel'
import { ChatTimeline } from './components/ChatTimeline'
import { ContextPreviewModal } from './components/ContextPreviewModal'
import { HeaderBar } from './components/HeaderBar'
import { AlertIcon, ArrowRightIcon, CloseIcon, StopSquareIcon } from './components/Icons'
import { McpPanel } from './components/McpPanel'
import { ModelPanel } from './components/ModelPanel'
import { SettingsPanel } from './components/SettingsPanel'
import { Sidebar } from './components/Sidebar'
import { SkillsPanel } from './components/SkillsPanel'
import { useAgentStore } from './stores/agentStore'

const LLAMA_BINARY_ERROR_RE =
  /llama-server\.exe|No llama-server\.exe|GGUF model not found|No GGUF model path/i

export default function App(): JSX.Element {
  const bootstrap = useAgentStore((s) => s.bootstrap)
  const sendMessage = useAgentStore((s) => s.sendMessage)
  const cancelRun = useAgentStore((s) => s.cancelRun)
  const runStatus = useAgentStore((s) => s.runStatus)
  const backendOnline = useAgentStore((s) => s.backendOnline)
  const backendStarting = useAgentStore((s) => s.backendStarting)
  const error = useAgentStore((s) => s.error)
  const clearError = useAgentStore((s) => s.clearError)
  const profiles = useAgentStore((s) => s.profiles)
  const activeProfileId = useAgentStore((s) => s.activeProfileId)
  const view = useAgentStore((s) => s.view)
  const workflowMode = useAgentStore((s) => s.workflowMode)
  const setWorkflowMode = useAgentStore((s) => s.setWorkflowMode)
  const [draft, setDraft] = useState('')

  useEffect(() => {
    void bootstrap()
  }, [bootstrap])

  const runBusy = runStatus === 'RUNNING' || runStatus === 'WAITING_APPROVAL'
  const activeProfile = profiles.find((p) => p.id === activeProfileId)
  const isCloudActive = Boolean(activeProfile && !activeProfile.is_local)
  const showGlobalError = Boolean(
    error && !(isCloudActive && LLAMA_BINARY_ERROR_RE.test(error)),
  )

  const submit = async (): Promise<void> => {
    if (runBusy || !draft.trim()) return
    const text = draft
    setDraft('')
    await sendMessage(text)
  }

  return (
    <div className="app-shell">
      <Sidebar />
      <div className="app-main">
        <HeaderBar />
        <div className="app-body">
          {view === 'chat' ? (
            <>
              <div className="chat-column">
                <ChatTimeline />
                <ApprovalCard />
                <div className="composer">
                  <div className={`composer-box ${runBusy ? 'composer-box-working' : ''}`}>
                    <textarea
                      className="composer-input"
                      placeholder="Message the agent"
                      value={draft}
                      onChange={(event) => setDraft(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' && !event.shiftKey) {
                          event.preventDefault()
                          void submit()
                        }
                      }}
                    />
                    <div className="composer-actions">
                      <div className="workflow-toggle" title="Execution mode">
                        <button
                          className={`workflow-toggle-option ${workflowMode === 'single' ? 'workflow-toggle-active' : ''}`}
                          onClick={() => setWorkflowMode('single')}
                        >
                          Single agent
                        </button>
                        <button
                          className={`workflow-toggle-option ${workflowMode === 'multi_agent' ? 'workflow-toggle-active' : ''}`}
                          onClick={() => setWorkflowMode('multi_agent')}
                        >
                          Multi-agent
                        </button>
                      </div>
                      <span className="composer-hints" aria-hidden="true">
                        <kbd>Enter</kbd> send · <kbd>Shift</kbd>+<kbd>Enter</kbd> newline
                      </span>
                      {runBusy ? (
                        <button
                          type="button"
                          className="composer-circle-btn composer-circle-stop"
                          onClick={() => void cancelRun()}
                          aria-label="Stop generation"
                          title="Stop generation"
                        >
                          <svg
                            className="composer-spinner-ring"
                            viewBox="0 0 36 36"
                            aria-hidden="true"
                          >
                            <circle className="composer-ring-track" cx="18" cy="18" r="16" />
                            <circle className="composer-ring-arc" cx="18" cy="18" r="16" />
                          </svg>
                          <StopSquareIcon size={15} />
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="composer-circle-btn composer-circle-send"
                          disabled={!draft.trim()}
                          onClick={() => void submit()}
                          aria-label="Send message"
                          title="Send message"
                        >
                          <ArrowRightIcon size={16} />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
              <ModelPanel />
            </>
          ) : view === 'skills' ? (
            <SkillsPanel />
          ) : view === 'mcp' ? (
            <McpPanel />
          ) : view === 'automations' ? (
            <AutomationsPanel />
          ) : view === 'settings' ? (
            <SettingsPanel />
          ) : (
            <ModelPanel />
          )}
        </div>
        <ContextPreviewModal />
        {showGlobalError && (
          <div className="global-error" role="alert">
            <AlertIcon className="error-icon" />
            <span className="error-text">{error}</span>
            {!backendOnline && !backendStarting && (
              <button
                className="btn btn-small"
                onClick={() => void bootstrap()}
              >
                Retry
              </button>
            )}
            <button
              className="error-dismiss"
              onClick={clearError}
              aria-label="Dismiss error"
              title="Dismiss"
            >
              <CloseIcon size={14} />
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
