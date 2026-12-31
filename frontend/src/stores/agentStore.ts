/** Zustand store: sessions, run state, timeline and live telemetry. */

import { create, type StoreApi } from 'zustand'
import { apiClient } from '../services/apiClient'
import { resolveBackendBaseUrl } from '../config/env'
import { WsClient, type WsStatus } from '../services/wsClient'
import type {
  AgentEvent,
  AgentProfile,
  ApprovalPreview,
  AutomationArtifact,
  AutomationJob,
  AutomationJobCreatePayload,
  AutomationNotification,
  AutomationRun,
  AutomationSchedulerStatus,
  CapabilityPack,
  ChatMessage,
  Checkpoint,
  CompactionResult,
  ContextPreview,
  DesktopStateStatus,
  DesktopStatus,
  McpServer,
  McpServerCreatePayload,
  McpServerStatus,
  McpServerUpdatePayload,
  McpTool,
  MemoryCategory,
  MemoryFact,
  ModelProfile,
  PersistedAgentState,
  Project,
  SecretEntry,
  SessionSummary,
  SkillMetadata,
  SpecialistStep,
  TelemetrySummary,
  TimelineEntry,
  ToolCallPayload,
  ToolCard,
  VramSnapshot,
  WorkflowMode,
} from '../types'

interface PendingApproval {
  runId: string
  toolName: string
  arguments: Record<string, unknown>
  tier: number
  preview?: ApprovalPreview | null
  /** Phase 4 — set when the pending call is an MCP tool. */
  serverId?: string | null
  mcpToolName?: string | null
}

export type AppView =
  | 'chat'
  | 'models'
  | 'skills'
  | 'mcp'
  | 'automations'
  | 'settings'

interface AgentState {
  view: AppView
  setView: (view: AppView) => void
  sessions: SessionSummary[]
  activeSessionId: string
  messages: ChatMessage[]
  timeline: TimelineEntry[]
  profiles: ModelProfile[]
  activeProfileId: string
  defaultProfileId: string
  vram: VramSnapshot | null
  backendOnline: boolean
  backendStarting: boolean
  wsStatus: WsStatus
  runId: string
  runStatus: string
  pendingApproval: PendingApproval | null
  approvalBusy: boolean
  switchingProfile: boolean
  streamingText: string
  streamingReasoning: string
  error: string | null
  modelError: string | null
  clearError: () => void
  clearModelError: () => void

  // Phase 2 — workspaces
  projects: Project[]
  activeProjectId: string
  checkpoints: Checkpoint[]
  addingProject: boolean
  rollbackBusy: boolean

  // Phase 3 — capability packs, skills and the context preview
  packs: CapabilityPack[]
  enabledPacks: string[]
  skills: SkillMetadata[]
  loadedSkills: string[]
  contextPreview: ContextPreview | null
  contextPreviewOpen: boolean
  skillsBusy: boolean

  // Phase 4 — the MCP servers
  mcpServers: McpServer[]
  mcpTools: Record<string, McpTool[]>
  mcpBusy: boolean

  // Phase 5 — isolated Windows desktop controller
  desktopStatus: DesktopStatus
  desktopBusy: boolean

  // Phase 6 — the background automation subsystem
  automationJobs: AutomationJob[]
  automationRuns: Record<string, AutomationRun[]>
  automationNotifications: AutomationNotification[]
  automationUnreadCount: number
  automationSchedulerStatus: AutomationSchedulerStatus | null
  automationArtifacts: Record<string, AutomationArtifact | null>
  automationBusy: boolean

  // Phase 7 — the multi-agent workflow, the project memory, the secret
  // vault and the telemetry
  workflowMode: WorkflowMode
  setWorkflowMode: (mode: WorkflowMode) => void
  specialistSteps: SpecialistStep[]
  agentProfiles: AgentProfile[]
  memoryFacts: MemoryFact[]
  memoryBusy: boolean
  compactionResult: CompactionResult | null
  secrets: SecretEntry[]
  secretsBusy: boolean
  telemetry: TelemetrySummary | null
  settingsTab: 'memory' | 'agents' | 'secrets' | 'telemetry'
  setSettingsTab: (tab: 'memory' | 'agents' | 'secrets' | 'telemetry') => void

  bootstrap: () => Promise<void>
  selectSession: (sessionId: string) => Promise<void>
  newSession: () => Promise<void>
  deleteSession: (sessionId: string) => Promise<void>
  sendMessage: (text: string) => Promise<void>
  approve: () => Promise<void>
  reject: () => Promise<void>
  cancelRun: () => Promise<void>
  switchProfile: (profileId: string) => Promise<void>
  refreshVram: () => Promise<void>

  addProject: (root: string, name?: string) => Promise<void>
  selectProject: (projectId: string) => Promise<void>
  removeProject: (projectId: string) => Promise<void>
  rescanProject: (projectId: string) => Promise<void>
  refreshCheckpoints: (projectId?: string) => Promise<void>
  rollbackCheckpoint: (checkpointId: string) => Promise<void>

  refreshDiscovery: () => Promise<void>
  enablePack: (packName: string) => Promise<void>
  loadSkill: (skillName: string) => Promise<void>
  refreshContextPreview: () => Promise<void>
  setContextPreviewOpen: (open: boolean) => void

  refreshMcpServers: () => Promise<void>
  refreshMcpTools: (serverId: string) => Promise<void>
  addMcpServer: (payload: McpServerCreatePayload) => Promise<void>
  updateMcpServer: (serverId: string, payload: McpServerUpdatePayload) => Promise<void>
  deleteMcpServer: (serverId: string) => Promise<void>
  connectMcpServer: (serverId: string) => Promise<void>
  disconnectMcpServer: (serverId: string) => Promise<void>
  reconnectMcpServer: (serverId: string) => Promise<void>

  refreshDesktopStatus: () => Promise<void>
  toggleDesktop: () => Promise<void>
  emergencyStopDesktop: () => Promise<void>
  resetDesktopKillSwitch: () => Promise<void>

  refreshAutomations: () => Promise<void>
  createAutomationJob: (payload: AutomationJobCreatePayload) => Promise<boolean>
  pauseAutomationJob: (jobId: string) => Promise<void>
  resumeAutomationJob: (jobId: string) => Promise<void>
  deleteAutomationJob: (jobId: string) => Promise<void>
  runAutomationJobNow: (jobId: string) => Promise<void>
  cancelAutomationRun: (runId: string) => Promise<void>
  refreshAutomationRuns: (jobId: string) => Promise<void>
  loadAutomationArtifacts: (runId: string) => Promise<void>
  acknowledgeAutomationNotification: (notificationId: string) => Promise<void>

  /* --------------------------------------------------------- Phase 7 */
  refreshAgentProfiles: () => Promise<void>
  updateAgentProfile: (profile: Partial<AgentProfile> & { id: string }) => Promise<boolean>
  refreshMemoryFacts: () => Promise<void>
  createMemoryFact: (
    fact: { title: string; content: string; category?: MemoryCategory },
  ) => Promise<void>
  updateMemoryFact: (
    factId: string,
    fact: Partial<{ title: string; content: string; category: MemoryCategory }>,
  ) => Promise<void>
  approveMemoryFact: (factId: string) => Promise<void>
  rejectMemoryFact: (factId: string) => Promise<void>
  deleteMemoryFact: (factId: string) => Promise<void>
  compactSession: (useModel?: boolean) => Promise<void>
  refreshSecrets: () => Promise<void>
  setSecret: (name: string, value: string) => Promise<void>
  deleteSecret: (name: string) => Promise<void>
  refreshTelemetry: () => Promise<void>
  exportConfig: () => Promise<void>
  importConfig: () => Promise<void>
}

let wsClient: WsClient | null = null
let vramTimer: number | null = null
// Guards against React StrictMode's double effect invocation, which would
// otherwise open two WebSocket subscriptions for the same session.
let bootstrapPromise: Promise<void> | null = null
let timelineSeq = 0

function nextSeq(): number {
  timelineSeq += 1
  return timelineSeq
}

type SetState = StoreApi<AgentState>['setState']
type GetState = () => AgentState

/** Appends a timeline entry unless an entry with the same id already exists. */
function appendEntry(
  timeline: TimelineEntry[],
  entry: TimelineEntry,
): TimelineEntry[] {
  if (timeline.some((existing) => existing.id === entry.id)) {
    return timeline
  }
  return [...timeline, entry]
}

function flushStreamingToTimeline(
  timeline: TimelineEntry[],
  streamingText: string,
  runId: string,
  streamingReasoning = '',
): TimelineEntry[] {
  if (!streamingText && !streamingReasoning) return timeline
  return appendEntry(timeline, {
    id: `assistant-${runId}-${nextSeq()}`,
    role: 'assistant',
    content: streamingText,
    ...(streamingReasoning ? { reasoning: streamingReasoning } : {}),
    toolCards: [],
  })
}

function parseJsonSafe(raw: string): unknown {
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    return raw
  }
}

function inferToolStatus(parsedResult: unknown): ToolCard['status'] {
  if (parsedResult && typeof parsedResult === 'object') {
    const obj = parsedResult as Record<string, unknown>
    if (obj.rejected === true) return 'rejected'
    if (typeof obj.error === 'string' && obj.error.length > 0) return 'error'
  }
  return 'ok'
}

function buildTimelineFromHistory(
  messages: ChatMessage[],
  sessionState: PersistedAgentState | null,
): TimelineEntry[] {
  const proposedByCallId = new Map<string, ToolCallPayload>()
  const timeline: TimelineEntry[] = []

  for (const message of messages) {
    if (message.role === 'assistant' && message.tool_calls.length > 0) {
      for (const call of message.tool_calls) {
        if (call.id) proposedByCallId.set(call.id, call)
      }
      if (!message.content) {
        continue
      }
    }

    if (message.role === 'tool') {
      const parsedResult = parseJsonSafe(message.content)
      const matchedCall = message.tool_call_id
        ? proposedByCallId.get(message.tool_call_id)
        : undefined
      timeline.push({
        id: message.id,
        role: 'tool',
        content: '',
        toolCards: [
          {
            id: message.tool_call_id || message.id,
            name: message.name || matchedCall?.name || 'tool',
            arguments: matchedCall?.arguments ?? {},
            result: parsedResult,
            status: inferToolStatus(parsedResult),
            tier: 0,
          },
        ],
      })
      continue
    }

    timeline.push({
      id: message.id,
      role: message.role === 'system' ? 'system' : message.role,
      content: message.content,
      toolCards: [],
    })
  }

  if (
    sessionState &&
    sessionState.status === 'WAITING_APPROVAL' &&
    sessionState.pending_approval
  ) {
    const tc = sessionState.pending_approval.tool_call
    const cardId = tc.id || `${sessionState.run_id}:${tc.name}:pending`
    if (!timeline.some((entry) => entry.toolCards.some((c) => c.id === cardId))) {
      timeline.push({
        id: cardId,
        role: 'tool',
        content: '',
        toolCards: [
          {
            id: cardId,
            name: tc.name,
            arguments: tc.arguments ?? {},
            result: undefined,
            status: 'proposed',
            tier: sessionState.pending_approval.tier,
          },
        ],
      })
    }
  }

  return timeline
}

function toolCardFromEvent(event: AgentEvent): ToolCard | null {
  const payload = event.payload ?? {}
  const name = (payload.tool_name as string) ?? ''
  if (!name) return null
  const callId = (payload.tool_call_id as string) ?? ''
  return {
    id: callId || `${event.run_id}:${name}:${nextSeq()}`,
    name,
    arguments: (payload.arguments as Record<string, unknown>) ?? {},
    result: payload.result,
    status: event.type === 'tool.proposed' ? 'proposed' : 'ok',
    tier: (payload.tier as number) ?? 0,
    description: payload.description as string | undefined,
  }
}

export const useAgentStore = create<AgentState>((set, get) => ({
  view: 'chat',
  setView: (view) => set({ view }),
  sessions: [],
  activeSessionId: '',
  messages: [],
  timeline: [],
  profiles: [],
  activeProfileId: '',
  defaultProfileId: '',
  vram: null,
  backendOnline: false,
  backendStarting: false,
  wsStatus: 'idle',
  runId: '',
  runStatus: 'IDLE',
  pendingApproval: null,
  approvalBusy: false,
  switchingProfile: false,
  streamingText: '',
  streamingReasoning: '',
  error: null,
  modelError: null,
  clearError: () => set({ error: null }),
  clearModelError: () => set({ modelError: null }),

  projects: [],
  activeProjectId: '',
  checkpoints: [],
  addingProject: false,
  rollbackBusy: false,

  packs: [],
  enabledPacks: [],
  skills: [],
  loadedSkills: [],
  contextPreview: null,
  contextPreviewOpen: false,
  skillsBusy: false,

  mcpServers: [],
  mcpTools: {},
  mcpBusy: false,

  desktopStatus: {
    status: 'stopped',
    running: false,
    killed: false,
    pid: null,
    port: 8082,
    dry_run: false,
    hotkey_active: false,
    error: null,
  },
  desktopBusy: false,

  automationJobs: [],
  automationRuns: {},
  automationNotifications: [],
  automationUnreadCount: 0,
  automationSchedulerStatus: null,
  automationArtifacts: {},
  automationBusy: false,

  workflowMode: 'single',
  setWorkflowMode: (workflowMode) => set({ workflowMode, specialistSteps: [] }),
  specialistSteps: [],
  agentProfiles: [],
  memoryFacts: [],
  memoryBusy: false,
  compactionResult: null,
  secrets: [],
  secretsBusy: false,
  telemetry: null,
  settingsTab: 'memory',
  setSettingsTab: (settingsTab) => set({ settingsTab }),

  bootstrap: async () => {
    if (bootstrapPromise) return bootstrapPromise
    bootstrapPromise = (async () => {
    set({ backendStarting: true, error: null })
    try {
      // Inside the Tauri shell the backend listens on a dynamic port — wait
      // until the background launcher reports /api/health ready.
      await resolveBackendBaseUrl()
      const [health, models, projects] = await Promise.all([
        apiClient.health(),
        apiClient.listModels(),
        apiClient.listProjects(),
      ])
      const runningProfile = models.profiles.find((p) => p.active)?.id
      const defaultProfile = models.profiles.find((p) => p.id === models.default_profile)
      const fallbackCloud = models.profiles.find((p) => !p.is_local && p.configured)?.id
      const initialProfileId =
        runningProfile ??
        (defaultProfile?.configured ? models.default_profile : fallbackCloud ?? models.default_profile)
      const activeProjectId = projects.projects[0]?.id ?? ''
      // Prefer sessions that belong to the active workspace.
      const sessions = await apiClient.listSessions(activeProjectId)
      set({
        backendOnline: true,
        backendStarting: false,
        profiles: models.profiles,
        defaultProfileId: models.default_profile,
        activeProfileId: initialProfileId,
        sessions: sessions.sessions,
        projects: projects.projects,
        activeProjectId,
        error: null,
        modelError: null,
      })
      void health
      await get().refreshVram()
      void get().refreshDesktopStatus()
      void get().refreshAutomations()
      if (vramTimer === null) {
        vramTimer = window.setInterval(() => void get().refreshVram(), 5000)
      }
      const first = sessions.sessions[0]
      if (first) {
        await get().selectSession(first.id)
      } else {
        await get().newSession()
      }
    } catch (err) {
      set({
        backendOnline: false,
        backendStarting: false,
        error: err instanceof Error ? err.message : String(err),
      })
    }
    })().finally(() => {
      bootstrapPromise = null
    })
    return bootstrapPromise
  },

  selectSession: async (sessionId: string) => {
    wsClient?.close()
    wsClient = null
    const session = get().sessions.find((s) => s.id === sessionId)
    set({
      activeSessionId: sessionId,
      messages: [],
      timeline: [],
      runId: '',
      runStatus: 'IDLE',
      pendingApproval: null,
      approvalBusy: false,
      streamingText: '',
      streamingReasoning: '',
      enabledPacks: session?.enabled_packs ?? [],
      loadedSkills: session?.loaded_skills ?? [],
      contextPreview: null,
      specialistSteps: [],
      compactionResult: null,
    })
    try {
      const [{ messages }, sessionState] = await Promise.all([
        apiClient.listMessages(sessionId),
        apiClient.getSessionState(sessionId),
      ])
      const timeline = buildTimelineFromHistory(messages, sessionState)
      const pending =
        sessionState?.status === 'WAITING_APPROVAL' && sessionState.pending_approval
          ? {
              runId: sessionState.run_id,
              toolName: sessionState.pending_approval.tool_call.name,
              arguments: sessionState.pending_approval.tool_call.arguments ?? {},
              tier: sessionState.pending_approval.tier,
              preview: sessionState.pending_approval.preview ?? null,
              serverId: sessionState.pending_approval.server_id ?? null,
              mcpToolName: sessionState.pending_approval.mcp_tool_name ?? null,
            }
          : null
      // Keep the active workspace in sync with the session's own project.
      const session = get().sessions.find((s) => s.id === sessionId)
      set({
        messages,
        timeline,
        runId: sessionState?.run_id ?? '',
        runStatus: sessionState?.status ?? 'IDLE',
        pendingApproval: pending,
        activeProjectId: session?.project_id ?? get().activeProjectId,
      })
      if (session?.project_id) {
        await get().refreshCheckpoints(session.project_id)
      }
      await get().refreshDiscovery()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
    connectWs(sessionId, set, get)
  },

  newSession: async () => {
    try {
      const session = await apiClient.createSession('New chat', get().activeProjectId)
      set((state) => ({ sessions: [session, ...state.sessions] }))
      await get().selectSession(session.id)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  deleteSession: async (sessionId: string) => {
    try {
      await apiClient.deleteSession(sessionId)
      set((state) => ({ sessions: state.sessions.filter((s) => s.id !== sessionId) }))
      if (get().activeSessionId === sessionId) {
        const next = get().sessions[0]
        if (next) await get().selectSession(next.id)
        else await get().newSession()
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  sendMessage: async (text: string) => {
    const trimmed = text.trim()
    if (!trimmed) return
    const { activeSessionId, activeProfileId, profiles, runStatus, workflowMode } = get()
    if (!activeSessionId) return
    if (runStatus === 'RUNNING' || runStatus === 'WAITING_APPROVAL') return
    const activeProfile = profiles.find((p) => p.id === activeProfileId)

    set((state) => ({
      timeline: [
        ...state.timeline,
        { id: `local-${Date.now()}-${nextSeq()}`, role: 'user', content: trimmed, toolCards: [] },
      ],
      streamingText: '',
      streamingReasoning: '',
      error: null,
      modelError: activeProfile && !activeProfile.is_local ? null : state.modelError,
      specialistSteps: [],
    }))

    try {
      const run = await apiClient.startRun(
        activeSessionId,
        trimmed,
        activeProfileId,
        workflowMode,
      )
      set({ runId: run.run_id, runStatus: run.status })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  approve: async () => {
    const { runId, approvalBusy, pendingApproval } = get()
    if (!runId || approvalBusy) return
    set({ approvalBusy: true, error: null })
    // The HTTP response only returns once the run has advanced, so the next
    // approval may already have arrived over the WebSocket.  Remember the
    // card we approved and only clear it if it is still the same one.
    const approvedCard = pendingApproval
    try {
      await apiClient.approveRun(runId)
      if (get().pendingApproval === approvedCard) {
        set({ pendingApproval: null })
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ approvalBusy: false })
    }
  },

  reject: async () => {
    const { runId, approvalBusy, pendingApproval } = get()
    if (!runId || approvalBusy) return
    set({ approvalBusy: true, error: null })
    const rejectedCard = pendingApproval
    try {
      await apiClient.rejectRun(runId, 'Rejected from the UI')
      if (get().pendingApproval === rejectedCard) {
        set({ pendingApproval: null })
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ approvalBusy: false })
    }
  },

  cancelRun: async () => {
    const { runId } = get()
    if (!runId) return
    try {
      await apiClient.cancelRun(runId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  switchProfile: async (profileId: string) => {
    if (get().switchingProfile) return
    const target = get().profiles.find((p) => p.id === profileId)
    set({ switchingProfile: true, error: null, modelError: null })
    try {
      await apiClient.switchModel(profileId)
      const models = await apiClient.listModels()
      set({ profiles: models.profiles, activeProfileId: profileId, error: null, modelError: null })
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      if (target?.kind === 'llama') {
        set({ modelError: msg })
      } else {
        set({ error: msg })
      }
    } finally {
      set({ switchingProfile: false })
    }
  },

  refreshVram: async () => {
    try {
      const vram = await apiClient.vram()
      set({ vram, backendOnline: true })
    } catch {
      set({ backendOnline: false })
    }
  },

  // ------------------------------------------------------------- workspaces
  addProject: async (root: string, name = '') => {
    const trimmed = root.trim()
    if (!trimmed) return
    set({ addingProject: true, error: null })
    try {
      const project = await apiClient.createProject(trimmed, name)
      set((state) => ({
        projects: [...state.projects.filter((p) => p.id !== project.id), project],
        activeProjectId: project.id,
      }))
      await get().refreshCheckpoints(project.id)
      const sessions = await apiClient.listSessions(project.id)
      set({ sessions: sessions.sessions })
      // A workspace always needs a session bound to it, otherwise the agent
      // has no project context and the tools refuse to run.
      const first = sessions.sessions[0]
      if (first) {
        await get().selectSession(first.id)
      } else {
        await get().newSession()
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ addingProject: false })
    }
  },

  selectProject: async (projectId: string) => {
    if (get().activeProjectId === projectId) return
    set({ activeProjectId: projectId, error: null })
    try {
      const sessions = await apiClient.listSessions(projectId)
      set({ sessions: sessions.sessions })
      await get().refreshCheckpoints(projectId)
      const first = sessions.sessions[0]
      if (first) {
        await get().selectSession(first.id)
      } else {
        await get().newSession()
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  removeProject: async (projectId: string) => {
    try {
      await apiClient.deleteProject(projectId)
      const projects = await apiClient.listProjects()
      const nextActive = projects.projects[0]?.id ?? ''
      set({
        projects: projects.projects,
        activeProjectId: nextActive,
        checkpoints: [],
      })
      const sessions = await apiClient.listSessions(nextActive)
      set({ sessions: sessions.sessions })
      const first = sessions.sessions[0]
      if (first) {
        await get().selectSession(first.id)
      } else {
        await get().newSession()
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  rescanProject: async (projectId: string) => {
    try {
      const project = await apiClient.rescanProject(projectId)
      set((state) => ({
        projects: state.projects.map((p) => (p.id === project.id ? project : p)),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  refreshCheckpoints: async (projectId?: string) => {
    const id = projectId ?? get().activeProjectId
    if (!id) {
      set({ checkpoints: [] })
      return
    }
    try {
      const payload = await apiClient.listCheckpoints(id)
      set({ checkpoints: payload.checkpoints })
    } catch {
      set({ checkpoints: [] })
    }
  },

  rollbackCheckpoint: async (checkpointId: string) => {
    const projectId = get().activeProjectId
    if (!projectId) return
    set({ rollbackBusy: true, error: null })
    try {
      await apiClient.rollbackCheckpoint(projectId, checkpointId)
      await get().refreshCheckpoints(projectId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ rollbackBusy: false })
    }
  },

  // ----------------------------------------------------- Phase 3 discovery
  refreshDiscovery: async () => {
    const { activeSessionId, activeProjectId } = get()
    set({ skillsBusy: true, error: null })
    try {
      const [packsPayload, skillsPayload] = await Promise.all([
        apiClient.listPacks(activeSessionId),
        apiClient.listSkills(activeProjectId),
      ])
      set({
        packs: packsPayload.packs,
        enabledPacks: packsPayload.enabled_packs,
        loadedSkills:
          activeSessionId && Array.isArray(packsPayload.loaded_skills)
            ? packsPayload.loaded_skills
            : get().loadedSkills,
        skills: skillsPayload.skills,
      })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ skillsBusy: false })
    }
  },

  enablePack: async (packName: string) => {
    const { activeSessionId } = get()
    if (!activeSessionId) return
    set({ skillsBusy: true, error: null })
    try {
      const result = await apiClient.enablePack(activeSessionId, packName)
      set((state) => ({
        enabledPacks: result.enabled_packs,
        packs: state.packs.map((pack) =>
          pack.name === result.pack ? { ...pack, enabled: true } : pack,
        ),
      }))
      await get().refreshContextPreview()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ skillsBusy: false })
    }
  },

  loadSkill: async (skillName: string) => {
    const { activeSessionId } = get()
    if (!activeSessionId) return
    set({ skillsBusy: true, error: null })
    try {
      const result = await apiClient.loadSkill(activeSessionId, skillName)
      set({ loadedSkills: result.loaded_skills })
      await get().refreshContextPreview()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ skillsBusy: false })
    }
  },

  refreshContextPreview: async () => {
    const { activeSessionId } = get()
    if (!activeSessionId) return
    try {
      const preview = await apiClient.contextPreview(activeSessionId)
      set({
        contextPreview: preview,
        enabledPacks: preview.enabled_packs?.length
          ? preview.enabled_packs
          : get().enabledPacks,
        loadedSkills: preview.loaded_skills ?? get().loadedSkills,
      })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  setContextPreviewOpen: (open: boolean) => {
    set({ contextPreviewOpen: open })
    if (open) {
      void get().refreshContextPreview()
    }
  },

  // ------------------------------------------------------------- Phase 4 MCP
  refreshMcpServers: async () => {
    try {
      const payload = await apiClient.listMcpServers()
      set({ mcpServers: payload.servers })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  refreshMcpTools: async (serverId: string) => {
    try {
      const payload = await apiClient.listMcpTools(serverId)
      set((state) => ({
        mcpTools: { ...state.mcpTools, [serverId]: payload.tools },
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  addMcpServer: async (payload: McpServerCreatePayload) => {
    set({ mcpBusy: true, error: null })
    try {
      await apiClient.addMcpServer(payload)
      await get().refreshMcpServers()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ mcpBusy: false })
    }
  },

  updateMcpServer: async (serverId: string, payload: McpServerUpdatePayload) => {
    set({ mcpBusy: true, error: null })
    try {
      await apiClient.updateMcpServer(serverId, payload)
      await get().refreshMcpServers()
      await get().refreshMcpTools(serverId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ mcpBusy: false })
    }
  },

  deleteMcpServer: async (serverId: string) => {
    set({ mcpBusy: true, error: null })
    try {
      await apiClient.deleteMcpServer(serverId)
      set((state) => {
        const next = { ...state.mcpTools }
        delete next[serverId]
        return { mcpTools: next }
      })
      await get().refreshMcpServers()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ mcpBusy: false })
    }
  },

  connectMcpServer: async (serverId: string) => {
    set({ mcpBusy: true, error: null })
    try {
      await apiClient.connectMcpServer(serverId)
      await get().refreshMcpServers()
      await get().refreshMcpTools(serverId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ mcpBusy: false })
    }
  },

  disconnectMcpServer: async (serverId: string) => {
    set({ mcpBusy: true, error: null })
    try {
      await apiClient.disconnectMcpServer(serverId)
      await get().refreshMcpServers()
      await get().refreshMcpTools(serverId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ mcpBusy: false })
    }
  },

  reconnectMcpServer: async (serverId: string) => {
    set({ mcpBusy: true, error: null })
    try {
      await apiClient.reconnectMcpServer(serverId)
      await get().refreshMcpServers()
      await get().refreshMcpTools(serverId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ mcpBusy: false })
    }
  },

  // ------------------------------------------------------- Phase 5 Desktop
  refreshDesktopStatus: async () => {
    try {
      const desktopStatus = await apiClient.getDesktopStatus()
      set({ desktopStatus })
    } catch {
      /* backend offline or endpoint unavailable */
    }
  },

  toggleDesktop: async () => {
    if (get().desktopBusy) return
    set({ desktopBusy: true, error: null })
    try {
      const current = get().desktopStatus
      const next = current.killed
        ? await apiClient.resetDesktopKillSwitch()
        : current.running
          ? await apiClient.stopDesktop()
          : await apiClient.startDesktop()
      set({ desktopStatus: next })
      await get().refreshDiscovery()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ desktopBusy: false })
    }
  },

  emergencyStopDesktop: async () => {
    set({ desktopBusy: true, error: null })
    try {
      const desktopStatus = await apiClient.emergencyStopDesktop()
      set({ desktopStatus })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ desktopBusy: false })
    }
  },

  resetDesktopKillSwitch: async () => {
    if (get().desktopBusy) return
    set({ desktopBusy: true, error: null })
    try {
      const desktopStatus = await apiClient.resetDesktopKillSwitch()
      set({ desktopStatus })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ desktopBusy: false })
    }
  },

  // ------------------------------------------------------- Phase 6 Automations
  refreshAutomations: async () => {
    set({ automationBusy: true, error: null })
    try {
      const [jobs, notifications, status] = await Promise.all([
        apiClient.listAutomationJobs(),
        apiClient.listAutomationNotifications(),
        apiClient.getAutomationSchedulerStatus(),
      ])
      set({
        automationJobs: jobs.jobs,
        automationNotifications: notifications.notifications,
        automationUnreadCount: notifications.unread_count,
        automationSchedulerStatus: status,
      })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ automationBusy: false })
    }
  },

  createAutomationJob: async (payload: AutomationJobCreatePayload) => {
    set({ automationBusy: true, error: null })
    try {
      await apiClient.createAutomationJob(payload)
      await get().refreshAutomations()
      return true
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
      return false
    } finally {
      set({ automationBusy: false })
    }
  },

  pauseAutomationJob: async (jobId: string) => {
    set({ automationBusy: true, error: null })
    try {
      const job = await apiClient.pauseAutomationJob(jobId)
      set((state) => ({
        automationJobs: state.automationJobs.map((item) =>
          item.id === job.id ? job : item,
        ),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ automationBusy: false })
    }
  },

  resumeAutomationJob: async (jobId: string) => {
    set({ automationBusy: true, error: null })
    try {
      const job = await apiClient.resumeAutomationJob(jobId)
      set((state) => ({
        automationJobs: state.automationJobs.map((item) =>
          item.id === job.id ? job : item,
        ),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ automationBusy: false })
    }
  },

  deleteAutomationJob: async (jobId: string) => {
    set({ automationBusy: true, error: null })
    try {
      await apiClient.deleteAutomationJob(jobId)
      set((state) => {
        const nextRuns = { ...state.automationRuns }
        delete nextRuns[jobId]
        return {
          automationJobs: state.automationJobs.filter((item) => item.id !== jobId),
          automationRuns: nextRuns,
        }
      })
      await get().refreshAutomations()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ automationBusy: false })
    }
  },

  runAutomationJobNow: async (jobId: string) => {
    set({ automationBusy: true, error: null })
    try {
      await apiClient.runAutomationJobNow(jobId)
      await get().refreshAutomationRuns(jobId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ automationBusy: false })
    }
  },

  cancelAutomationRun: async (runId: string) => {
    set({ automationBusy: true, error: null })
    try {
      await apiClient.cancelAutomationRun(runId)
      for (const jobId of Object.keys(get().automationRuns)) {
        await get().refreshAutomationRuns(jobId)
      }
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ automationBusy: false })
    }
  },

  refreshAutomationRuns: async (jobId: string) => {
    try {
      const payload = await apiClient.listAutomationRuns(jobId)
      set((state) => ({
        automationRuns: { ...state.automationRuns, [jobId]: payload.runs },
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  loadAutomationArtifacts: async (runId: string) => {
    try {
      const payload = await apiClient.getAutomationArtifacts(runId)
      const artifact =
        payload.artifact ??
        (payload.summary || payload.diff || payload.error
          ? { summary: payload.summary, diff: payload.diff, error: payload.error }
          : null)
      set((state) => ({
        automationArtifacts: {
          ...state.automationArtifacts,
          [runId]: artifact,
        },
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  acknowledgeAutomationNotification: async (notificationId: string) => {
    try {
      await apiClient.acknowledgeAutomationNotification(notificationId)
      set((state) => ({
        automationNotifications: state.automationNotifications.map((item) =>
          item.id === notificationId ? { ...item, acknowledged: true } : item,
        ),
        automationUnreadCount: Math.max(0, state.automationUnreadCount - 1),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  /* --------------------------------------------------------- Phase 7 */

  refreshAgentProfiles: async () => {
    set({ error: null })
    try {
      const response = await apiClient.listAgentProfiles()
      set({ agentProfiles: response.profiles })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  updateAgentProfile: async (profile) => {
    set({ error: null })
    try {
      const updated = await apiClient.updateAgentProfile(profile)
      set((state) => ({
        agentProfiles: state.agentProfiles.map((item) =>
          item.id === updated.id ? updated : item,
        ),
      }))
      return true
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
      return false
    }
  },

  refreshMemoryFacts: async () => {
    const projectId = get().activeProjectId
    if (!projectId) {
      set({ memoryFacts: [] })
      return
    }
    set({ memoryBusy: true })
    try {
      const response = await apiClient.listMemoryFacts(projectId)
      set({ memoryFacts: response.facts })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ memoryBusy: false })
    }
  },

  createMemoryFact: async (fact) => {
    const projectId = get().activeProjectId
    if (!projectId) return
    set({ memoryBusy: true })
    try {
      const created = await apiClient.createMemoryFact(projectId, fact)
      set((state) => ({ memoryFacts: [created, ...state.memoryFacts] }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ memoryBusy: false })
    }
  },

  updateMemoryFact: async (factId, fact) => {
    const projectId = get().activeProjectId
    if (!projectId) return
    set({ memoryBusy: true })
    try {
      const updated = await apiClient.updateMemoryFact(projectId, factId, fact)
      set((state) => ({
        memoryFacts: state.memoryFacts.map((item) =>
          item.id === updated.id ? updated : item,
        ),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ memoryBusy: false })
    }
  },

  approveMemoryFact: async (factId) => {
    const projectId = get().activeProjectId
    if (!projectId) return
    try {
      const updated = await apiClient.approveMemoryFact(projectId, factId)
      set((state) => ({
        memoryFacts: state.memoryFacts.map((item) =>
          item.id === updated.id ? updated : item,
        ),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  rejectMemoryFact: async (factId) => {
    const projectId = get().activeProjectId
    if (!projectId) return
    try {
      const updated = await apiClient.rejectMemoryFact(projectId, factId)
      set((state) => ({
        memoryFacts: state.memoryFacts.map((item) =>
          item.id === updated.id ? updated : item,
        ),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  deleteMemoryFact: async (factId) => {
    const projectId = get().activeProjectId
    if (!projectId) return
    try {
      await apiClient.deleteMemoryFact(projectId, factId)
      set((state) => ({
        memoryFacts: state.memoryFacts.filter((item) => item.id !== factId),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  compactSession: async (useModel = false) => {
    const sessionId = get().activeSessionId
    if (!sessionId) return
    set({ memoryBusy: true })
    try {
      const result = await apiClient.compactSession(sessionId, 8, useModel)
      set({ compactionResult: result })
      // The compacted turns are gone — reload the history.
      await get().selectSession(sessionId)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ memoryBusy: false })
    }
  },

  refreshSecrets: async () => {
    set({ secretsBusy: true })
    try {
      const response = await apiClient.listSecrets()
      set({ secrets: response.secrets })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ secretsBusy: false })
    }
  },

  setSecret: async (name, value) => {
    set({ secretsBusy: true })
    try {
      await apiClient.putSecret(name, value)
      await get().refreshSecrets()
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ secretsBusy: false })
    }
  },

  deleteSecret: async (name) => {
    set({ secretsBusy: true })
    try {
      await apiClient.deleteSecret(name)
      set((state) => ({
        secrets: state.secrets.filter((entry) => entry.name !== name),
      }))
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      set({ secretsBusy: false })
    }
  },

  refreshTelemetry: async () => {
    try {
      const telemetry = await apiClient.getTelemetrySummary()
      set({ telemetry })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  exportConfig: async () => {
    try {
      const config = await apiClient.exportSettings()
      const blob = new Blob([JSON.stringify(config, null, 2)], {
        type: 'application/json',
      })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = 'local-agent-config.json'
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  importConfig: async () => {
    try {
      const input = document.createElement('input')
      input.type = 'file'
      input.accept = 'application/json'
      const file = await new Promise<File | null>((resolve) => {
        input.onchange = () => resolve(input.files?.[0] ?? null)
        input.click()
      })
      if (!file) return
      const config = JSON.parse(await file.text()) as Record<string, unknown>
      await apiClient.importSettings(config)
      await Promise.all([
        get().refreshAgentProfiles(),
        get().refreshMemoryFacts(),
      ])
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },
}))

function connectWs(sessionId: string, set: SetState, get: GetState): void {
  const client = new WsClient(
    sessionId,
    (event) => handleEvent(event, set, get),
    (status) => set({ wsStatus: status }),
  )
  wsClient = client
  client.connect()
}

function handleEvent(event: AgentEvent, set: SetState, get: GetState): void {
  switch (event.type) {
    case 'run.started': {
      set({
        runId: event.run_id,
        runStatus: 'RUNNING',
        streamingText: '',
        streamingReasoning: '',
      })
      break
    }
    case 'step.started': {
      set({ runStatus: 'RUNNING' })
      break
    }
    case 'reasoning.delta': {
      const text = (event.payload.text as string) ?? ''
      set((state) => ({ streamingReasoning: state.streamingReasoning + text }))
      break
    }
    case 'token.delta': {
      const text = (event.payload.text as string) ?? ''
      set((state) => ({ streamingText: state.streamingText + text }))
      break
    }
    case 'tool.proposed': {
      const card = toolCardFromEvent(event)
      if (!card) break
      set((state) => {
        const flushed = flushStreamingToTimeline(
          state.timeline,
          state.streamingText,
          event.run_id,
          state.streamingReasoning,
        )
        return {
          streamingText: '',
          streamingReasoning: '',
          timeline: appendEntry(flushed, {
            id: card.id,
            role: 'tool',
            content: '',
            toolCards: [card],
          }),
        }
      })
      break
    }
    case 'tool.executed': {
      const payload = event.payload ?? {}
      const callId = (payload.tool_call_id as string) ?? ''
      const name = (payload.tool_name as string) ?? ''
      const status = (payload.status as ToolCard['status']) ?? 'ok'
      const result = payload.result
      set((state) => {
        let updated = false
        // Update by exact tool_call_id first, or fall back to the latest proposed card matching name.
        const nextTimeline = [...state.timeline]
        for (let i = nextTimeline.length - 1; i >= 0; i -= 1) {
          const entry = nextTimeline[i]!
          if (entry.toolCards.length === 0) continue
          const cardIndex = entry.toolCards.findIndex((c) =>
            callId ? c.id === callId : c.name === name && c.status === 'proposed',
          )
          if (cardIndex >= 0) {
            const toolCards = [...entry.toolCards]
            const existing = toolCards[cardIndex]!
            toolCards[cardIndex] = { ...existing, result, status }
            nextTimeline[i] = { ...entry, toolCards }
            updated = true
            break
          }
        }
        if (updated) return { timeline: nextTimeline }
        // Fallback if tool.executed arrived without an earlier tool.proposed (e.g. reconnect).
        const card = toolCardFromEvent(event)
        if (!card) return state
        return {
          timeline: appendEntry(state.timeline, {
            id: card.id,
            role: 'tool',
            content: '',
            toolCards: [{ ...card, status }],
          }),
        }
      })
      break
    }
    case 'approval.required': {
      const payload = event.payload ?? {}
      const toolCall = (payload.tool_call ?? {}) as {
        name?: string
        arguments?: Record<string, unknown>
      }
      set((state) => ({
        timeline: flushStreamingToTimeline(
          state.timeline,
          state.streamingText,
          event.run_id,
          state.streamingReasoning,
        ),
        streamingText: '',
        streamingReasoning: '',
        pendingApproval: {
          runId: event.run_id,
          toolName: toolCall.name ?? 'unknown',
          arguments: toolCall.arguments ?? {},
          tier: (payload.tier as number) ?? 2,
          preview: (payload.preview as ApprovalPreview | undefined) ?? null,
          serverId: (payload.server_id as string | undefined) ?? null,
          mcpToolName: (payload.mcp_tool_name as string | undefined) ?? null,
        },
        runStatus: 'WAITING_APPROVAL',
      }))
      break
    }
    case 'checkpoint.created': {
      const payload = event.payload ?? {}
      const checkpoint = {
        id: (payload.checkpoint_id as string) ?? '',
        project_id: (payload.project_id as string) ?? '',
        run_id: event.run_id,
        label: (payload.label as string) ?? 'checkpoint',
        commit_sha: (payload.commit_sha as string) ?? '',
        files: (payload.files as string[]) ?? [],
        created_at: (payload.timestamp as string) || event.timestamp || '',
      }
      set((state) => ({
        timeline: appendEntry(state.timeline, {
          id: `checkpoint-${checkpoint.id}`,
          role: 'system',
          content: `Checkpoint created: ${checkpoint.label}`,
          toolCards: [],
        }),
        checkpoints: state.checkpoints.some((c) => c.id === checkpoint.id)
          ? state.checkpoints
          : [checkpoint, ...state.checkpoints],
      }))
      break
    }
    case 'run.completed': {
      const streamingText = get().streamingText
      const streamingReasoning = get().streamingReasoning
      set((state) => ({
        runStatus: 'COMPLETED',
        pendingApproval: null,
        timeline: flushStreamingToTimeline(
          state.timeline,
          streamingText,
          event.run_id,
          streamingReasoning,
        ),
        streamingText: '',
        streamingReasoning: '',
      }))
      void get().refreshVram()
      break
    }
    case 'run.failed': {
      set((state) => {
        const flushed = flushStreamingToTimeline(
          state.timeline,
          state.streamingText,
          event.run_id,
          state.streamingReasoning,
        )
        return {
          runStatus: 'FAILED',
          pendingApproval: null,
          streamingText: '',
          streamingReasoning: '',
          timeline: appendEntry(flushed, {
            id: `error-${event.run_id}`,
            role: 'system',
            content: `Run failed: ${(event.payload.error as string) ?? 'unknown error'}`,
            toolCards: [],
          }),
        }
      })
      break
    }
    case 'run.cancelled': {
      set((state) => ({
        runStatus: 'CANCELLED',
        timeline: flushStreamingToTimeline(
          state.timeline,
          state.streamingText,
          event.run_id,
          state.streamingReasoning,
        ),
        streamingText: '',
        streamingReasoning: '',
        pendingApproval: null,
      }))
      break
    }
    case 'run.resumed': {
      set({ runStatus: 'RUNNING', pendingApproval: null })
      break
    }
    case 'vram.update': {
      set({ vram: event.payload.vram as VramSnapshot })
      break
    }
    case 'pack.enabled': {
      const payload = event.payload ?? {}
      const enabled = (payload.enabled_packs as string[]) ?? get().enabledPacks
      const packName = (payload.pack as string) ?? ''
      set((state) => ({
        enabledPacks: enabled,
        packs: state.packs.map((pack) =>
          pack.name === packName ? { ...pack, enabled: true } : pack,
        ),
        timeline: appendEntry(state.timeline, {
          id: `pack-${event.run_id}-${packName}`,
          role: 'system',
          content: `Capability pack enabled: ${packName}`,
          toolCards: [],
        }),
      }))
      break
    }
    case 'skill.loaded': {
      const payload = event.payload ?? {}
      const loaded = (payload.loaded_skills as string[]) ?? get().loadedSkills
      const skillName = (payload.skill as string) ?? ''
      set((state) => ({
        loadedSkills: loaded,
        timeline: appendEntry(state.timeline, {
          id: `skill-${event.run_id}-${skillName}`,
          role: 'system',
          content: `Skill loaded: ${skillName}`,
          toolCards: [],
        }),
      }))
      break
    }
    case 'agent.specialist_started': {
      const payload = event.payload ?? {}
      const specialist = (payload.specialist as string) ?? ''
      if (!specialist) break
      set((state) => ({
        specialistSteps: [
          ...state.specialistSteps.filter((step) => step.specialist !== specialist),
          {
            specialist,
            profileId: (payload.profile_id as string) ?? '',
            status: 'running',
            isLocal: Boolean(payload.is_local),
          },
        ],
        timeline: appendEntry(state.timeline, {
          id: `specialist-${event.run_id}-${specialist}-started`,
          role: 'system',
          content: `Specialist started: ${specialist}`,
          toolCards: [],
        }),
      }))
      break
    }
    case 'agent.specialist_completed': {
      const payload = event.payload ?? {}
      const specialist = (payload.specialist as string) ?? ''
      if (!specialist) break
      set((state) => ({
        specialistSteps: [
          ...state.specialistSteps.filter((step) => step.specialist !== specialist),
          {
            specialist,
            profileId: (payload.profile_id as string) ?? '',
            status: ((payload.status as string) ?? 'completed') as SpecialistStep['status'],
            isLocal: state.specialistSteps.find((s) => s.specialist === specialist)?.isLocal ?? false,
          },
        ],
        timeline: appendEntry(state.timeline, {
          id: `specialist-${event.run_id}-${specialist}-completed`,
          role: 'system',
          content: `Specialist finished: ${specialist}`,
          toolCards: [],
        }),
      }))
      break
    }
    case 'agent.workflow_started': {
      set((state) => ({
        timeline: appendEntry(state.timeline, {
          id: `workflow-${event.run_id}-started`,
          role: 'system',
          content: 'Multi-agent workflow started',
          toolCards: [],
        }),
        specialistSteps: [],
      }))
      break
    }
    case 'agent.workflow_completed': {
      set((state) => ({
        timeline: appendEntry(state.timeline, {
          id: `workflow-${event.run_id}-completed`,
          role: 'system',
          content: 'Multi-agent workflow completed',
          toolCards: [],
        }),
      }))
      break
    }
    case 'mcp.server_status': {
      const payload = event.payload ?? {}
      const serverId = (payload.server_id as string) ?? ''
      const status = (payload.status as McpServerStatus) ?? 'disconnected'
      set((state) => ({
        mcpServers: state.mcpServers.map((server) =>
          server.server_id === serverId
            ? {
                ...server,
                status,
                last_error: (payload.last_error as string) ?? server.last_error,
                connected_at: (payload.connected_at as string) ?? server.connected_at,
                tool_count: (payload.tool_count as number) ?? server.tool_count,
              }
            : server,
        ),
      }))
      break
    }
    case 'desktop.status': {
      const payload = event.payload ?? {}
      set((state) => ({
        desktopStatus: {
          status: (payload.status as DesktopStateStatus) ?? state.desktopStatus.status,
          running: Boolean(payload.running),
          killed: Boolean(payload.killed),
          pid: (payload.pid as number | null) ?? null,
          port: (payload.port as number) ?? state.desktopStatus.port,
          dry_run: Boolean(payload.dry_run),
          hotkey_active: Boolean(payload.hotkey_active),
          error: (payload.error as string | null) ?? null,
        },
      }))
      break
    }
    case 'automation.job_status': {
      const payload = event.payload ?? {}
      const job = payload.job as AutomationJob | undefined
      if (!job || !job.id) break
      // A deleted job is announced with a synthetic status.
      const deleted =
        (payload.status as string) === 'deleted' ||
        (job as { status?: string }).status === 'deleted'
      set((state) => ({
        automationJobs: deleted
          ? state.automationJobs.filter((item) => item.id !== job.id)
          : state.automationJobs.some((item) => item.id === job.id)
            ? state.automationJobs.map((item) => (item.id === job.id ? job : item))
            : [job, ...state.automationJobs],
      }))
      break
    }
    case 'automation.run_update': {
      const payload = event.payload ?? {}
      const run = payload.run as AutomationRun | undefined
      if (!run || !run.id || !run.job_id) break
      set((state) => {
        const existing = state.automationRuns[run.job_id] ?? []
        const next = existing.some((item) => item.id === run.id)
          ? existing.map((item) => (item.id === run.id ? run : item))
          : [run, ...existing]
        return { automationRuns: { ...state.automationRuns, [run.job_id]: next } }
      })
      break
    }
    case 'automation.notification': {
      const payload = event.payload ?? {}
      const notification = payload.notification as AutomationNotification | undefined
      if (!notification || !notification.id) break
      set((state) => {
        const exists = state.automationNotifications.some(
          (item) => item.id === notification.id,
        )
        return {
          automationNotifications: exists
            ? state.automationNotifications
            : [notification, ...state.automationNotifications],
          automationUnreadCount:
            !exists && !notification.acknowledged
              ? state.automationUnreadCount + 1
              : state.automationUnreadCount,
        }
      })
      break
    }
    default:
      break
  }
}
