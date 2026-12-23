import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { RELEASE_REPOSITORY_PATTERN, isReleaseChannelResult, type BridgeEvent, type ReleaseCandidate, type ReleaseChannelOperation, type ReleaseChannelResult } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { ActivityMark, Button, Callout, CollapsibleCard, ConfirmDialog, Icon, Pill } from "../ui";
import { useUiStore } from "../uiStore";

const CHECK_TIMEOUT_MS = 150_000;
const PICK_TIMEOUT_MS = 600_000;
const DOWNLOAD_TIMEOUT_MS = 35 * 60_000;

type Busy = "check" | "choose" | "download" | null;

const accept = (event: BridgeEvent): Record<string, unknown> | undefined =>
  event.type === "release.channel.result" ? { result: event.result } : undefined;

function formatSize(bytes: number, language: string): string {
  const [unit, divisor] = bytes >= 1024 ** 3 ? ["GiB", 1024 ** 3] as const : bytes >= 1024 ** 2 ? ["MiB", 1024 ** 2] as const : ["KiB", 1024] as const;
  return `${new Intl.NumberFormat(language, { maximumFractionDigits: 1 }).format(bytes / divisor)} ${unit}`;
}

/**
 * Canal de actualizaciones por GitHub Releases: aviso y descarga verificada, nunca instalación.
 * La red solo se usa cuando la persona pulsa buscar o confirma la descarga; el renderer no envía rutas ni URL
 * (el proceso principal fija destino y versión, y la carpeta sale de un diálogo nativo).
 */
export function ReleaseChannel({ conversationId }: { conversationId: string }) {
  const { t, i18n } = useTranslation("diagnostics");
  // Llegar desde Ajustes -> Actualizaciones deja el canal abierto (se lee al montar).
  const focus = useUiStore((s) => s.diagnosticsFocus);
  const [repository, setRepository] = useState("");
  const [format, setFormat] = useState<"appimage" | "deb">("appimage");
  const [busy, setBusy] = useState<Busy>(null);
  const [candidate, setCandidate] = useState<ReleaseCandidate | null>(null);
  const [upToDate, setUpToDate] = useState(false);
  const [plan, setPlan] = useState<ReleaseChannelResult | null>(null);
  const [done, setDone] = useState<ReleaseChannelResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const lifetime = useRef(new AbortController());
  const decided = useRef<string | null>(null);
  const repositoryId = useId();
  const formatId = useId();
  const hintId = useId();
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller;
    return () => controller.abort();
  }, []);
  const linux = getBridge()?.platform === "linux";
  const trimmed = repository.trim();
  const valid = RELEASE_REPOSITORY_PATTERN.test(trimmed);
  const invalid = trimmed !== "" && !valid;

  const failure = useCallback((reason: unknown): string => {
    const key = reason instanceof Error ? reason.message : String(reason);
    return t(`releaseChannel.failure.${key}`, { defaultValue: t("releaseChannel.failure.generic") });
  }, [t]);

  /** Una petición y una respuesta del host, validada contra el contrato y la operación esperada. */
  const exchange = useCallback(async (operation: ReleaseChannelOperation, start: (id: string) => void, timeoutMs: number, signal: AbortSignal): Promise<ReleaseChannelResult> => {
    const response = await runRuntimeRequest(conversationId, start, accept, { signal, timeoutMs });
    if (!isReleaseChannelResult(response.result) || response.result.operation !== operation) throw new Error("generic");
    return response.result;
  }, [conversationId]);

  const request = useCallback((operation: "check" | "download", args: Record<string, unknown>, timeoutMs: number): Promise<ReleaseChannelResult> => {
    const bridge = getBridge();
    if (!bridge?.requestView) return Promise.reject(new Error("unavailable"));
    return exchange(operation, (id) => { bridge.requestView!(conversationId, "release.channel", id, { operation, ...args }); }, timeoutMs, lifetime.current.signal);
  }, [conversationId, exchange]);

  /** El diálogo nativo vive en el proceso principal: al elegir carpeta, main envía prepare_download al host. */
  const chooseFolder = useCallback(async (): Promise<ReleaseChannelResult | null> => {
    const bridge = getBridge();
    const picker = bridge?.pickReleaseDownload;
    if (!bridge || typeof picker !== "function") throw new Error("unavailable");
    const dismissed = new AbortController();
    let cancelled = false;
    try {
      return await exchange("prepare_download", (id) => {
        void Promise.resolve(picker.call(bridge, conversationId, id)).then((reply) => {
          if (reply === null) { cancelled = true; dismissed.abort(); }
        }).catch(() => dismissed.abort());
      }, PICK_TIMEOUT_MS, AbortSignal.any([lifetime.current.signal, dismissed.signal]));
    } catch (caught) {
      if (cancelled) return null;
      throw caught;
    }
  }, [conversationId, exchange]);

  const alive = (): boolean => !lifetime.current.signal.aborted;

  const check = (): void => {
    if (busy || !valid) return;
    setBusy("check"); setError(null); setCandidate(null); setUpToDate(false); setPlan(null); setDone(null);
    void request("check", { repository: trimmed, ...(linux && format === "deb" ? { package_format: "deb" } : {}) }, CHECK_TIMEOUT_MS)
      .then((result) => {
        if (!alive()) return;
        if (result.status === "available") setCandidate(result.candidate);
        else if (result.status === "current") setUpToDate(true);
        else setError(failure(result.reason ?? "generic"));
      })
      .catch((caught: unknown) => { if (alive()) setError(failure(caught)); })
      .finally(() => { if (alive()) setBusy(null); });
  };

  const choose = (): void => {
    if (busy || plan) return;
    setBusy("choose"); setError(null); setDone(null);
    void chooseFolder()
      .then((result) => {
        if (!alive() || result === null) return;
        if (result.status === "approval_required") setPlan(result);
        else setError(failure(result.reason ?? "generic"));
      })
      .catch((caught: unknown) => { if (alive()) setError(failure(caught)); })
      .finally(() => { if (alive()) setBusy(null); });
  };

  const download = (approval: ReleaseChannelResult, typed: string): void => {
    decided.current = approval.approval_id;
    setBusy("download"); setError(null);
    void request("download", { approval_id: approval.approval_id, confirmation_token: typed, approved: true }, DOWNLOAD_TIMEOUT_MS)
      .then((result) => {
        if (!alive()) return;
        if (result.status === "downloaded") { setDone(result); setCandidate(null); }
        else setError(failure(result.reason ?? "generic"));
      })
      .catch((caught: unknown) => { if (alive()) setError(failure(caught)); })
      .finally(() => { if (alive()) setBusy(null); });
  };

  /** Cerrar la confirmación sin aceptar libera la aprobación del host en vez de dejarla caducar. */
  const dismiss = (approval: ReleaseChannelResult): void => {
    setPlan(null);
    if (decided.current === approval.approval_id) return;
    decided.current = approval.approval_id;
    void request("download", { approval_id: approval.approval_id, confirmation_token: approval.confirmation_token ?? "", approved: false }, CHECK_TIMEOUT_MS).catch(() => undefined);
  };

  const language = i18n.resolvedLanguage ?? i18n.language;
  const status = busy === "check" ? <Pill tone="acc">{t("releaseChannel.state.checking")}</Pill>
    : busy === "download" ? <Pill tone="acc">{t("releaseChannel.state.downloading")}</Pill>
      : done ? <Pill tone="ok">{t("releaseChannel.state.downloaded")}</Pill>
        : candidate ? <Pill tone="acc">{t("releaseChannel.state.available", { version: candidate.version })}</Pill>
          : upToDate ? <Pill tone="ok">{t("releaseChannel.state.current")}</Pill>
            : error ? <Pill tone="bad">{t("releaseChannel.state.failed")}</Pill>
              : <Pill tone="mut">{t("releaseChannel.state.idle")}</Pill>;
  return <>
    <CollapsibleCard id="dg-channel" defaultExpanded={focus === "updates"} icon="refresh" title={t("releaseChannel.title")} summary={t("releaseChannel.summary")} status={status}>
      <Callout icon="shield" title={t("releaseChannel.noticeTitle")}>{t("releaseChannel.notice")}</Callout>
      <div className="ui-field" aria-busy={busy !== null || undefined}>
        <label className="ui-field__label" htmlFor={repositoryId}>{t("releaseChannel.repository")}</label>
        <div className="ui-field__row">
          <input id={repositoryId} className="field mono" value={repository} maxLength={201} spellCheck={false} autoComplete="off" autoCapitalize="off"
            placeholder={t("releaseChannel.placeholder")} aria-invalid={invalid ? true : undefined} aria-describedby={hintId}
            disabled={busy !== null} onChange={(event) => setRepository(event.currentTarget.value)}
            onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); check(); } }} />
          <Button variant="primary" isDisabled={busy !== null || !valid} onPress={check}>{busy === "check" ? t("releaseChannel.checking") : t("releaseChannel.check")}</Button>
        </div>
        <p id={hintId} className={invalid ? "ui-field__hint bad" : "ui-field__hint"}>{invalid ? t("releaseChannel.repositoryInvalid") : t("releaseChannel.repositoryHint")}</p>
      </div>
      {linux ? <div className="ui-field">
        <label className="ui-field__label" htmlFor={formatId}>{t("releaseChannel.format")}</label>
        <select id={formatId} className="field" value={format} disabled={busy !== null} onChange={(event) => setFormat(event.currentTarget.value === "deb" ? "deb" : "appimage")}>
          <option value="appimage">{t("releaseChannel.appimage")}</option>
          <option value="deb">{t("releaseChannel.deb")}</option>
        </select>
      </div> : null}
      {busy === "check" ? <Callout tone="accent" icon={<ActivityMark />} role="status">{t("releaseChannel.checking")}</Callout> : null}
      {error ? <Callout tone="bad" icon="alert" role="alert">{error}</Callout> : null}
      {upToDate ? <Callout tone="ok" icon="check" role="status">{t("releaseChannel.current")}</Callout> : null}
      {candidate ? <div className="dg-group">
        <Callout tone="accent" icon="refresh" role="status">{t("releaseChannel.available", { version: candidate.version })}</Callout>
        <dl className="dg-inset dg-kv">
          <dt>{t("releaseChannel.facts.repository")}</dt><dd className="mono">{candidate.repository}</dd>
          <dt>{t("releaseChannel.facts.version")}</dt><dd>{candidate.version}</dd>
          <dt>{t("releaseChannel.facts.file")}</dt><dd className="mono">{candidate.asset_name}</dd>
          <dt>{t("releaseChannel.facts.size")}</dt><dd>{formatSize(candidate.size, language)}</dd>
          <dt>{t("releaseChannel.facts.sha256")}</dt><dd className="mono dg-hash">{candidate.sha256}</dd>
          <dt>{t("releaseChannel.facts.platform")}</dt><dd>{candidate.target}</dd>
          <dt>{t("releaseChannel.facts.release")}</dt>
          <dd><a className="dg-link" href={candidate.release_url} target="_blank" rel="noreferrer noopener">{t("releaseChannel.openRelease")}<Icon name="ext" size="s" /></a></dd>
        </dl>
        <div className="ui-actions">
          <Button variant="primary" icon="folderOpen" isDisabled={busy !== null || plan !== null} onPress={choose}>{busy === "choose" ? t("releaseChannel.choosing") : t("releaseChannel.download")}</Button>
        </div>
      </div> : null}
      {busy === "download" ? <Callout tone="accent" icon={<ActivityMark />} role="status">{t("releaseChannel.downloading")}</Callout> : null}
      {done?.download ? <div className="dg-group">
        <Callout tone="ok" icon="check" role="status" title={t("releaseChannel.done")}>{t("releaseChannel.doneHint")}</Callout>
        <dl className="dg-inset dg-kv">
          <dt>{t("releaseChannel.path")}</dt><dd className="mono">{done.download.path}</dd>
          <dt>{t("releaseChannel.verified")}</dt><dd className="mono dg-hash">{done.download.sha256}</dd>
        </dl>
      </div> : null}
    </CollapsibleCard>
    <ConfirmDialog open={plan !== null} onOpenChange={(open) => { if (!open && plan) dismiss(plan); }}
      title={t("releaseChannel.confirmTitle")} confirmLabel={t("releaseChannel.confirm")} cancelLabel={t("releaseChannel.cancel")}
      onConfirm={(typed) => { if (plan) download(plan, typed ?? ""); }} confirmText={plan?.confirmation_token ?? undefined}>
      <p>{t("releaseChannel.confirmBody")}</p>
      {plan?.candidate ? <dl className="dg-inset dg-kv">
        <dt>{t("releaseChannel.facts.file")}</dt><dd className="mono">{plan.candidate.asset_name}</dd>
        <dt>{t("releaseChannel.facts.size")}</dt><dd>{formatSize(plan.candidate.size, language)}</dd>
        <dt>{t("releaseChannel.destination")}</dt><dd className="mono">{plan.destination ?? ""}</dd>
        <dt>{t("releaseChannel.facts.sha256")}</dt><dd className="mono dg-hash">{plan.candidate.sha256}</dd>
      </dl> : null}
    </ConfirmDialog>
  </>;
}
