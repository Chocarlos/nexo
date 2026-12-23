import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryView } from "../../shared/protocol";
import { Button } from "../ui";
import { i18n } from "../i18n";
import type { LibraryActionResult } from "../../shared/protocol";
import { createLibraryActionsPort, type LibraryActionsPort } from "./libraryActionsPort";

const messages = {
  es: { installPlugin: "Instalar plugin desde ZIP…", enablePlugin: "Activar {{name}}", disablePlugin: "Desactivar {{name}}", pluginPermission: "Los plugins ejecutan Python con los permisos de tu usuario. Instalar no los activa. Activar, desactivar o retirar requiere reiniciar la app para aplicar el cambio; el hash no acredita autoria.", enabled: "Activacion aprobada; reinicia la app", disabled: "Desactivacion guardada; reinicia la app", title: "Gestionar paquetes locales", installExtra: "Instalar extra desde ZIP…", installSkill: "Instalar Skill desde ZIP…", remove: "Retirar {{name}}", hint: "Elige un ZIP local. Revisa su SHA-256 y permisos antes de instalar. No se descarga ni ejecuta código durante la vista previa.", permission: "Permiso: modificar paquetes de este proyecto con confirmación explícita.", review: "Revisar y confirmar", token: "Escribe la confirmación", approve: "Confirmar operación", cancel: "Rechazar", working: "Procesando…", installed: "Paquete instalado y verificado", removed: "Paquete retirado", cancelled: "Operación rechazada sin cambios", scope: "Destino: proyecto actual", trust: "Confianza declarada: {{value}} (el hash no acredita autoría)", tools: "Herramientas declaradas: {{value}}", count: "{{count}} archivos · {{size}} bytes", failure: "No se pudo completar la operación. Actualiza la biblioteca y vuelve a elegir el paquete.", engine_busy: "El motor está ocupado (un turno o una aprobación pendiente). Termina o cancela esa operación y vuelve a intentarlo.", project_not_open: "Abre esta carpeta como proyecto para gestionar sus paquetes.", exportMcp: "Exportar configuración MCP", mcpHint: "Configuración para un cliente MCP stdio; requiere el runtime Nexo instalado en Python. No inicia servidores ni modifica otro programa." },
  en: { installPlugin: "Install plugin from ZIP…", enablePlugin: "Enable {{name}}", disablePlugin: "Disable {{name}}", pluginPermission: "Plugins run Python with your user permissions. Installing does not enable them. Enable, disable and removal changes require restarting the app; a hash does not establish authorship.", enabled: "Activation approved; restart the app", disabled: "Deactivation saved; restart the app", title: "Manage local packages", installExtra: "Install extra from ZIP…", installSkill: "Install Skill from ZIP…", remove: "Remove {{name}}", hint: "Choose a local ZIP. Review its SHA-256 and permissions before installing. Preview downloads or executes no code.", permission: "Permission: modify packages in this project with explicit confirmation.", review: "Review and confirm", token: "Type the confirmation", approve: "Confirm operation", cancel: "Reject", working: "Working…", installed: "Package installed and verified", removed: "Package removed", cancelled: "Operation rejected without changes", scope: "Destination: current project", trust: "Declared trust: {{value}} (the hash does not establish authorship)", tools: "Declared tools: {{value}}", count: "{{count}} files · {{size}} bytes", failure: "The operation could not be completed. Refresh the library and choose the package again.", engine_busy: "The engine is busy (a turn or a pending approval). Finish or cancel it and try again.", project_not_open: "Open this folder as a project to manage its packages.", exportMcp: "Export MCP configuration", mcpHint: "Configuration for a stdio MCP client; requires the Nexo runtime installed in Python. Starts no servers and changes no other program." },
};
for (const language of ["es", "en"] as const) i18n.addResourceBundle(language, "libraryActions", messages[language], true, true);

export function mcpClientConfig(projectRoot: string): string {
  return JSON.stringify({ mcpServers: { nexo: { command: "python", args: ["-m", "nexo.mcp_server", "--workspace", projectRoot, "--enable"] } } }, null, 2);
}

export function LibraryActions({ conversationId, view, onChanged, pluginsSupported = false, port = createLibraryActionsPort() }: { conversationId: string; view: LibraryView; onChanged: () => void; pluginsSupported?: boolean; port?: LibraryActionsPort | null }) {
  const { t } = useTranslation("libraryActions");
  const [pending, setPending] = useState<LibraryActionResult | null>(null);
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<"failure" | "engine_busy" | "project_not_open" | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const current = useRef<AbortController | null>(null);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; current.current?.abort(); }, []);
  async function run(action: (signal: AbortSignal) => Promise<LibraryActionResult | null>) {
    if (busy) return;
    const controller = new AbortController(); current.current = controller;
    setBusy(true); setError(null); setStatus(null);
    try {
      const result = await action(controller.signal);
      if (!live.current || controller.signal.aborted || !result) return;
      if (result.status === "approval_required") { setPending(result); setConfirmation(""); }
      else { setPending(null); setStatus(result.status); onChanged(); }
    } catch (failure) {
      if (!live.current || controller.signal.aborted) return;
      const code = failure instanceof Error ? failure.message.split(": ").at(-1) : "";
      setPending(null); setError(code === "engine_busy" || code === "project_not_open" ? code : "failure");
    }
    finally { if (live.current && !controller.signal.aborted) setBusy(false); }
  }
  function exportMcp() {
    const url = URL.createObjectURL(new Blob([mcpClientConfig(view.project_root)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = "nexo-mcp-client.json"; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
  return <section className="card library-mcp" aria-label={t("title")} aria-busy={busy || undefined}>
    <h2 className="h2">{t("title")}</h2><p className="meta">{t("hint")}</p><p>{t("permission")}</p>
    {port ? <>
      {pluginsSupported ? <><p>{t("pluginPermission")}</p><Button isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.pick(conversationId, "plugin", signal))}>{t("installPlugin")}</Button>
        {view.plugins.entries.filter((plugin) => plugin.source === "managed").map((plugin) => <div className="library-command-name" key={plugin.id}>
          <Button isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.prepareRemoval(conversationId, plugin.status === "enabled" ? "disable_plugin" : "enable_plugin", plugin.id, signal))}>{t(plugin.status === "enabled" ? "disablePlugin" : "enablePlugin", { name: plugin.name })}</Button>
          <Button isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.prepareRemoval(conversationId, "remove_plugin", plugin.id, signal))}>{t("remove", { name: plugin.name })}</Button>
        </div>)}
      </> : null}
      <div className="library-command-name"><Button isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.pick(conversationId, "extra", signal))}>{t("installExtra")}</Button><Button isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.pick(conversationId, "skill", signal))}>{t("installSkill")}</Button></div>
      <div className="library-command-name">{view.extras.installed.map((extra) => <Button key={`extra-${extra.id}`} isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.prepareRemoval(conversationId, "remove_extra", extra.id, signal))}>{t("remove", { name: extra.name })}</Button>)}
      {view.skills.entries.filter((skill) => skill.source === "workspace").map((skill) => <Button key={`skill-${skill.id}`} isDisabled={busy || pending !== null} onPress={() => void run((signal) => port.prepareRemoval(conversationId, "remove_skill", skill.id, signal))}>{t("remove", { name: skill.name })}</Button>)}</div>
      {pending ? <div className="card" role="region" aria-label={t("review")}><h3>{pending.name} · {pending.version}</h3>{pending.action.endsWith("plugin") ? <p>{t("pluginPermission")}</p> : null}<p>{t("scope")}</p><code className="mono" style={{ overflowWrap: "anywhere" }}>SHA-256 {pending.digest_sha256}</code><p className="meta">{t("count", { count: pending.file_count, size: pending.size_bytes })}</p><p>{t("trust", { value: pending.trust_level })}</p><p>{t("tools", { value: pending.tools.join(", ") || "—" })}</p><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{pending.review ? JSON.stringify(pending.review, null, 2) : t("failure")}</pre><p className="mono">{pending.confirmation_token}</p><label>{t("token")}<input className="field" value={confirmation} onChange={(event) => setConfirmation(event.currentTarget.value)} /></label><div className="library-command-name"><Button isDisabled={busy || !pending.review || confirmation !== pending.confirmation_token} onPress={() => void run((signal) => port.commit(conversationId, pending, true, confirmation, signal))}>{t("approve")}</Button><Button isDisabled={busy} onPress={() => void run((signal) => port.commit(conversationId, pending, false, pending.confirmation_token ?? "", signal))}>{t("cancel")}</Button></div></div> : null}
    </> : null}
    {busy ? <p role="status">{t("working")}</p> : null}{status ? <p role="status">{t(status)}</p> : null}{error ? <p role="alert">{t(error)}</p> : null}
    <p className="meta">{t("mcpHint")}</p><Button onPress={exportMcp}>{t("exportMcp")}</Button>
  </section>;
}
