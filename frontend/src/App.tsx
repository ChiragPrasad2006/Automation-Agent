import { useEffect, useState } from 'react'
import { ApprovalCard } from './components/ApprovalCard'
import { AutomationsPanel } from './components/AutomationsPanel'
import { ChatTimeline } from './components/ChatTimeline'
import { ContextPreviewModal } from './components/ContextPreviewModal'
import { HeaderBar } from './components/HeaderBar'
import { McpPanel } from './components/McpPanel'
import { ModelPanel } from './components/ModelPanel'
import { Sidebar } from './components/Sidebar'
import { SkillsPanel } from './components/SkillsPanel'
import { useAgentStore } from './stores/agentStore'

export default function App(): JSX.Element {
  const bootstrap = useAgentStore((s) => s.bootstrap)
  const sendMessage = useAgentStore((s) => s.sendMessage)
  const cancelRun = useAgentStore((s) => s.cancelRun)
  const runStatus = useAgentStore((s) => s.runStatus)
  const error = useAgentStore((s) => s.error)
  const view = useAgentStore((s) => s.view)
  const [draft, setDraft] = useState('')

  useEffect(() => {
    void bootstrap()
  }, [bootstrap])

  const runBusy = runStatus === 'RUNNING' || runStatus === 'WAITING_APPROVAL'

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
                  <textarea
                    className="composer-input"
                    placeholder="Send a message…  (Enter to send, Shift+Enter for a newline)"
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
                    {runBusy && (
                      <button className="btn btn-cancel" onClick={() => void cancelRun()}>
                        Cancel
                      </button>
                    )}
                    <button
                      className="btn btn-send"
                      disabled={runBusy || !draft.trim()}
                      onClick={() => void submit()}
                    >
                      Send
                    </button>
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
          ) : (
            <ModelPanel />
          )}
        </div>
        <ContextPreviewModal />
        {error && <div className="global-error">{error}</div>}
      </div>
    </div>
  )
}
