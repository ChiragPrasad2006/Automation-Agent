import { useEffect, useState } from 'react'
import { apiClient } from '../services/apiClient'
import { useAgentStore } from '../stores/agentStore'

function SkillRow({
  name,
  scope,
  description,
  tags,
  loaded,
  busy,
  onLoad,
  onInspect,
}: {
  name: string
  scope: string
  description: string
  tags: string[]
  loaded: boolean
  busy: boolean
  onLoad: () => void
  onInspect: () => void
}): JSX.Element {
  return (
    <div className={`skill-item ${loaded ? 'skill-item-loaded' : ''}`}>
      <div className="skill-item-head">
        <button className="skill-name" onClick={onInspect} title="Show the SKILL.md content">
          {name}
        </button>
        <span className={`skill-scope skill-scope-${scope}`}>{scope}</span>
        <button
          className="btn btn-small"
          disabled={busy || loaded}
          onClick={onLoad}
          title={loaded ? 'Already loaded in this session' : 'Load into this session'}
        >
          {loaded ? 'Loaded' : 'Load'}
        </button>
      </div>
      {description && <div className="skill-description">{description}</div>}
      {tags.length > 0 && (
        <div className="skill-tags">
          {tags.map((tag) => (
            <span key={tag} className="skill-tag">
              {tag}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

export function SkillsPanel(): JSX.Element {
  const packs = useAgentStore((s) => s.packs)
  const enabledPacks = useAgentStore((s) => s.enabledPacks)
  const skills = useAgentStore((s) => s.skills)
  const loadedSkills = useAgentStore((s) => s.loadedSkills)
  const activeProjectId = useAgentStore((s) => s.activeProjectId)
  const busy = useAgentStore((s) => s.skillsBusy)
  const refreshDiscovery = useAgentStore((s) => s.refreshDiscovery)
  const enablePack = useAgentStore((s) => s.enablePack)
  const loadSkill = useAgentStore((s) => s.loadSkill)
  const [inspecting, setInspecting] = useState<string>('')
  const [content, setContent] = useState('')

  useEffect(() => {
    void refreshDiscovery()
  }, [refreshDiscovery, activeProjectId])

  const inspect = async (name: string): Promise<void> => {
    if (inspecting === name) {
      setInspecting('')
      setContent('')
      return
    }
    setInspecting(name)
    setContent('')
    try {
      const skill = await apiClient.getSkill(name, activeProjectId)
      setContent(skill.instructions ?? 'Could not load the skill content.')
    } catch {
      setContent('Could not load the skill content.')
    }
  }

  const globalSkills = skills.filter((skill) => skill.scope === 'global')
  const projectSkills = skills.filter((skill) => skill.scope === 'project')

  return (
    <section className="skills-panel">
      <div className="skills-panel-head">
        <h2>Skills &amp; capability packs</h2>
        <button className="btn btn-small" onClick={() => void refreshDiscovery()}>
          Refresh
        </button>
      </div>

      <div className="section-label">Capability packs</div>
      <div className="pack-list">
        {packs.map((pack) => {
          const enabled = enabledPacks.includes(pack.name)
          return (
            <div key={pack.name} className={`pack-item ${enabled ? 'pack-item-enabled' : ''}`}>
              <div className="pack-item-head">
                <span className="pack-item-name">{pack.name}</span>
                <span className="pack-item-tools">{pack.tools.length} tools</span>
                <button
                  className="btn btn-small"
                  disabled={busy || enabled || pack.always_loaded}
                  onClick={() => void enablePack(pack.name)}
                  title={
                    pack.always_loaded
                      ? 'This pack is always loaded'
                      : 'Enable this pack for the session'
                  }
                >
                  {enabled ? 'Enabled' : 'Enable'}
                </button>
              </div>
              <div className="pack-item-description">{pack.description}</div>
              {pack.tools.length > 0 && (
                <div className="pack-tool-list">
                  {pack.tools.map((tool) => (
                    <span key={tool} className="pack-tool">
                      {tool}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )
        })}
        {packs.length === 0 && <div className="session-empty">No packs available</div>}
      </div>

      <div className="section-label">Global skills</div>
      <div className="skill-list">
        {globalSkills.map((skill) => (
          <SkillRow
            key={`global-${skill.name}`}
            name={skill.name}
            scope={skill.scope}
            description={skill.description}
            tags={skill.tags}
            loaded={loadedSkills.includes(skill.name)}
            busy={busy}
            onLoad={() => void loadSkill(skill.name)}
            onInspect={() => void inspect(skill.name)}
          />
        ))}
        {globalSkills.length === 0 && <div className="session-empty">No global skills</div>}
      </div>

      <div className="section-label">Project skills</div>
      <div className="skill-list">
        {projectSkills.map((skill) => (
          <SkillRow
            key={`project-${skill.name}`}
            name={skill.name}
            scope={skill.scope}
            description={skill.description}
            tags={skill.tags}
            loaded={loadedSkills.includes(skill.name)}
            busy={busy}
            onLoad={() => void loadSkill(skill.name)}
            onInspect={() => void inspect(skill.name)}
          />
        ))}
        {projectSkills.length === 0 && (
          <div className="session-empty">No project skills (.agent/skills)</div>
        )}
      </div>

      {inspecting && (
        <div className="skill-inspector">
          <div className="skill-inspector-head">
            <span className="section-label">{inspecting}/SKILL.md</span>
            <button className="btn btn-small" onClick={() => void inspect(inspecting)}>
              Close
            </button>
          </div>
          <pre className="skill-inspector-body">{content}</pre>
        </div>
      )}
    </section>
  )
}
