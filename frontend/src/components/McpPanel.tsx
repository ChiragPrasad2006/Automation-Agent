import { useEffect, useState } from 'react'
import { useAgentStore } from '../stores/agentStore'
import { ChevronIcon } from './Icons'
import type {
  McpServer,
  McpServerCreatePayload,
  McpServerStatus,
  McpTool,
  McpTransport,
} from '../types'

/** The four permission tiers, with the label shown in the tier selector. */
const TIER_OPTIONS: Array<{ value: number; label: string }> = [
  { value: 0, label: '0 Read' },
  { value: 1, label: '1 Modify' },
  { value: 2, label: '2 Execute' },
  { value: 3, label: '3 Sensitive' },
]

function StatusBadge({ status }: { status: McpServerStatus }): JSX.Element {
  return <span className={`mcp-status mcp-status-${status}`}>{status}</span>
}

function TransportBadge({ transport }: { transport: McpTransport }): JSX.Element {
  return <span className={`mcp-transport mcp-transport-${transport}`}>{transport}</span>
}

function ToolRow({
  tool,
  onToggle,
  onTier,
}: {
  tool: McpTool
  onToggle: (enabled: boolean) => void
  onTier: (tier: number) => void
}): JSX.Element {
  const schema = JSON.stringify(tool.input_schema ?? {}, null, 2)
  return (
    <div className="mcp-tool">
      <div className="mcp-tool-head">
        <label className="mcp-tool-toggle">
          <input
            type="checkbox"
            checked={tool.enabled}
            onChange={(event) => onToggle(event.target.checked)}
          />
          <span className="mcp-tool-name">{tool.mcp_tool_name}</span>
        </label>
        <select
          className="mcp-tier-select"
          value={tool.tier}
          onChange={(event) => onTier(Number(event.target.value))}
          title="The permission tier of this tool"
        >
          {TIER_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
      <div className="mcp-tool-namespaced">{tool.namespaced_name}</div>
      {tool.description && <div className="mcp-tool-description">{tool.description}</div>}
      {schema && schema !== '{}' && (
        <details className="mcp-tool-schema">
          <summary>Input schema</summary>
          <pre>{schema}</pre>
        </details>
      )}
    </div>
  )
}

function ServerRow({
  server,
  tools,
  busy,
  onConnect,
  onDisconnect,
  onReconnect,
  onDelete,
  onToggleTool,
  onToolTier,
  onExpand,
}: {
  server: McpServer
  tools: McpTool[]
  busy: boolean
  onConnect: () => void
  onDisconnect: () => void
  onReconnect: () => void
  onDelete: () => void
  onToggleTool: (toolName: string, enabled: boolean) => void
  onToolTier: (toolName: string, tier: number) => void
  onExpand: () => void
}): JSX.Element {
  const [expanded, setExpanded] = useState(false)
  const connected = server.status === 'connected'

  const toggle = (): void => {
    const next = !expanded
    setExpanded(next)
    if (next) onExpand()
  }

  return (
    <div className={`mcp-server ${connected ? 'mcp-server-connected' : ''}`}>
      <div className="mcp-server-head">
        <button
          className="mcp-server-name"
          onClick={toggle}
          title={expanded ? 'Hide the tools' : 'Show the tools'}
        >
          <span className="mcp-caret">
            <ChevronIcon size={13} open={expanded} />
          </span>
          {server.name || server.server_id}
        </button>
        <StatusBadge status={server.status} />
        <TransportBadge transport={server.transport} />
        <span className="mcp-tool-count">{server.tool_count} tools</span>
      </div>

      <div className="mcp-server-meta">
        <span className="mcp-server-id">{server.server_id}</span>
        {server.transport === 'stdio' ? (
          <code className="mcp-command">
            {server.command} {server.args.join(' ')}
          </code>
        ) : (
          <code className="mcp-command">{server.url}</code>
        )}
        {server.env_refs.length > 0 && (
          <span className="mcp-env-refs">env: {server.env_refs.join(', ')}</span>
        )}
      </div>

      {server.last_error && <div className="mcp-error">{server.last_error}</div>}

      <div className="mcp-server-actions">
        {connected ? (
          <>
            <button className="btn btn-small" disabled={busy} onClick={onDisconnect}>
              Disconnect
            </button>
            <button className="btn btn-small" disabled={busy} onClick={onReconnect}>
              Reconnect
            </button>
          </>
        ) : (
          <button className="btn btn-small" disabled={busy} onClick={onConnect}>
            Connect
          </button>
        )}
        <button
          className="btn btn-small btn-reject"
          disabled={busy}
          onClick={onDelete}
          title="Disconnect and delete this server"
        >
          Delete
        </button>
      </div>

      {expanded && (
        <div className="mcp-tools">
          {tools.length === 0 ? (
            <div className="mcp-tools-empty">
              {connected
                ? 'This server exposes no tools.'
                : 'Connect the server to discover its tools.'}
            </div>
          ) : (
            tools.map((tool) => (
              <ToolRow
                key={tool.namespaced_name}
                tool={tool}
                onToggle={(enabled) => onToggleTool(tool.mcp_tool_name, enabled)}
                onTier={(tier) => onToolTier(tool.mcp_tool_name, tier)}
              />
            ))
          )}
        </div>
      )}
    </div>
  )
}

function AddServerForm({
  onSubmit,
  busy,
}: {
  onSubmit: (payload: McpServerCreatePayload) => void
  busy: boolean
}): JSX.Element {
  const [transport, setTransport] = useState<McpTransport>('stdio')
  const [serverId, setServerId] = useState('')
  const [name, setName] = useState('')
  const [command, setCommand] = useState('')
  const [args, setArgs] = useState('')
  const [url, setUrl] = useState('')
  const [envRefs, setEnvRefs] = useState('')
  const [headerEnvRefs, setHeaderEnvRefs] = useState('')
  const [tier, setTier] = useState(2)

  const splitList = (raw: string): string[] =>
    raw
      .split(/[\s,]+/)
      .map((item) => item.trim())
      .filter(Boolean)

  const submit = (): void => {
    const id = serverId.trim()
    if (!id) return
    onSubmit({
      server_id: id,
      name: name.trim(),
      transport,
      command: command.trim(),
      args: splitList(args),
      url: url.trim(),
      env_refs: splitList(envRefs),
      headers_env_refs: splitList(headerEnvRefs),
      enabled: false,
      default_tier: tier,
    })
  }

  return (
    <div className="mcp-form">
      <div className="mcp-form-row">
        <label className="mcp-field">
          <span>Server ID</span>
          <input
            className="mcp-input"
            placeholder="github"
            value={serverId}
            onChange={(event) => setServerId(event.target.value)}
          />
        </label>
        <label className="mcp-field">
          <span>Display name</span>
          <input
            className="mcp-input"
            placeholder="GitHub"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label className="mcp-field">
          <span>Transport</span>
          <select
            className="mcp-input"
            value={transport}
            onChange={(event) => setTransport(event.target.value as McpTransport)}
          >
            <option value="stdio">stdio</option>
            <option value="http">http</option>
          </select>
        </label>
        <label className="mcp-field">
          <span>Default tier</span>
          <select
            className="mcp-input"
            value={tier}
            onChange={(event) => setTier(Number(event.target.value))}
          >
            {TIER_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {transport === 'stdio' ? (
        <div className="mcp-form-row">
          <label className="mcp-field">
            <span>Command</span>
            <input
              className="mcp-input"
              placeholder="npx"
              value={command}
              onChange={(event) => setCommand(event.target.value)}
            />
          </label>
          <label className="mcp-field">
            <span>Arguments</span>
            <input
              className="mcp-input"
              placeholder="-y @modelcontextprotocol/server-github"
              value={args}
              onChange={(event) => setArgs(event.target.value)}
            />
          </label>
        </div>
      ) : (
        <div className="mcp-form-row">
          <label className="mcp-field">
            <span>Endpoint URL</span>
            <input
              className="mcp-input"
              placeholder="https://example.com/mcp"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
            />
          </label>
        </div>
      )}

      <div className="mcp-form-row">
        <label className="mcp-field">
          <span>Env var names (stdio)</span>
          <input
            className="mcp-input"
            placeholder="GITHUB_PERSONAL_ACCESS_TOKEN"
            value={envRefs}
            onChange={(event) => setEnvRefs(event.target.value)}
          />
        </label>
        <label className="mcp-field">
          <span>Header env var names (http)</span>
          <input
            className="mcp-input"
            placeholder="GITHUB_PERSONAL_ACCESS_TOKEN"
            value={headerEnvRefs}
            onChange={(event) => setHeaderEnvRefs(event.target.value)}
          />
        </label>
      </div>

      <div className="mcp-form-note">
        Only the <em>names</em> of environment variables are stored — the values
        stay in the backend environment and never reach the UI, the logs or the
        model context.
      </div>

      <div className="mcp-form-actions">
        <button className="btn btn-small" disabled={busy} onClick={submit}>
          Add server
        </button>
      </div>
    </div>
  )
}

export function McpPanel(): JSX.Element {
  const servers = useAgentStore((s) => s.mcpServers)
  const mcpTools = useAgentStore((s) => s.mcpTools)
  const busy = useAgentStore((s) => s.mcpBusy)
  const refreshMcpServers = useAgentStore((s) => s.refreshMcpServers)
  const refreshMcpTools = useAgentStore((s) => s.refreshMcpTools)
  const addMcpServer = useAgentStore((s) => s.addMcpServer)
  const updateMcpServer = useAgentStore((s) => s.updateMcpServer)
  const deleteMcpServer = useAgentStore((s) => s.deleteMcpServer)
  const connectMcpServer = useAgentStore((s) => s.connectMcpServer)
  const disconnectMcpServer = useAgentStore((s) => s.disconnectMcpServer)
  const reconnectMcpServer = useAgentStore((s) => s.reconnectMcpServer)
  const [adding, setAdding] = useState(false)

  useEffect(() => {
    void refreshMcpServers()
  }, [refreshMcpServers])

  // Refresh tools whenever a server's detail view is opened so status changes
  // received over WebSocket never leave a stale empty list cached.
  const ensureTools = (serverId: string): void => {
    void refreshMcpTools(serverId)
  }

  const toggleTool = async (
    server: McpServer,
    toolName: string,
    enabled: boolean,
  ): Promise<void> => {
    const overrides = { ...server.tool_overrides }
    overrides[toolName] = {
      enabled,
      tier: overrides[toolName]?.tier ?? null,
    }
    await updateMcpServer(server.server_id, { tool_overrides: overrides })
  }

  const setToolTier = async (
    server: McpServer,
    toolName: string,
    tier: number,
  ): Promise<void> => {
    const overrides = { ...server.tool_overrides }
    overrides[toolName] = {
      enabled: overrides[toolName]?.enabled ?? true,
      tier,
    }
    await updateMcpServer(server.server_id, { tool_overrides: overrides })
  }

  const submitNewServer = async (payload: McpServerCreatePayload): Promise<void> => {
    await addMcpServer(payload)
    setAdding(false)
  }

  return (
    <section className="mcp-panel">
      <div className="mcp-panel-head">
        <h2>MCP servers</h2>
        <div className="mcp-panel-head-actions">
          <button className="btn btn-small" onClick={() => void refreshMcpServers()}>
            Refresh
          </button>
          <button
            className="btn btn-small"
            onClick={() => setAdding(!adding)}
            title="Add a custom MCP server"
          >
            {adding ? 'Cancel' : 'Add MCP Server'}
          </button>
        </div>
      </div>

      <div className="mcp-panel-note">
        The tools of a connected server appear as the capability pack
        {' '}
        <code>{'mcp.<server_id>'}</code> and can be enabled per session.
      </div>

      {adding && (
        <AddServerForm onSubmit={(payload) => void submitNewServer(payload)} busy={busy} />
      )}

      <div className="mcp-server-list">
        {servers.length === 0 && (
          <div className="mcp-tools-empty">No MCP server configured yet.</div>
        )}
        {servers.map((server) => (
          <ServerRow
            key={server.server_id}
            server={server}
            tools={mcpTools[server.server_id] ?? []}
            busy={busy}
            onConnect={() => void connectMcpServer(server.server_id)}
            onDisconnect={() => void disconnectMcpServer(server.server_id)}
            onReconnect={() => void reconnectMcpServer(server.server_id)}
            onDelete={() => void deleteMcpServer(server.server_id)}
            onToggleTool={(toolName, enabled) =>
              void toggleTool(server, toolName, enabled)
            }
            onToolTier={(toolName, tier) => void setToolTier(server, toolName, tier)}
            onExpand={() => ensureTools(server.server_id)}
          />
        ))}
      </div>
    </section>
  )
}
