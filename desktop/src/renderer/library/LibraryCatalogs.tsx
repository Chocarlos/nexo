// Catálogos del proyecto activo; los controles MCP salientes reutilizan comandos
// del host y mantienen las decisiones sobre herramientas en la Bandeja.
import { useTranslation } from "react-i18next";
import type { LibraryView } from "../../shared/protocol";
import { Icon, Pill, type PillTone } from "../ui";
import { useNexoStore } from "../store";
import { OutgoingMcp } from "./OutgoingMcp";

export interface LibraryCatalogProps {
  view: LibraryView;
  query: string;
  show: (id: "skills" | "extras" | "plugins" | "mcp" | "hooks") => boolean;
  togglingSkill: string | null;
  onToggleSkill: (skillId: string, enabled: boolean) => void;
  onRefresh: () => void;
}

const STATUS_TONE: Record<string, PillTone> = { available: "ok", installed: "ok", load_enabled: "ok", invalid: "bad", quarantined_by_allowlist: "warn", discovered_disabled: "mut" };

function matches(query: string, ...values: string[]): boolean {
  const needle = query.trim().toLocaleLowerCase();
  return !needle || values.join(" ").toLocaleLowerCase().includes(needle);
}

export function LibraryCatalogs({ view, query, show, togglingSkill, onToggleSkill, onRefresh }: LibraryCatalogProps) {
  const { t } = useTranslation("library");
  const conversationId = useNexoStore((state) => state.activeConversationId);
  const skills = view.skills.entries.filter((skill) => matches(query, skill.id, skill.name, skill.description));
  const plugins = view.plugins.entries.filter((plugin) => matches(query, plugin.name, plugin.description));
  const hooks = view.hooks?.entries.filter((hook) => matches(query, hook.id, hook.phase, hook.status));
  return (
    <>
      {show("skills") ? (
        <section className="library-section" aria-labelledby="library-skills">
          <header className="library-section-head"><Icon name="library" /><h2 className="h1" id="library-skills">{t("skillsTitle")}</h2></header>
          <p className="meta">{t("skillsHint")}</p>
          {skills.length ? (
            <div className="card library-command-list">
              {skills.map((skill) => (
                <article className="library-command" key={skill.id}>
                  <div className="library-command-copy">
                    <div className="library-command-name">
                      <strong>{skill.name}</strong><code className="mono">{skill.id}@{skill.version}</code>
                      <Pill tone={STATUS_TONE[skill.status] ?? "mut"}>{t(`status.${skill.status}`, { defaultValue: skill.status })}</Pill>
                      <Pill tone="mut">{skill.source}</Pill>
                    </div>
                    <p>{skill.description}</p>
                    {skill.reason ? <p className="meta">{skill.reason}</p> : null}
                    <span className="meta">{t("skillTools", { value: skill.tools.join(", ") || "—" })} · {t("skillModes", { value: skill.allowed_modes.join(", ") || "—" })}</span>
                    {skill.digest_sha256 ? <span className="meta mono library-digest" title={skill.digest_sha256}>sha256 {skill.digest_sha256.slice(0, 16)}…</span> : null}
                  </div>
                  <label className="library-toggle">
                    <input type="checkbox" checked={skill.enabled} disabled={skill.status !== "available" || togglingSkill !== null}
                      aria-label={t(skill.enabled ? "disableSkill" : "enableSkill", { name: skill.name })}
                      onChange={(event) => onToggleSkill(skill.id, event.currentTarget.checked)} />
                    <span>{togglingSkill === skill.id ? t("saving") : skill.enabled ? t("enabled") : t("disabled")}</span>
                  </label>
                </article>
              ))}
            </div>
          ) : <div className="card library-empty"><p>{query.trim() ? t("noResults") : t("skillsNone")}</p></div>}
        </section>
      ) : null}

      {show("extras") ? (
        <section className="library-section" aria-labelledby="library-extras">
          <header className="library-section-head"><Icon name="box" /><h2 className="h1" id="library-extras">{t("extrasTitle")}</h2></header>
          <div className="card library-command-list">
            {view.extras.catalog.map((extra) => {
              const installed = view.extras.installed.find((item) => item.id === extra.id);
              return (
                <article className="library-command" key={extra.id}>
                  <div className="library-command-copy">
                    <div className="library-command-name">
                      <strong>{extra.name}</strong>
                      <Pill tone={installed ? (STATUS_TONE[installed.status] ?? "warn") : "mut"}>{installed ? t(`status.${installed.status}`, { defaultValue: installed.status }) : t("notInstalled")}</Pill>
                      <span className="meta">{extra.size}</span>
                    </div>
                    <p>{extra.description}</p>
                    <span className="meta">{t("integrity", { value: extra.integrity })}</span>
                    {installed ? <span className="meta mono">{installed.path}{installed.tree_sha256 ? ` · sha256 ${installed.tree_sha256.slice(0, 16)}…` : ""}</span> : <code className="mono library-command-hint">{extra.installation}</code>}
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      ) : null}

      {show("plugins") ? (
        <section className="library-section" aria-labelledby="library-plugins">
          <header className="library-section-head"><Icon name="terminal" /><h2 className="h1" id="library-plugins">{t("pluginsTitle")}</h2></header>
          <p className="meta">{t(view.plugins.allowlist_active ? "allowlistOn" : "allowlistOff")} · {t(view.plugins.workspace_plugins_enabled ? "workspacePluginsOn" : "workspacePluginsOff")}</p>
          {plugins.length ? (
            <div className="card library-command-list">
              {plugins.map((plugin) => (
                <article className="library-command" key={`${plugin.source}-${plugin.id}`}>
                  <div className="library-command-copy">
                    <div className="library-command-name">
                      <strong>{plugin.name}</strong><code className="mono">{plugin.version}</code>
                      <Pill tone={STATUS_TONE[plugin.status] ?? "mut"}>{t(`status.${plugin.status}`, { defaultValue: plugin.status })}</Pill>
                    </div>
                    <p>{plugin.description}</p>
                    {plugin.reason ? <p className="meta">{plugin.reason}</p> : null}
                    <span className="meta mono">{plugin.path}</span>
                  </div>
                </article>
              ))}
            </div>
          ) : <div className="card library-empty"><p>{query.trim() ? t("noResults") : t("pluginsNone")}</p></div>}
        </section>
      ) : null}

      {show("mcp") ? (
        <section className="library-section" aria-labelledby="library-mcp">
          <header className="library-section-head"><Icon name="plug" /><h2 className="h1" id="library-mcp">{t("mcpTitle")}</h2></header>
          <p className="meta">{t("mcpHint", { version: view.mcp.protocol_version })}</p>
          {view.mcp.outgoing && conversationId ? <OutgoingMcp key={conversationId} view={view.mcp.outgoing} conversationId={conversationId} onChanged={onRefresh} /> : null}
          <div className="card library-mcp">
            <p className="lbl">{t("mcpCommand")}</p>
            <code className="mono library-command-hint">{view.mcp.command}</code>
            <p className="meta">{t("mcpPending", { count: view.mcp.pending_approvals.length })}</p>
            {view.mcp.pending_error ? <p className="meta" role="alert">{view.mcp.pending_error}</p> : null}
            {view.mcp.pending_approvals.length ? <ul className="library-list">{view.mcp.pending_approvals.map((item) => <li key={item.approval_id}><code className="mono">{item.tool}</code> · {item.risk_class}</li>)}</ul> : null}
            <p className="lbl">{t("mcpTools", { count: view.mcp.tools.length })}</p>
            <ul className="library-list">
              {view.mcp.tools.map((tool) => <li key={tool.name}><code className="mono">{tool.name}</code> {tool.requires_approval ? <Pill tone="warn">{t("needsApproval")}</Pill> : <Pill tone="mut">{tool.risk_class}</Pill>}</li>)}
            </ul>
          </div>
        </section>
      ) : null}
      {show("hooks") ? (
        <section className="library-section" aria-labelledby="library-hooks">
          <header className="library-section-head"><Icon name="terminal" /><h2 className="h1" id="library-hooks">{t("hooksTitle")}</h2></header>
          {!view.hooks ? <p className="meta">{t("hooksUnavailable")}</p> : (
            <>
              <p className="meta">{t("hooksHint")}</p>
              {view.hooks.error ? <p className="library-error" role="alert">{view.hooks.error}</p> : null}
              {view.hooks.truncated ? <p className="meta">{t("hooksTruncated")}</p> : null}
              {hooks?.length ? <div className="card library-command-list">{hooks.map((hook) => (
                <article className="library-command" key={hook.id}>
                  <div className="library-command-copy">
                    <div className="library-command-name"><strong>{hook.id}</strong><code className="mono">{hook.phase}</code><Pill>{hook.status}</Pill></div>
                    <p className="meta">{t("hookAuthority", { origin: hook.origin, policy: hook.authorization, approval: t(hook.approved ? "hookApproved" : "hookPending"), failure: hook.on_failure })}</p>
                    {hook.digest_sha256 ? <code className="mono library-digest">SHA-256 {hook.digest_sha256}</code> : null}
                    <p className="meta">{t("hookResult", { value: hook.last_status })}{hook.last_reason ? ` · ${hook.last_reason}` : ""}{hook.last_run_at ? ` · ${hook.last_run_at}` : ""}</p>
                    {hook.last_output ? <p>{hook.last_output}</p> : null}
                  </div>
                </article>
              ))}</div> : !view.hooks.error ? <p className="meta">{t(query.trim() ? "noResults" : "hooksNone")}</p> : null}
            </>
          )}
        </section>
      ) : null}
    </>
  );
}
