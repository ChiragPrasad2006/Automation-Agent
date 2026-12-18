import { useEffect, useState } from 'react'
import { useAgentStore } from '../stores/agentStore'
import { ChevronIcon } from './Icons'
import type {
  AutomationJob,
  AutomationJobCreatePayload,
  AutomationNotification,
  AutomationRun,
  AutomationTriggerType,
  Project,
} from '../types'

/** A human-readable summary of a job's trigger. */
function triggerSummary(job: AutomationJob): string {
  const config = job.trigger_config ?? {}
  switch (job.trigger_type) {
    case 'cron':
      return `cron · ${String(config.cron ?? config.expression ?? '')}`
    case 'interval': {
      const seconds = Number(config.seconds ?? config.interval_seconds ?? 0)
      if (!seconds) return 'interval'
      if (seconds % 3600 === 0) return `every ${seconds / 3600} h`
      if (seconds % 60 === 0) return `every ${seconds / 60} min`
      return `every ${seconds} s`
    }
    case 'file_watch':
      return `watch · ${String(config.path ?? '')}`
    default:
      return 'manual'
  }
}

function formatDuration(run: AutomationRun): string {
  if (!run.started_at) return '—'
  const start = Date.parse(run.started_at)
  const end = run.finished_at ? Date.parse(run.finished_at) : Date.now()
  if (Number.isNaN(start) || Number.isNaN(end)) return '—'
  const seconds = Math.max(0, Math.round((end - start) / 1000))
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

function StatusBadge({ status }: { status: string }): JSX.Element {
  return <span className={`auto-status auto-status-${status}`}>{status}</span>
}

function NotificationStrip({
  notifications,
  onInspectRun,
  onAcknowledge,
}: {
  notifications: AutomationNotification[]
  onInspectRun: (jobId: string, runId: string) => void
  onAcknowledge: (id: string) => void
}): JSX.Element | null {
  const unread = notifications.filter((item) => !item.acknowledged)
  if (unread.length === 0) return null
  return (
    <div className="auto-notifications">
      {unread.map((notification) => (
        <div
          key={notification.id}
          className={`auto-notification auto-notification-${notification.severity}`}
        >
          <div className="auto-notification-text">
            <strong>{notification.title}</strong>
            <span>{notification.message}</span>
          </div>
          <div className="auto-run-actions">
            {notification.job_id && (
              <button
                className="btn btn-small"
                onClick={() => onInspectRun(notification.job_id, notification.run_id)}
                title="Jump to this run"
              >
                {notification.kind === 'approval_required' ? 'Inspect Approval' : 'View Run'}
              </button>
            )}
            <button
              className="btn btn-small"
              onClick={() => onAcknowledge(notification.id)}
              title="Acknowledge this notification"
            >
              Acknowledge
            </button>
          </div>
        </div>
      ))}
    </div>
  )
}

function RunHistory({
  job,
  runs,
  artifacts,
  highlightedRunId,
  onRefresh,
  onLoadArtifacts,
  onCancel,
  onReviewSession,
}: {
  job: AutomationJob
  runs: AutomationRun[]
  artifacts: Record<string, unknown>
  highlightedRunId?: string
  onRefresh: (jobId: string) => void
  onLoadArtifacts: (runId: string) => void
  onCancel: (runId: string) => void
  onReviewSession: (sessionId: string) => void
}): JSX.Element {
  return (
    <div className="auto-runs">
      <div className="auto-runs-head">
        <span>Run history</span>
        <button className="btn btn-small" onClick={() => onRefresh(job.id)}>
          Refresh
        </button>
      </div>
      {runs.length === 0 && <div className="auto-empty">No runs yet.</div>}
      {runs.map((run) => {
        const artifact = artifacts[run.id] as
          | { diff?: string; summary?: string; worktree_branch?: string }
          | null
          | undefined
        return (
          <details key={run.id} className="auto-run" open={highlightedRunId === run.id}>
            <summary>
              <StatusBadge status={run.status} />
              <span className="auto-run-id">{run.id}</span>
              <span className="auto-run-duration">{formatDuration(run)}</span>
            </summary>
            <div className="auto-run-body">
              {run.error && <div className="auto-error">{run.error}</div>}
              {run.summary && <div className="auto-summary">{run.summary}</div>}
              {run.worktree_branch && (
                <div className="auto-branch">branch · {run.worktree_branch}</div>
              )}
              <div className="auto-run-actions">
                <button
                  className="btn btn-small"
                  onClick={() => onLoadArtifacts(run.id)}
                  title="Show the worktree diff and the artifact"
                >
                  Worktree Diff / Artifact
                </button>
                {run.status === 'waiting_approval' && run.session_id && (
                  <button
                    className="btn btn-small"
                    onClick={() => onReviewSession(run.session_id)}
                    title="Open this background session to approve or reject the pending tool"
                  >
                    Review Approval
                  </button>
                )}
                {(run.status === 'queued' ||
                  run.status === 'running' ||
                  run.status === 'waiting_approval') && (
                  <button
                    className="btn btn-small btn-reject"
                    onClick={() => onCancel(run.id)}
                  >
                    Cancel
                  </button>
                )}
              </div>
              {artifact && (
                <pre className="auto-artifact">
                  {artifact.diff || artifact.summary || 'No diff recorded.'}
                </pre>
              )}
            </div>
          </details>
        )
      })}
    </div>
  )
}

function JobRow({
  job,
  runs,
  artifacts,
  projects,
  busy,
  expanded,
  highlightedRunId,
  onToggleExpand,
  onRunNow,
  onPause,
  onResume,
  onDelete,
  onRefreshRuns,
  onLoadArtifacts,
  onCancel,
  onReviewSession,
}: {
  job: AutomationJob
  runs: AutomationRun[]
  artifacts: Record<string, unknown>
  projects: Project[]
  busy: boolean
  expanded: boolean
  highlightedRunId?: string
  onToggleExpand: (jobId: string) => void
  onRunNow: (jobId: string) => void
  onPause: (jobId: string) => void
  onResume: (jobId: string) => void
  onDelete: (jobId: string) => void
  onRefreshRuns: (jobId: string) => void
  onLoadArtifacts: (runId: string) => void
  onCancel: (runId: string) => void
  onReviewSession: (sessionId: string) => void
}): JSX.Element {
  const project = projects.find((item) => item.id === job.project_id)

  const toggle = (): void => {
    onToggleExpand(job.id)
    if (!expanded) onRefreshRuns(job.id)
  }

  return (
    <div className="auto-job">
      <div className="auto-job-head">
        <button className="auto-job-name" onClick={toggle}>
          <span className="auto-caret">
            <ChevronIcon size={13} open={expanded} />
          </span>
          {job.name || job.id}
        </button>
        <StatusBadge status={job.status} />
      </div>
      <div className="auto-job-meta">
        <span>{triggerSummary(job)}</span>
        <span>{project ? project.name : 'no workspace'}</span>
        <span>{job.profile_id || 'default profile'}</span>
      </div>
      <div className="auto-job-actions">
        <button className="btn btn-small" disabled={busy} onClick={() => onRunNow(job.id)}>
          Run Now
        </button>
        {job.status === 'paused' ? (
          <button className="btn btn-small" disabled={busy} onClick={() => onResume(job.id)}>
            Resume
          </button>
        ) : (
          <button className="btn btn-small" disabled={busy} onClick={() => onPause(job.id)}>
            Pause
          </button>
        )}
        <button
          className="btn btn-small btn-reject"
          disabled={busy}
          onClick={() => onDelete(job.id)}
          title="Delete this automation"
        >
          Delete
        </button>
      </div>
      {expanded && (
        <RunHistory
          job={job}
          runs={runs}
          artifacts={artifacts}
          highlightedRunId={highlightedRunId}
          onRefresh={onRefreshRuns}
          onLoadArtifacts={onLoadArtifacts}
          onCancel={onCancel}
          onReviewSession={onReviewSession}
        />
      )}
    </div>
  )
}

function NewAutomationForm({
  projects,
  profiles,
  busy,
  onSubmit,
  onCancel,
}: {
  projects: Project[]
  profiles: { id: string; label: string }[]
  busy: boolean
  onSubmit: (payload: AutomationJobCreatePayload) => void
  onCancel: () => void
}): JSX.Element {
  const [name, setName] = useState('')
  const [projectId, setProjectId] = useState(projects[0]?.id ?? '')
  const [prompt, setPrompt] = useState('')
  const [profileId, setProfileId] = useState(profiles[0]?.id ?? '')
  const [triggerType, setTriggerType] = useState<AutomationTriggerType>('manual')
  const [cron, setCron] = useState('0 3 * * *')
  const [intervalSeconds, setIntervalSeconds] = useState(3600)
  const [watchPath, setWatchPath] = useState('')
  const [readFiles, setReadFiles] = useState(true)
  const [writeFiles, setWriteFiles] = useState(false)
  const [executeCommands, setExecuteCommands] = useState(false)
  const [desktopControl, setDesktopControl] = useState(false)
  const [useWorktree, setUseWorktree] = useState(true)
  const [timeoutMinutes, setTimeoutMinutes] = useState(30)

  const submit = (): void => {
    const trimmedName = name.trim()
    const trimmedPrompt = prompt.trim()
    if (!trimmedName || !trimmedPrompt) return
    const triggerConfig: Record<string, unknown> = {}
    if (triggerType === 'cron') triggerConfig.cron = cron.trim()
    if (triggerType === 'interval') triggerConfig.seconds = Number(intervalSeconds)
    if (triggerType === 'file_watch') triggerConfig.path = watchPath.trim()
    onSubmit({
      name: trimmedName,
      project_id: projectId,
      prompt: trimmedPrompt,
      profile_id: profileId,
      trigger_type: triggerType,
      trigger_config: triggerConfig,
      permissions: {
        read_files: readFiles,
        write_files: writeFiles,
        execute_commands: executeCommands,
        desktop_control: desktopControl,
        use_worktree: useWorktree,
      },
      timeout_minutes: Number(timeoutMinutes),
      max_retries: 0,
    })
  }

  return (
    <div className="auto-form">
      <div className="auto-form-row">
        <label className="auto-field">
          <span>Name</span>
          <input
            className="auto-input"
            placeholder="Nightly test report"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label className="auto-field">
          <span>Workspace</span>
          <select
            className="auto-input"
            value={projectId}
            onChange={(event) => setProjectId(event.target.value)}
          >
            <option value="">No workspace</option>
            {projects.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </select>
        </label>
        <label className="auto-field">
          <span>Model profile</span>
          <select
            className="auto-input"
            value={profileId}
            onChange={(event) => setProfileId(event.target.value)}
          >
            {profiles.map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <label className="auto-field auto-field-block">
        <span>Prompt</span>
        <textarea
          className="auto-input auto-textarea"
          placeholder="Run the test suite and report the result."
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
        />
      </label>

      <div className="auto-form-row">
        <label className="auto-field">
          <span>Trigger</span>
          <select
            className="auto-input"
            value={triggerType}
            onChange={(event) =>
              setTriggerType(event.target.value as AutomationTriggerType)
            }
          >
            <option value="manual">manual</option>
            <option value="cron">cron</option>
            <option value="interval">interval</option>
            <option value="file_watch">file watch</option>
          </select>
        </label>
        {triggerType === 'cron' && (
          <label className="auto-field">
            <span>Cron expression</span>
            <input
              className="auto-input"
              placeholder="0 3 * * *"
              value={cron}
              onChange={(event) => setCron(event.target.value)}
            />
          </label>
        )}
        {triggerType === 'interval' && (
          <label className="auto-field">
            <span>Every (seconds)</span>
            <input
              className="auto-input"
              type="number"
              min={1}
              value={intervalSeconds}
              onChange={(event) => setIntervalSeconds(Number(event.target.value))}
            />
          </label>
        )}
        {triggerType === 'file_watch' && (
          <label className="auto-field">
            <span>Watch folder</span>
            <input
              className="auto-input"
              placeholder="C:\\path\\to\\watch"
              value={watchPath}
              onChange={(event) => setWatchPath(event.target.value)}
            />
          </label>
        )}
        <label className="auto-field">
          <span>Timeout (minutes)</span>
          <input
            className="auto-input"
            type="number"
            min={1}
            max={1440}
            value={timeoutMinutes}
            onChange={(event) => setTimeoutMinutes(Number(event.target.value))}
          />
        </label>
      </div>

      <div className="auto-permissions">
        <div className="auto-form-label">Permissions</div>
        <label className="auto-check">
          <input
            type="checkbox"
            checked={readFiles}
            onChange={(event) => setReadFiles(event.target.checked)}
          />
          <span>Read files</span>
        </label>
        <label className="auto-check">
          <input
            type="checkbox"
            checked={writeFiles}
            onChange={(event) => setWriteFiles(event.target.checked)}
          />
          <span>Write files</span>
        </label>
        <label className="auto-check">
          <input
            type="checkbox"
            checked={executeCommands}
            onChange={(event) => setExecuteCommands(event.target.checked)}
          />
          <span>Execute commands</span>
        </label>
        <label className="auto-check">
          <input
            type="checkbox"
            checked={desktopControl}
            onChange={(event) => setDesktopControl(event.target.checked)}
          />
          <span>Desktop control</span>
        </label>
        <label className="auto-check">
          <input
            type="checkbox"
            checked={useWorktree}
            disabled={!writeFiles}
            onChange={(event) => setUseWorktree(event.target.checked)}
          />
          <span>Run edits in a git worktree</span>
        </label>
      </div>

      <div className="auto-form-note">
        A background job runs unattended. It never auto-approves a sensitive
        action — it pauses and notifies you instead.
      </div>

      <div className="auto-form-actions">
        <button className="btn btn-small" disabled={busy} onClick={submit}>
          Create automation
        </button>
        <button className="btn btn-small btn-reject" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  )
}

export function AutomationsPanel(): JSX.Element {
  const jobs = useAgentStore((s) => s.automationJobs)
  const runs = useAgentStore((s) => s.automationRuns)
  const notifications = useAgentStore((s) => s.automationNotifications)
  const artifacts = useAgentStore((s) => s.automationArtifacts)
  const status = useAgentStore((s) => s.automationSchedulerStatus)
  const busy = useAgentStore((s) => s.automationBusy)
  const projects = useAgentStore((s) => s.projects)
  const profiles = useAgentStore((s) => s.profiles)
  const refreshAutomations = useAgentStore((s) => s.refreshAutomations)
  const createAutomationJob = useAgentStore((s) => s.createAutomationJob)
  const pauseAutomationJob = useAgentStore((s) => s.pauseAutomationJob)
  const resumeAutomationJob = useAgentStore((s) => s.resumeAutomationJob)
  const deleteAutomationJob = useAgentStore((s) => s.deleteAutomationJob)
  const runAutomationJobNow = useAgentStore((s) => s.runAutomationJobNow)
  const cancelAutomationRun = useAgentStore((s) => s.cancelAutomationRun)
  const refreshAutomationRuns = useAgentStore((s) => s.refreshAutomationRuns)
  const loadAutomationArtifacts = useAgentStore((s) => s.loadAutomationArtifacts)
  const acknowledgeAutomationNotification = useAgentStore(
    (s) => s.acknowledgeAutomationNotification,
  )
  const selectSession = useAgentStore((s) => s.selectSession)
  const setView = useAgentStore((s) => s.setView)
  const [adding, setAdding] = useState(false)
  const [expandedJobs, setExpandedJobs] = useState<Record<string, boolean>>({})
  const [highlightedRunId, setHighlightedRunId] = useState<string>('')

  useEffect(() => {
    void refreshAutomations()
  }, [refreshAutomations])

  const inspectRun = (jobId: string, runId: string): void => {
    setExpandedJobs((prev) => ({ ...prev, [jobId]: true }))
    if (runId) setHighlightedRunId(runId)
    void refreshAutomationRuns(jobId)
    if (runId) void loadAutomationArtifacts(runId)
  }

  const reviewSession = (sessionId: string): void => {
    void selectSession(sessionId).then(() => setView('chat'))
  }

  return (
    <section className="auto-panel">
      <div className="auto-panel-head">
        <h2>Automations</h2>
        <div className="auto-panel-head-actions">
          <button className="btn btn-small" onClick={() => void refreshAutomations()}>
            Refresh
          </button>
          <button
            className="btn btn-small"
            onClick={() => setAdding(!adding)}
            title="Create a background automation"
          >
            {adding ? 'Cancel' : 'New Automation'}
          </button>
        </div>
      </div>

      <div className="auto-scheduler-status">
        <span>
          scheduler {status?.running ? 'running' : 'stopped'} · {status?.jobs ?? 0} jobs ·{' '}
          {status?.active_runs ?? 0} active runs
        </span>
        <span>
          queue {status?.queue_depth ?? 0} · interactive {status?.active_interactive ?? 0} ·
          background {status?.active_background ?? 0}
        </span>
      </div>

      <NotificationStrip
        notifications={notifications}
        onInspectRun={inspectRun}
        onAcknowledge={(id) => void acknowledgeAutomationNotification(id)}
      />

      {adding && (
        <NewAutomationForm
          projects={projects}
          profiles={profiles}
          busy={busy}
          onSubmit={(payload) => {
            void createAutomationJob(payload).then((ok) => {
              if (ok) setAdding(false)
            })
          }}
          onCancel={() => setAdding(false)}
        />
      )}

      <div className="auto-job-list">
        {jobs.length === 0 && (
          <div className="auto-empty">No automation yet — create one to run a job in the background.</div>
        )}
        {jobs.map((job) => (
          <JobRow
            key={job.id}
            job={job}
            runs={runs[job.id] ?? []}
            artifacts={artifacts}
            projects={projects}
            busy={busy}
            expanded={Boolean(expandedJobs[job.id])}
            highlightedRunId={highlightedRunId}
            onToggleExpand={(jobId) =>
              setExpandedJobs((prev) => ({ ...prev, [jobId]: !prev[jobId] }))
            }
            onRunNow={(jobId) => void runAutomationJobNow(jobId)}
            onPause={(jobId) => void pauseAutomationJob(jobId)}
            onResume={(jobId) => void resumeAutomationJob(jobId)}
            onDelete={(jobId) => void deleteAutomationJob(jobId)}
            onRefreshRuns={(jobId) => void refreshAutomationRuns(jobId)}
            onLoadArtifacts={(runId) => void loadAutomationArtifacts(runId)}
            onCancel={(runId) => void cancelAutomationRun(runId)}
            onReviewSession={reviewSession}
          />
        ))}
      </div>
    </section>
  )
}
