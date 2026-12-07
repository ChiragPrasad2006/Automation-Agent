/** Wire types shared by the API client, the WS client and the store. */

export type RunStatus =
  | 'IDLE'
  | 'RUNNING'
  | 'WAITING_APPROVAL'
  | 'COMPLETED'
  | 'CANCELLED'
  | 'FAILED'

export interface SessionSummary {
  id: string
  title: string
  profile_id: string
  project_id: string
  created_at: string
  updated_at: string
}

export interface ChatMessage {
  id: string
  session_id: string
  run_id: string
  seq: number
  role: 'user' | 'assistant' | 'tool' | 'system'
  content: string
  name: string
  tool_call_id: string
  tool_calls: ToolCallPayload[]
  created_at: string
}

export interface ToolCallPayload {
  id: string
  name: string
  arguments: Record<string, unknown>
}

export interface ModelProfile {
  id: string
  label: string
  kind: string
  is_local: boolean
  model: string
  ctx_size: number | null
  kv_cache: string | null
  configured: boolean
  model_path: string
  server_path: string
  base_url: string
  active: boolean
  circuit_breaker: {
    state: 'closed' | 'open' | 'half_open'
    failures: number
    threshold: number
    cooldown_seconds: number
  }
}

export interface VramSnapshot {
  available: boolean
  error: string | null
  gpus: Array<{
    index: number
    name: string
    used_mb: number
    free_mb: number
    total_mb: number
    utilization_percent: number
  }>
  used_mb: number
  free_mb: number
  total_mb: number
  utilization_percent: number
}

export type AgentEventType =
  | 'run.started'
  | 'step.started'
  | 'token.delta'
  | 'tool.proposed'
  | 'approval.required'
  | 'tool.executed'
  | 'run.completed'
  | 'run.failed'
  | 'run.cancelled'
  | 'run.resumed'
  | 'checkpoint.created'
  | 'vram.update'
  | 'ws.connected'
  | 'ws.ping'

export interface AgentEvent {
  type: AgentEventType
  run_id: string
  timestamp: string
  payload: Record<string, any>
}

/** The four formal permission tiers. */
export type PermissionTier = 0 | 1 | 2 | 3

export const TIER_LABELS: Record<PermissionTier, string> = {
  0: 'Tier 0 Read',
  1: 'Tier 1 Modify',
  2: 'Tier 2 Execute',
  3: 'Tier 3 Sensitive',
}

/** The pre-approval payload attached to a pending tool call. */
export interface ApprovalPreview {
  kind: 'diff' | 'command' | 'text' | 'error'
  path?: string
  diff?: string
  command?: string
  cwd?: string
  timeout?: number
  interpreter?: string
  content?: string
  message?: string
  lines_changed?: number
}

export interface ProjectTier {
  tier: PermissionTier
  label: string
  requires_approval: boolean
}

export interface ProjectPythonEnv {
  interpreter: string
  version: string
  source: string
}

export interface ProjectSummary {
  languages?: string[]
  frameworks?: string[]
  git_branch?: string
  is_git_repo?: boolean
  python_env?: ProjectPythonEnv
  instructions_file?: string
  [key: string]: unknown
}

export interface Project {
  id: string
  name: string
  root: string
  summary: ProjectSummary
  settings: Record<string, unknown>
  permissions: Record<string, unknown>
  languages: string[]
  frameworks: string[]
  git_branch: string
  is_git_repo: boolean
  python_env: ProjectPythonEnv
  tiers: Record<string, ProjectTier>
  created_at: string
  updated_at: string
}

export interface Checkpoint {
  id: string
  project_id: string
  run_id: string
  label: string
  commit_sha: string
  files: string[]
  created_at: string
}

export interface ToolCard {
  id: string
  name: string
  arguments: Record<string, unknown>
  result: unknown
  status: 'proposed' | 'ok' | 'error' | 'rejected'
  tier: number
  description?: string
}

export interface TimelineEntry {
  id: string
  role: 'user' | 'assistant' | 'tool' | 'system'
  content: string
  toolCards: ToolCard[]
}

export interface PersistedAgentState {
  run_id: string
  session_id: string
  profile_id: string
  status: RunStatus
  step: number
  max_steps: number
  pending_approval: {
    tool_call: ToolCallPayload
    tier: number
    requested_at: string
    preview?: ApprovalPreview | null
  } | null
  error: string | null
}
