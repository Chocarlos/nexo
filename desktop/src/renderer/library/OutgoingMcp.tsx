import { useEffect, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { i18n } from "../i18n";
import { selectBusy, useNexoStore } from "../store";
import { Button, ConfirmDialog, Pill } from "../ui";
import "./OutgoingMcp.css";

type ClientView = NonNullable<LibraryView["mcp"]["outgoing"]>;
type Server = ClientView["servers"][number];
const messages = {
  es: { title: "Servidores externos para Nexo", hint: "Solo se conectan cuando lo confirmas. Las llamadas conservan su aprobación del host en la Bandeja.", none: "No hay servidores configurados. Añádelos a .mcp.json y actualiza la Biblioteca.", connect: "Conectar {{name}}", disconnect: "Desconectar {{name}}", connected: "Conectado", disabled: "Deshabilitado en la configuración", stopped: "Desconectado", permission: "Este proyecto solicita iniciar el proceso mostrado con los permisos de tu usuario. Revisa su configuración y confirma solo si confías en él. Las referencias a credenciales se resuelven al conectar.", confirm: "Confirmar conexión MCP", token: "conectar {{name}}", send: "Solicitar llamada", tool: "Herramienta externa", arguments: "Argumentos JSON", callHint: "Los argumentos quedan en esta conversación. Revisa y resuelve la solicitud en la Bandeja.", sent: "Solicitud enviada. Revisa la conversación o la Bandeja para ver el resultado.", failed: "No se pudo enviar la solicitud. Comprueba la conversación y actualiza la Biblioteca.", invalid: "Introduce un objeto JSON de argumentos válido (máximo 128 KiB).", partial: "Mostrando {{shown}} de {{total}} herramientas. Puedes consultar el catálogo completo en la conversación con /tools." },
  en: { title: "External servers for Nexo", hint: "Servers connect only after your confirmation. Calls keep their host approval in the Inbox.", none: "No configured servers. Add them to .mcp.json and refresh the Library.", connect: "Connect {{name}}", disconnect: "Disconnect {{name}}", connected: "Connected", disabled: "Disabled in configuration", stopped: "Disconnected", permission: "This project requests starting the displayed process with your user permissions. Review its configuration and confirm only if you trust it. Credential references are resolved at connection time.", confirm: "Confirm MCP connection", token: "connect {{name}}", send: "Request tool call", tool: "External tool", arguments: "JSON arguments", callHint: "Arguments are stored in this conversation. Review and resolve the request in the Inbox.", sent: "Request sent. Check the conversation or Inbox for the result.", failed: "Unable to send the request. Check the conversation and refresh the Library.", invalid: "Enter a valid JSON argument object (maximum 128 KiB).", partial: "Showing {{shown}} of {{total}} tools. The full catalog is available in the conversation with /tools." },
};
for (const language of ["es", "en"] as const) i18n.addResourceBundle(language, "outgoingMcp", messages[language], true, true);

export function dispatchMcpCommand(conversationId: string, text: string): boolean {
  const state = useNexoStore.getState();
  if (state.activeConversationId !== conversationId || state.sidecarState !== "ready" || selectBusy(state) || !getBridge()) return false;
  state.sendChat(text);
  return true;
}

export function OutgoingMcp({ view, conversationId, onChanged }: { view: ClientView; conversationId: string; onChanged: () => void }) {
  const { t } = useTranslation("outgoingMcp");
  const busy = useNexoStore(selectBusy);
  const ready = useNexoStore((state) => state.sidecarState === "ready" && state.activeConversationId === conversationId);
  const [plan, setPlan] = useState<Server | null>(null);
  const [selected, setSelected] = useState("");
  const [argumentsText, setArgumentsText] = useState("{}");
  const [notice, setNotice] = useState<"sent" | "failed" | "invalid" | null>(null);
  const toolId = useId(), argumentsId = useId(), headingId = useId();
  const tools = view.servers.filter((server) => server.connected).flatMap((server) => server.tools);
  const tool = tools.includes(selected) ? selected : tools[0] ?? "";
  useEffect(() => getBridge()?.onEvent((event) => {
    if (!("conversation_id" in event)) return;
    if (event.conversation_id === conversationId && (event.type === "turn.end" || event.type === "tool.result")) onChanged();
    if (event.conversation_id === conversationId && event.type === "error") setNotice("failed");
  }), [conversationId, onChanged]);
  useEffect(() => { setPlan(null); setNotice(null); setSelected(""); setArgumentsText("{}"); }, [conversationId]);
  function send(text: string) {
    setNotice(dispatchMcpCommand(conversationId, text) ? "sent" : "failed");
    setPlan(null);
  }
  function call() {
    try {
      if (new TextEncoder().encode(argumentsText).length > 128 * 1024) throw new Error("size");
      const args: unknown = JSON.parse(argumentsText);
      if (!args || typeof args !== "object" || Array.isArray(args) || !tools.includes(tool)) throw new Error("object");
      send(`/mcp call ${tool} ${JSON.stringify(args)}`);
    } catch { setNotice("invalid"); }
  }
  return <section className="card library-mcp outgoing-mcp" aria-labelledby={headingId}>
    <h3 className="h2" id={headingId}>{t("title")}</h3><p>{t("hint")}</p><code className="mono library-command-hint">{view.config_path}</code>
    {view.error ? <p role="alert">{view.error}</p> : null}
    {!view.servers.length ? <p className="meta">{t("none")}</p> : null}
    {view.servers.map((server) => <article className="library-command" key={server.name}>
      <div className="library-command-copy"><strong>{server.name}</strong> <Pill tone={server.connected ? "ok" : "mut"}>{t(server.connected ? "connected" : server.disabled ? "disabled" : "stopped")}</Pill>
        <code className="mono library-command-hint">{server.command}</code>
        {server.config_digest ? <p className="meta mono">SHA-256: {server.config_digest}</p> : null}
        {server.tools.length ? <ul className="library-list">{server.tools.map((name) => <li key={name}><code className="mono">{name}</code></li>)}</ul> : null}
        {server.tool_count > server.tools.length ? <p className="meta">{t("partial", { shown: server.tools.length, total: server.tool_count })}</p> : null}
        <Button isDisabled={!ready || busy || (!server.connected && (server.disabled || !server.config_digest))} onPress={() => server.connected ? send(`/mcp disconnect ${server.name}`) : setPlan(server)}>{t(server.connected ? "disconnect" : "connect", { name: server.name })}</Button>
      </div>
    </article>)}
    {tools.length ? <div className="library-mcp">
      <label htmlFor={toolId}>{t("tool")}</label><select className="ui-input" id={toolId} value={tool} onChange={(event) => setSelected(event.currentTarget.value)}>{tools.map((name) => <option key={name} value={name}>{name}</option>)}</select>
      <label htmlFor={argumentsId}>{t("arguments")}</label><textarea className="ui-input mono" id={argumentsId} rows={4} value={argumentsText} onChange={(event) => setArgumentsText(event.currentTarget.value)} />
      <p className="meta">{t("callHint")}</p><Button isDisabled={!ready || busy} onPress={call}>{t("send")}</Button>
    </div> : null}
    {notice ? <p role={notice === "sent" ? "status" : "alert"}>{t(notice)}</p> : null}
    <ConfirmDialog open={!!plan} onOpenChange={(open) => { if (!open) setPlan(null); }} title={t("confirm")} confirmLabel={t("connect", { name: plan?.name })} confirmText={t("token", { name: plan?.name })} onConfirm={() => {
      if (plan?.config_digest) send(`/mcp connect ${plan.name} ${plan.config_digest}`);
    }}>
      <p>{t("permission")}</p><code className="mono library-command-hint">{plan?.command}</code><p className="meta mono">SHA-256: {plan?.config_digest}</p>
    </ConfirmDialog>
  </section>;
}
