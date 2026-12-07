import { useAgentStore } from '../stores/agentStore'
import { TIER_LABELS, type ApprovalPreview, type PermissionTier } from '../types'

interface DiffLine {
  kind: 'add' | 'remove' | 'hunk' | 'meta' | 'context'
  text: string
}

function classifyDiffLine(line: string): DiffLine {
  if (line.startsWith('+++') || line.startsWith('---')) return { kind: 'meta', text: line }
  if (line.startsWith('@@')) return { kind: 'hunk', text: line }
  if (line.startsWith('+')) return { kind: 'add', text: line }
  if (line.startsWith('-')) return { kind: 'remove', text: line }
  return { kind: 'context', text: line }
}

function DiffViewer({ diff }: { diff: string }): JSX.Element {
  const lines = diff.split('\n').map(classifyDiffLine)
  return (
    <div className="diff-viewer">
      {lines.map((line, index) => (
        <div key={index} className={`diff-line diff-${line.kind}`}>
          {line.text || ' '}
        </div>
      ))}
    </div>
  )
}

function PreviewBody({ preview }: { preview: ApprovalPreview }): JSX.Element | null {
  if (preview.kind === 'diff') {
    if (!preview.diff) {
      return <div className="approval-note">No textual changes are produced by this edit.</div>
    }
    return (
      <div className="approval-preview">
        {preview.path && <div className="approval-path">{preview.path}</div>}
        <DiffViewer diff={preview.diff} />
      </div>
    )
  }

  if (preview.kind === 'command') {
    return (
      <div className="approval-preview">
        <pre className="approval-command">{preview.command}</pre>
        <div className="approval-meta">
          {preview.cwd && (
            <div>
              <span className="approval-meta-label">cwd</span>
              <code>{preview.cwd}</code>
            </div>
          )}
          {preview.interpreter && (
            <div>
              <span className="approval-meta-label">interpreter</span>
              <code>{preview.interpreter}</code>
            </div>
          )}
          {typeof preview.timeout === 'number' && (
            <div>
              <span className="approval-meta-label">timeout</span>
              <code>{preview.timeout}s</code>
            </div>
          )}
        </div>
      </div>
    )
  }

  if (preview.kind === 'error') {
    return <div className="approval-note approval-note-error">{preview.message}</div>
  }

  if (preview.kind === 'text') {
    return <pre className="approval-args">{preview.content}</pre>
  }

  return null
}

export function ApprovalCard(): JSX.Element | null {
  const pending = useAgentStore((s) => s.pendingApproval)
  const approvalBusy = useAgentStore((s) => s.approvalBusy)
  const approve = useAgentStore((s) => s.approve)
  const reject = useAgentStore((s) => s.reject)

  if (!pending) return null

  const tier = (pending.tier ?? 2) as PermissionTier
  const tierLabel = TIER_LABELS[tier] ?? `Tier ${tier}`

  return (
    <div className="approval-card">
      <div className="approval-head">
        <span className="approval-badge">Approval required</span>
        <span className="approval-tool">{pending.toolName}</span>
        <span className={`tier-badge tier-${tier}`}>{tierLabel}</span>
      </div>

      {pending.preview ? (
        <PreviewBody preview={pending.preview} />
      ) : (
        <pre className="approval-args">{JSON.stringify(pending.arguments, null, 2)}</pre>
      )}

      <div className="approval-actions">
        <button className="btn btn-approve" disabled={approvalBusy} onClick={() => void approve()}>
          {approvalBusy ? 'Approving…' : 'Approve'}
        </button>
        <button className="btn btn-reject" disabled={approvalBusy} onClick={() => void reject()}>
          Reject
        </button>
      </div>
    </div>
  )
}
