/** Typed REST client for the Phase 1 backend. */

import { apiUrl } from '../config/env'
import type {
  AgentProfile,
  AutomationArtifact,
  AutomationJob,
  AutomationJobCreatePayload,
  AutomationNotification,
  AutomationRun,
  AutomationSchedulerStatus,
  CapabilityPack,
  Checkpoint,
  ChatMessage,
  CompactionResult,
  ContextPreview,
  DesktopStatus,
  McpLifecycleResponse,
  McpServer,
  McpServerCreatePayload,
  McpServerListResponse,
  McpServerToolsResponse,
  McpServerUpdatePayload,
  MemoryCategory,
  MemoryFact,
  MemoryStatus,
  ModelProfile,
  PersistedAgentState,
  Project,
  SecretEntry,
  SessionSummary,
  SkillMetadata,
  TelemetrySummary,
  VramSnapshot,
  WorkflowMode,
} from '../types'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(apiUrl(path), {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (body && typeof body.detail === 'string') detail = body.detail
    } catch {
      /* keep the status text */
    }
    throw new Error(detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export interface HealthResponse {
  status: string
  version: string
  host: string
  port: number
  default_profile: string
}

export interface ModelsResponse {
  default_profile: string
  profiles: ModelProfile[]
}

export interface StartRunResponse {
  run_id: string
  session_id: string
  status: string
  profile_id: string
  workflow_mode: string
}

export const apiClient = {
  health: () => request<HealthResponse>('/api/health'),

  vram: () => request<VramSnapshot>('/api/telemetry/vram'),

  listModels: () => request<ModelsResponse>('/api/models'),

  switchModel: (profileId: string) =>
    request<{ switched: boolean; profile_id: string; label: string }>('/api/models/switch', {
      method: 'POST',
      body: JSON.stringify({ profile_id: profileId }),
    }),

  listSessions: (projectId = '') =>
    request<{ sessions: SessionSummary[]; count: number }>(
      projectId ? `/api/sessions?project_id=${encodeURIComponent(projectId)}` : '/api/sessions',
    ),

  createSession: (title = 'New chat', projectId = '') =>
    request<SessionSummary>('/api/sessions', {
      method: 'POST',
      body: JSON.stringify({ title, project_id: projectId }),
    }),

  renameSession: (sessionId: string, title: string) =>
    request<SessionSummary>(`/api/sessions/${sessionId}`, {
      method: 'PATCH',
      body: JSON.stringify({ title }),
    }),

  deleteSession: (sessionId: string) =>
    request<{ deleted: boolean }>(`/api/sessions/${sessionId}`, { method: 'DELETE' }),

  listMessages: (sessionId: string) =>
    request<{ messages: ChatMessage[]; count: number }>(`/api/sessions/${sessionId}/messages`),

  getSessionState: async (sessionId: string): Promise<PersistedAgentState | null> => {
    const response = await fetch(apiUrl(`/api/sessions/${sessionId}/state`), {
      headers: { 'Content-Type': 'application/json' },
    })
    if (response.status === 404) return null
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
    return (await response.json()) as PersistedAgentState
  },

  startRun: (sessionId: string, message: string, profileId = '', workflowMode: WorkflowMode = 'single') =>
    request<StartRunResponse>('/api/runs', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        message,
        profile_id: profileId,
        workflow_mode: workflowMode,
      }),
    }),

  approveRun: (runId: string) =>
    request<{ run_id: string; status: string }>(`/api/runs/${runId}/approve`, { method: 'POST' }),

  rejectRun: (runId: string, reason = '') =>
    request<{ run_id: string; status: string }>(`/api/runs/${runId}/reject`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  cancelRun: (runId: string) =>
    request<{ run_id: string; status: string }>(`/api/runs/${runId}/cancel`, { method: 'POST' }),

  listProjects: () => request<{ projects: Project[]; count: number }>('/api/projects'),

  createProject: (root: string, name = '') =>
    request<Project>('/api/projects', {
      method: 'POST',
      body: JSON.stringify({ root, name }),
    }),

  getProject: (projectId: string) => request<Project>(`/api/projects/${projectId}`),

  deleteProject: (projectId: string) =>
    request<{ deleted: boolean }>(`/api/projects/${projectId}`, { method: 'DELETE' }),

  rescanProject: (projectId: string) =>
    request<Project>(`/api/projects/${projectId}/rescan`, { method: 'POST' }),

  updateProjectSettings: (
    projectId: string,
    settings: {
      name?: string
      python_interpreter?: string
      secret_allowlist?: string[]
      env_overrides?: Record<string, string>
      tool_tiers?: Record<string, number>
      auto_approve?: string[]
      denied?: string[]
    },
  ) =>
    request<Project>(`/api/projects/${projectId}/settings`, {
      method: 'PATCH',
      body: JSON.stringify(settings),
    }),

  listCheckpoints: (projectId: string) =>
    request<{ checkpoints: Checkpoint[]; count: number }>(`/api/projects/${projectId}/checkpoints`),

  rollbackCheckpoint: (projectId: string, checkpointId: string) =>
    request<{
      rolled_back: boolean
      checkpoint_id: string
      project_id: string
      restored_files: string[]
    }>(`/api/projects/${projectId}/checkpoints/${checkpointId}/rollback`, { method: 'POST' }),

  /* --------------------------------------------------------- Phase 3 */

  listSkills: (projectId = '') =>
    request<{
      skills: SkillMetadata[]
      count: number
      project_root: string
      global: SkillMetadata[]
      project: SkillMetadata[]
    }>(projectId ? `/api/skills?project_id=${encodeURIComponent(projectId)}` : '/api/skills'),

  getSkill: (name: string, projectId = '') =>
    request<SkillMetadata>(
      `/api/skills/${encodeURIComponent(name)}${
        projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
      }`,
    ),

  listPacks: (sessionId = '') =>
    request<{
      packs: CapabilityPack[]
      count: number
      enabled_packs: string[]
      loaded_skills?: string[]
      all_packs: string[]
    }>(sessionId ? `/api/tools/packs?session_id=${encodeURIComponent(sessionId)}` : '/api/tools/packs'),

  enablePack: (sessionId: string, packName: string) =>
    request<{
      session_id: string
      pack: string
      description: string
      tools: string[]
      enabled_packs: string[]
    }>(`/api/sessions/${sessionId}/packs`, {
      method: 'POST',
      body: JSON.stringify({ pack_name: packName }),
    }),

  loadSkill: (sessionId: string, skillName: string) =>
    request<{
      session_id: string
      skill: string
      scope: string
      summary: string
      loaded_skills: string[]
      instructions: string
    }>(`/api/sessions/${sessionId}/skills`, {
      method: 'POST',
      body: JSON.stringify({ skill_name: skillName }),
    }),

  contextPreview: (sessionId: string) =>
    request<ContextPreview>(`/api/sessions/${sessionId}/context-preview`),

  /* --------------------------------------------------------- Phase 4 */

  listMcpServers: () => request<McpServerListResponse>('/api/mcp/servers'),

  addMcpServer: (payload: McpServerCreatePayload) =>
    request<McpServer>('/api/mcp/servers', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateMcpServer: (serverId: string, payload: McpServerUpdatePayload) =>
    request<McpServer>(`/api/mcp/servers/${encodeURIComponent(serverId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteMcpServer: (serverId: string) =>
    request<{ deleted: boolean; server_id: string }>(
      `/api/mcp/servers/${encodeURIComponent(serverId)}`,
      { method: 'DELETE' },
    ),

  connectMcpServer: (serverId: string) =>
    request<McpLifecycleResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverId)}/connect`,
      { method: 'POST' },
    ),

  disconnectMcpServer: (serverId: string) =>
    request<McpLifecycleResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverId)}/disconnect`,
      { method: 'POST' },
    ),

  reconnectMcpServer: (serverId: string) =>
    request<McpLifecycleResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverId)}/reconnect`,
      { method: 'POST' },
    ),

  listMcpTools: (serverId: string) =>
    request<McpServerToolsResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverId)}/tools`,
    ),

  /* --------------------------------------------------------- Phase 5 */

  getDesktopStatus: () => request<DesktopStatus>('/api/desktop/status'),

  startDesktop: () => request<DesktopStatus>('/api/desktop/start', { method: 'POST' }),

  stopDesktop: () => request<DesktopStatus>('/api/desktop/stop', { method: 'POST' }),

  emergencyStopDesktop: () =>
    request<DesktopStatus>('/api/desktop/emergency-stop', { method: 'POST' }),

  resetDesktopKillSwitch: () =>
    request<DesktopStatus>('/api/desktop/reset-kill-switch', { method: 'POST' }),

  /* --------------------------------------------------------- Phase 6 */

  listAutomationJobs: () =>
    request<{ jobs: AutomationJob[]; count: number }>('/api/automations/jobs'),

  createAutomationJob: (payload: AutomationJobCreatePayload) =>
    request<AutomationJob>('/api/automations/jobs', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getAutomationJob: (jobId: string) =>
    request<{ job: AutomationJob; runs: AutomationRun[] }>(
      `/api/automations/jobs/${encodeURIComponent(jobId)}`,
    ),

  updateAutomationJob: (
    jobId: string,
    payload: Partial<AutomationJobCreatePayload>,
  ) =>
    request<AutomationJob>(`/api/automations/jobs/${encodeURIComponent(jobId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteAutomationJob: (jobId: string) =>
    request<{ deleted: boolean; job_id: string }>(
      `/api/automations/jobs/${encodeURIComponent(jobId)}`,
      { method: 'DELETE' },
    ),

  pauseAutomationJob: (jobId: string) =>
    request<AutomationJob>(`/api/automations/jobs/${encodeURIComponent(jobId)}/pause`, {
      method: 'POST',
    }),

  resumeAutomationJob: (jobId: string) =>
    request<AutomationJob>(`/api/automations/jobs/${encodeURIComponent(jobId)}/resume`, {
      method: 'POST',
    }),

  runAutomationJobNow: (jobId: string) =>
    request<AutomationRun>(`/api/automations/jobs/${encodeURIComponent(jobId)}/run-now`, {
      method: 'POST',
    }),

  listAutomationRuns: (jobId: string) =>
    request<{ job_id: string; runs: AutomationRun[]; count: number }>(
      `/api/automations/jobs/${encodeURIComponent(jobId)}/runs`,
    ),

  cancelAutomationRun: (runId: string) =>
    request<{ cancelled: boolean; run: AutomationRun }>(
      `/api/automations/runs/${encodeURIComponent(runId)}/cancel`,
      { method: 'POST' },
    ),

  getAutomationArtifacts: (runId: string) =>
    request<{
      run_id: string
      artifact_path: string
      artifact: AutomationArtifact | null
      summary: string
      diff: string
      error: string
    }>(`/api/automations/runs/${encodeURIComponent(runId)}/artifacts`),

  listAutomationNotifications: (unreadOnly = false) =>
    request<{
      notifications: AutomationNotification[]
      count: number
      unread_count: number
    }>(
      `/api/automations/notifications${unreadOnly ? '?unread_only=true' : ''}`,
    ),

  acknowledgeAutomationNotification: (notificationId: string) =>
    request<{ acknowledged: boolean; notification: AutomationNotification }>(
      `/api/automations/notifications/${encodeURIComponent(notificationId)}/ack`,
      { method: 'POST' },
    ),

  getAutomationSchedulerStatus: () =>
    request<AutomationSchedulerStatus>('/api/automations/scheduler/status'),

  cleanupAutomationWorktree: (runId: string, deleteBranch = false) =>
    request<{
      run_id: string
      removed: boolean
      worktree_path: string
      branch: string
      branch_deleted: boolean
    }>(`/api/automations/runs/${encodeURIComponent(runId)}/cleanup-worktree`, {
      method: 'POST',
      body: JSON.stringify({ delete_branch: deleteBranch }),
    }),

  /* --------------------------------------------------------- Phase 7 */

  listAgentProfiles: () =>
    request<{ profiles: AgentProfile[]; count: number }>('/api/agents/profiles'),

  updateAgentProfile: (profile: Partial<AgentProfile> & { id: string }) =>
    request<AgentProfile>('/api/agents/profiles', {
      method: 'PATCH',
      body: JSON.stringify(profile),
    }),

  listMemoryFacts: (projectId: string, status = '', category = '') => {
    const params = new URLSearchParams()
    if (status) params.set('status', status)
    if (category) params.set('category', category)
    const query = params.toString()
    return request<{ facts: MemoryFact[]; count: number; project_id: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/memory${query ? `?${query}` : ''}`,
    )
  },

  createMemoryFact: (
    projectId: string,
    fact: { title: string; content: string; category?: MemoryCategory; status?: MemoryStatus },
  ) =>
    request<MemoryFact>(`/api/projects/${encodeURIComponent(projectId)}/memory`, {
      method: 'POST',
      body: JSON.stringify(fact),
    }),

  updateMemoryFact: (
    projectId: string,
    factId: string,
    fact: Partial<{ title: string; content: string; category: MemoryCategory; status: MemoryStatus }>,
  ) =>
    request<MemoryFact>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/${encodeURIComponent(factId)}`,
      { method: 'PATCH', body: JSON.stringify(fact) },
    ),

  deleteMemoryFact: (projectId: string, factId: string) =>
    request<{ deleted: boolean; fact_id: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/${encodeURIComponent(factId)}`,
      { method: 'DELETE' },
    ),

  approveMemoryFact: (projectId: string, factId: string) =>
    request<MemoryFact>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/${encodeURIComponent(factId)}/approve`,
      { method: 'POST' },
    ),

  rejectMemoryFact: (projectId: string, factId: string) =>
    request<MemoryFact>(
      `/api/projects/${encodeURIComponent(projectId)}/memory/${encodeURIComponent(factId)}/reject`,
      { method: 'POST' },
    ),

  compactSession: (sessionId: string, keepRecent = 8, useModel = false) =>
    request<CompactionResult>(`/api/sessions/${encodeURIComponent(sessionId)}/compact`, {
      method: 'POST',
      body: JSON.stringify({ keep_recent: keepRecent, use_model: useModel }),
    }),

  listSecrets: () =>
    request<{ secrets: SecretEntry[]; count: number; mask: string }>('/api/settings/secrets'),

  putSecret: (name: string, value: string) =>
    request<{ name: string; masked: string; stored: boolean }>(
      `/api/settings/secrets/${encodeURIComponent(name)}`,
      { method: 'PUT', body: JSON.stringify({ value }) },
    ),

  deleteSecret: (name: string) =>
    request<{ name: string; deleted: boolean }>(
      `/api/settings/secrets/${encodeURIComponent(name)}`,
      { method: 'DELETE' },
    ),

  getTelemetrySummary: () => request<TelemetrySummary>('/api/telemetry/summary'),

  exportSettings: () => request<Record<string, unknown>>('/api/settings/export'),

  importSettings: (config: Record<string, unknown>) =>
    request<{ imported: Record<string, number>; secrets_imported: number }>(
      '/api/settings/import',
      { method: 'POST', body: JSON.stringify({ config }) },
    ),
}
