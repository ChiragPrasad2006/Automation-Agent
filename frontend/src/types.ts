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
  enabled_packs?: string[]
  loaded_skills?: string[]
  dynamic_discovery_enabled?: boolean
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
  | 'reasoning.delta'
  | 'token.delta'
  | 'tool.proposed'
  | 'approval.required'
  | 'tool.executed'
  | 'run.completed'
  | 'run.failed'
  | 'run.cancelled'
  | 'run.resumed'
  | 'checkpoint.created'
  | 'pack.enabled'
  | 'skill.loaded'
  | 'mcp.server_status'
  | 'desktop.status'
  | 'automation.job_status'
  | 'automation.run_update'
  | 'automation.notification'
  | 'agent.workflow_started'
  | 'agent.specialist_started'
  | 'agent.specialist_completed'
  | 'agent.workflow_completed'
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
  kind: 'diff' | 'command' | 'text' | 'error' | 'desktop'
  path?: string
  diff?: string
  command?: string
  cwd?: string
  timeout?: number
  interpreter?: string
  content?: string
  message?: string
  lines_changed?: number
  action?: string
  target_window?: string
  selector?: Record<string, string>
  coordinates?: Record<string, number>
  text?: string
  keys?: string[]
  button?: string
  clicks?: number
  direction?: string
  amount?: number
  press_enter?: boolean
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
  reasoning?: string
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
    /** Phase 4 — set when the pending call is an MCP tool. */
    server_id?: string | null
    mcp_tool_name?: string | null
  } | null
  error: string | null
}

/* ------------------------------------------------------------- Phase 3 */

export type SkillScope = 'global' | 'project' | 'session'

export interface SkillMetadata {
  name: string
  description: string
  scope: SkillScope
  tags: string[]
  recommended_packs: string[]
  path: string
  score?: number
  summary?: string
  instructions?: string
}

export interface CapabilityPack {
  name: string
  description: string
  tools: string[]
  always_loaded: boolean
  enabled: boolean
  keywords: string[]
  tool_count?: number
}

export interface TokenBreakdown {
  core_prompt: number
  project_metadata: number
  skills: number
  tool_schemas: number
  history: number
  total: number
  max_context: number
  utilization_percent: number
}

export interface ContextPreview {
  session_id: string
  system_prompt: string
  tool_schemas: Array<{
    name: string
    description: string
    parameters: Record<string, unknown>
  }>
  active_packs: string[]
  enabled_packs: string[]
  loaded_skills: string[]
  skills: SkillMetadata[]
  trimmed_messages: number
  estimated_tokens: number
  tokens: TokenBreakdown
  token_breakdown: TokenBreakdown
  dynamic_discovery_enabled: boolean
}

/* ------------------------------------------------------------- Phase 4 */

export type McpTransport = 'stdio' | 'http'

export type McpServerStatus = 'disconnected' | 'connecting' | 'connected' | 'error'

/** The per-tool override of a server's defaults. */
export interface McpToolOverride {
  enabled: boolean
  tier: number | null
}

export interface McpTool {
  server_id: string
  mcp_tool_name: string
  namespaced_name: string
  description: string
  input_schema: Record<string, unknown>
  enabled: boolean
  tier: number
  registered?: boolean
}

export interface McpServer {
  server_id: string
  name: string
  transport: McpTransport
  command: string
  args: string[]
  url: string
  /** The masked environment-variable references — never the values. */
  env_refs: string[]
  headers_env_refs: string[]
  enabled: boolean
  default_tier: number
  project_ids: string[]
  tool_overrides: Record<string, McpToolOverride>
  status: McpServerStatus
  last_error: string
  connected_at: string
  tool_count: number
  enabled_tool_count: number
  pack: string
}

export interface McpServerListResponse {
  servers: McpServer[]
  count: number
}

export interface McpServerToolsResponse {
  server_id: string
  tools: McpTool[]
  count: number
}

export interface McpLifecycleResponse {
  server_id: string
  status: McpServerStatus
  last_error: string
  tool_count?: number
  connected_at?: string
}

/** The body of the "Add MCP Server" form. */
export interface McpServerCreatePayload {
  server_id: string
  name: string
  transport: McpTransport
  command: string
  args: string[]
  url: string
  env_refs: string[]
  headers_env_refs: string[]
  enabled: boolean
  default_tier: number
}

/** The body of a server update (every field is optional). */
export interface McpServerUpdatePayload {
  name?: string
  transport?: McpTransport
  command?: string
  args?: string[]
  url?: string
  env_refs?: string[]
  headers_env_refs?: string[]
  enabled?: boolean
  default_tier?: number
  tool_overrides?: Record<string, McpToolOverride>
}

/* ------------------------------------------------------------- Phase 5 */

export type DesktopStateStatus = 'stopped' | 'starting' | 'running' | 'killed' | 'error'

export interface DesktopStatus {
  status: DesktopStateStatus
  running: boolean
  killed: boolean
  pid: number | null
  port: number
  dry_run: boolean
  hotkey_active?: boolean
  error: string | null
}

/* ------------------------------------------------------------- Phase 6 */

export type AutomationTriggerType = 'cron' | 'interval' | 'file_watch' | 'manual'

export type AutomationJobStatus = 'active' | 'paused' | 'disabled'

export type AutomationRunStatus =
  | 'queued'
  | 'running'
  | 'waiting_approval'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'deferred'

/** The least-privilege permissions of a background job. */
export interface AutomationPermissions {
  read_files: boolean
  write_files: boolean
  execute_commands: boolean
  desktop_control: boolean
  use_worktree: boolean
}

export interface AutomationJob {
  id: string
  name: string
  project_id: string
  prompt: string
  profile_id: string
  trigger_type: AutomationTriggerType
  trigger_config: Record<string, unknown>
  status: AutomationJobStatus
  permissions: AutomationPermissions
  timeout_minutes: number
  max_retries: number
  last_run_at: string
  created_at: string
  updated_at: string
}

export interface AutomationRun {
  id: string
  job_id: string
  status: AutomationRunStatus
  session_id: string
  project_id: string
  profile_id: string
  attempt: number
  error: string
  summary: string
  artifact_path: string
  worktree_path: string
  worktree_branch: string
  started_at: string
  finished_at: string
  created_at: string
  updated_at: string
}

export interface AutomationNotification {
  id: string
  job_id: string
  run_id: string
  kind: string
  severity: string
  title: string
  message: string
  acknowledged: boolean
  created_at: string
}

/** The status of the persistent scheduler and the resource scheduler. */
export interface AutomationSchedulerStatus {
  running: boolean
  jobs: number
  active_runs: number
  watchers: number
  queue_depth: number
  active_interactive: number
  active_background: number
  resource_scheduler: Record<string, unknown>
}

/** The body of the "New Automation" form. */
export interface AutomationJobCreatePayload {
  name: string
  project_id: string
  prompt: string
  profile_id: string
  trigger_type: AutomationTriggerType
  trigger_config: Record<string, unknown>
  permissions: AutomationPermissions
  timeout_minutes: number
  max_retries: number
}

/** The artifact of one automation run (summary, diff and tool logs). */
export interface AutomationArtifact {
  run_id?: string
  job_id?: string
  status?: string
  summary?: string
  diff?: string
  error?: string
  logs?: Array<Record<string, unknown>>
  worktree_path?: string
  worktree_branch?: string
  [key: string]: unknown
}

/* ------------------------------------------------------------- Phase 7 */

/** How a run is executed. */
export type WorkflowMode = 'single' | 'multi_agent'

/** One specialist profile of the multi-agent workflow. */
export interface AgentProfile {
  id: string
  label: string
  profile_id: string
  allowed_packs: string[]
  system_role_prompt: string
  enabled: boolean
}

/** The kind of a durable project fact. */
export type MemoryCategory = 'architecture' | 'convention' | 'known_issue' | 'decision'

/** The approval state of a durable project fact. */
export type MemoryStatus = 'approved' | 'proposed'

/** One durable project fact. */
export interface MemoryFact {
  id: string
  project_id: string
  category: MemoryCategory
  title: string
  content: string
  status: MemoryStatus
  created_at: string
  updated_at: string
}

/** A stored secret — only the name and the mask ever reach the client. */
export interface SecretEntry {
  name: string
  masked: string
  stored: boolean
}

/** The per-profile telemetry averages. */
export interface TelemetryProfile {
  profile_id: string
  provider: string
  runs: number
  successes: number
  failures: number
  success_rate: number
  avg_ttft_ms: number
  avg_tokens_per_sec: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  tool_calls: number
  peak_vram_mb: number
  workflow_modes: string[]
}

/** The telemetry summary of every model profile. */
export interface TelemetrySummary {
  profiles: TelemetryProfile[]
  count: number
  total_runs: number
  total_successes: number
  success_rate: number
  total_prompt_tokens: number
  total_completion_tokens: number
  current_vram_mb: number
  vram?: VramSnapshot
}

/** The result of a session compaction. */
export interface CompactionResult {
  session_id: string
  compacted: boolean
  reason?: string
  source?: string
  summary: string
  compacted_messages?: number
  deleted_messages?: number
  kept_messages?: number
  message_count: number
}

/** One step of a multi-agent workflow (shown in the chat timeline). */
export interface SpecialistStep {
  specialist: string
  profileId: string
  status: 'running' | 'completed' | 'failed'
  isLocal: boolean
}
