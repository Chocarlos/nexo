// Diagnostico y sistema (Diagnostico.dc.html). Muestra SOLO lo que el runtime informa de
// verdad: estado del motor y del protocolo, alcance de la conversacion, snapshot de
// `status`, registro, actividad y estado de credenciales. Doctor, product-check, aislamiento,
// API local, licencia y version llegan por `diagnostics.get/run` (feature `diagnostics_view`,
// prop `product`, ver RuntimeDiagnosticsScreen); sin esa feature se declaran «no disponible
// todavia». Las claves que el
// runtime envie y aqui no se sepan etiquetar van a «Detalles tecnicos» (plegado).
import { BlockedHelp } from "../components/BlockedHelp";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { Button, Icon, Pill, Segmented, type PillTone } from "../ui";
import { useUiStore } from "../uiStore";
import type { IconName } from "../ui/iconPaths";
import {
  CAPABILITY_KEYS, countLogs, isRecord, logKind, SCOPE_LISTS, SCOPE_SCALARS, SNAPSHOT_LISTS, SNAPSHOT_SCALARS,
  formatSnapshot, splitKeys, stringifyValue, summarizeCapabilities, summarizeCredentials, workingDirectories, type DiagRow, type Json,
} from "./diagnosticsModel";
import { DiagnosticsProduct, type DiagnosticsProductProps } from "./DiagnosticsProduct";
import "./diagnostics.css";

const MAX_LOGS = 100;
const MAX_ACTIVITIES = 60;
const ENGINE_TONE = { starting: "acc", ready: "ok", reconnecting: "warn", down: "bad" } as const satisfies Record<string, PillTone>;
const LOG_TONE = { error: "bad", warn: "warn", info: "mut" } as const satisfies Record<string, PillTone>;
const UNAVAILABLE: ReadonlyArray<{ key: "doctor" | "productCheck" | "isolation" | "api" | "license" | "updates"; icon: IconName }> = [
  { key: "doctor", icon: "shieldOk" },
  { key: "productCheck", icon: "activity" },
  { key: "isolation", icon: "box" },
  { key: "api", icon: "api" },
  { key: "license", icon: "badge" },
  { key: "updates", icon: "refresh" },
];

type LogFilter = "all" | "problems";
type Translate = (key: string, options?: Record<string, unknown>) => string;

export function DiagnosticsScreen({ product, maintenance }: { product?: DiagnosticsProductProps; maintenance?: React.ReactNode } = {}) {
  const { t } = useTranslation("diagnostics");
  const sidecarState = useNexoStore((s) => s.sidecarState);
  const sidecarReason = useNexoStore((s) => s.sidecarReason);
  const protocolOk = useNexoStore((s) => s.protocolOk);
  const protocolReported = useNexoStore((s) => s.protocolReported);
  const capabilities = useNexoStore((s) => s.capabilities);
  const parallelism = useNexoStore((s) => s.parallelism);
  const snapshot = useNexoStore((s) => s.statusSnapshot);
  const scope = useNexoStore((s) => s.conversationScope);
  const workspace = useNexoStore((s) => s.workspace);
  const logs = useNexoStore((s) => s.logs);
  const activities = useNexoStore((s) => s.activities);
  const credentials = useNexoStore((s) => s.credentials);
  const activeConversationId = useNexoStore((s) => s.activeConversationId);
  const requestStatus = useNexoStore((s) => s.requestStatus);
  const requestConversation = useNexoStore((s) => s.requestConversation);
  const refreshCredentials = useNexoStore((s) => s.refreshCredentials);
  const [filter, setFilter] = useState<LogFilter>("all");
  const [notice, setNotice] = useState<string | null>(null);
  const focus = useUiStore((s) => s.diagnosticsFocus);
  const clearFocus = useUiStore((s) => s.clearDiagnosticsFocus);

  // Venir de Ajustes (licencia / actualizaciones): las tarjetas ya montaron abiertas; aqui se lleva la vista hasta la primera.
  useEffect(() => {
    if (!focus) return;
    const target = focus === "license" ? "dg-license" : (document.getElementById("dg-updates") ? "dg-updates" : "dg-channel");
    document.getElementById(target)?.scrollIntoView?.({ block: "start" });
    clearFocus();
  }, [focus, clearFocus]);

  // Al abrir la pantalla se pide el estado actual (sin conversacion o sin bridge no hace nada).
  useEffect(() => {
    requestStatus();
    refreshCredentials();
  }, [requestStatus, refreshCredentials]);

  const tt = t as unknown as Translate;
  const snapshotView = useMemo(() => splitKeys(snapshot, SNAPSHOT_SCALARS, SNAPSHOT_LISTS), [snapshot]);
  const scopeView = useMemo(() => splitKeys(scope, SCOPE_SCALARS, SCOPE_LISTS, ["working_directories"]), [scope]);
  const folders = useMemo(() => workingDirectories(scope), [scope]);
  const capabilityUnknown = useMemo(
    () => splitKeys(capabilities, [], [], CAPABILITY_KEYS).unknown,
    [capabilities],
  );
  const capabilitySummary = useMemo(() => summarizeCapabilities(capabilities), [capabilities]);
  const credentialSummary = useMemo(() => summarizeCredentials(credentials), [credentials]);
  const { warnings, errors } = useMemo(() => countLogs(logs), [logs]);
  const visibleLogs = useMemo(
    () => logs.filter((line) => filter === "all" || logKind(line.level) !== "info").slice(-MAX_LOGS),
    [logs, filter],
  );
  const recentActivities = useMemo(() => activities.slice(-MAX_ACTIVITIES), [activities]);

  const ready = sidecarState === "ready";
  const canRefresh = ready && activeConversationId !== null;
  const hasTechnical = snapshotView.unknown.length > 0 || scopeView.unknown.length > 0 || capabilityUnknown.length > 0;
  const protocolLabel = protocolOk === true
    ? t("engine.protocolOk")
    : protocolOk === false ? t("engine.protocolBad") : t("engine.protocolPending");

  const refresh = () => {
    setNotice(null);
    requestStatus();
    requestConversation();
    refreshCredentials();
  };

  const copyReport = async () => {
    const report = buildReport({
      t: tt, sidecarState, sidecarReason, protocolLabel, protocolReported, capabilities, parallelism, workspace,
      snapshotRows: snapshotView.rows, scopeRows: scopeView.rows, warnings, errors,
      logs: visibleLogs.map((line) => `[${line.level}] ${line.message}`),
    });
    try {
      await navigator.clipboard.writeText(report);
      setNotice(t("copied"));
    } catch {
      setNotice(t("copyFailed"));
    }
  };

  return (
    <div className="page dg" role="region" aria-labelledby="dg-title">
      <header className="dg-head">
        <div className="dg-head__text">
          <h1 className="h1" id="dg-title">{t("title")}</h1>
          <p className="dg-sub">{t("subtitle")}</p>
        </div>
        <Button icon="refresh" onPress={refresh} isDisabled={!canRefresh}>{t("refresh")}</Button>
        <Button variant="ghost" icon="copy" onPress={() => void copyReport()}>{t("copy")}</Button>
      </header>
      <p className="dg-notice" role="status" aria-live="polite">{notice}</p>

      <div className="kpis dg-kpis">
        <div className="kpi">
          <span className="meta">{t("kpi.engine")}</span>
          <b className="dg-kpi--sm"><Pill tone={ENGINE_TONE[sidecarState]}>{t(`engine.${sidecarState}`)}</Pill></b>
        </div>
        <div className="kpi">
          <span className="meta">{t("kpi.protocol")}</span>
          <b className="dg-kpi--sm"><Pill tone={protocolOk === true ? "ok" : protocolOk === false ? "bad" : "mut"}>{protocolLabel}</Pill></b>
        </div>
        <div className="kpi">
          <span className="meta">{t("kpi.warnings")}</span>
          <b className={warnings > 0 ? "dg-warn" : undefined}>{warnings}</b>
        </div>
        <div className="kpi">
          <span className="meta">{t("kpi.errors")}</span>
          <b className={errors > 0 ? "dg-bad" : undefined}>{errors}</b>
        </div>
      </div>

      <Section id="dg-engine" title={t("engine.title")}>
        <dl className="dg-facts">
          <Fact label={t("engine.state")}><Pill tone={ENGINE_TONE[sidecarState]}>{t(`engine.${sidecarState}`)}</Pill></Fact>
          {sidecarReason ? <Fact label={t("engine.reason")}><span className="dg-bad dg-wrap">{sidecarReason}</span></Fact> : null}
          <Fact label={t("engine.protocol")}>
            <Pill tone={protocolOk === true ? "ok" : protocolOk === false ? "bad" : "mut"}>{protocolLabel}</Pill>
          </Fact>
          {protocolReported ? <Fact label={t("engine.protocolVersion")}><span className="mono">{protocolReported}</span></Fact> : null}
          {capabilities ? (
            <>
              {typeof capabilities.streaming === "boolean" ? <Fact label={t("engine.streaming")}>{yesNo(t, capabilities.streaming)}</Fact> : null}
              {typeof capabilities.network === "boolean" ? <Fact label={t("engine.network")}>{yesNo(t, capabilities.network)}</Fact> : null}
              {typeof capabilities.processing === "string" ? <Fact label={t("engine.processing")}>{processingLabel(tt, capabilities.processing)}</Fact> : null}
              {capabilitySummary.requests ? <Fact label={t("engine.requests")}><span className="num">{capabilitySummary.requests.length}</span></Fact> : null}
              {capabilitySummary.events ? <Fact label={t("engine.events")}><span className="num">{capabilitySummary.events.length}</span></Fact> : null}
              {capabilitySummary.features ? (
                <Fact label={t("engine.features")}>
                  <span className="mono dg-wrap">
                    {capabilitySummary.features.length > 0
                      ? capabilitySummary.features.map((feature) => `${feature.name} v${feature.version}`).join(", ")
                      : t("engine.featuresNone")}
                  </span>
                </Fact>
              ) : null}
            </>
          ) : null}
          <Fact label={t("engine.parallelism")}><span className="num">{parallelism}</span></Fact>
        </dl>
        {!capabilities ? <p className="meta">{t("engine.noHandshake")}</p> : null}
      </Section>

      <Section id="dg-scope" title={t("scope.title")}>
        <dl className="dg-facts">
          <Fact label={t("scope.workspace")}><span className="mono dg-wrap">{workspace ?? t("none")}</span></Fact>
          {scopeView.rows.map((row) => (
            <Fact key={row.key} label={t(row.key === "title" ? "scope.title_" : `scope.${row.key}`)}>
              <span className={row.key === "title" || row.key === "permission_mode" || row.key === "reasoning_effort" ? undefined : "mono dg-wrap"}>
                {formatScope(tt, row)}
              </span>
            </Fact>
          ))}
          {scopeView.lists.map((list) => (
            <Fact key={list.key} label={t(`scope.${list.key}`)}>
              <ul className="dg-list mono">{list.items.map((item) => <li key={item} className="dg-wrap">{item}</li>)}</ul>
            </Fact>
          ))}
          {folders.length > 0 ? (
            <Fact label={t("scope.working_directories")}>
              <ul className="dg-list">
                {folders.map((folder) => (
                  <li key={folder.path} className="dg-folder">
                    <span className="mono dg-wrap">{folder.path}</span>
                    {folder.role ? <Pill tone="mut">{roleLabel(tt, folder.role)}</Pill> : null}
                    <Pill tone={folder.available ? "ok" : "bad"}>{folder.available ? t("scope.available") : t("scope.unavailable")}</Pill>
                  </li>
                ))}
              </ul>
            </Fact>
          ) : null}
        </dl>
        {scope === null || (scopeView.rows.length === 0 && folders.length === 0) ? <p className="meta">{t("scope.empty")}</p> : null}
      </Section>

      <Section id="dg-mission" title={t("mission.title")}>
        {snapshot === null ? (
          <p className="meta">{t("mission.empty")}</p>
        ) : snapshotView.rows.length === 0 && snapshotView.lists.length === 0 ? (
          <p className="meta">{t("mission.idle")}</p>
        ) : (
          <dl className="dg-facts">
            {snapshotView.rows.map((row) => (
              <Fact key={row.key} label={t(`snapshot.${row.key}`)}>
                <span className={isPathKey(row.key) ? "mono dg-wrap" : "dg-wrap"}>{formatSnapshot(tt, row)}</span>
                {row.key === "blocked_reason" ? <BlockedHelp reason={row.value} /> : null}
              </Fact>
            ))}
            {snapshotView.lists.map((list) => (
              <Fact key={list.key} label={t(`snapshot.${list.key}`)}>
                <details className="dg-more">
                  <summary>{t("mission.items", { count: list.items.length })}</summary>
                  <ul className="dg-list mono">{list.items.map((item, index) => <li key={`${index}-${item}`} className="dg-wrap">{item}</li>)}</ul>
                </details>
              </Fact>
            ))}
          </dl>
        )}
      </Section>

      <Section id="dg-credentials" title={t("credentials.title")}>
        {credentialSummary.total === 0 ? (
          <p className="meta">{t("credentials.none")}</p>
        ) : (
          <ul className="dg-list">
            {Object.entries(credentialSummary.stored).map(([storage, count]) => (
              <li key={storage}>{t("credentials.store", { count, storage: storageLabel(tt, storage) })}</li>
            ))}
            {credentialSummary.environment > 0 ? <li>{t("credentials.environment", { count: credentialSummary.environment })}</li> : null}
            {credentialSummary.missing > 0 ? <li>{t("credentials.missing", { count: credentialSummary.missing })}</li> : null}
          </ul>
        )}
        <p className="meta">{t("credentials.hint")}</p>
      </Section>

      <Section
        id="dg-logs"
        title={t("logs.title")}
        aside={
          <Segmented<LogFilter>
            aria-label={t("logs.filterLabel")}
            value={filter}
            onChange={setFilter}
            options={[{ id: "all", label: t("logs.all") }, { id: "problems", label: t("logs.problems") }]}
          />
        }
      >
        {visibleLogs.length === 0 ? (
          <p className="meta">{filter === "all" ? t("logs.empty") : t("logs.emptyProblems")}</p>
        ) : (
          <>
            <p className="meta">{t("logs.shown", { count: visibleLogs.length })}</p>
            <ol className="dg-logs" tabIndex={0} aria-label={t("logs.title")}>
              {visibleLogs.map((line) => (
                <li key={line.id} className="dg-log">
                  <Pill tone={LOG_TONE[logKind(line.level)]}>{t(`logs.levels.${logKind(line.level)}`)}</Pill>
                  <span className="mono dg-wrap">{line.message}</span>
                </li>
              ))}
            </ol>
          </>
        )}
      </Section>

      <Section id="dg-activity" title={t("activity.title")}>
        {recentActivities.length === 0 ? (
          <p className="meta">{t("activity.empty")}</p>
        ) : (
          <ol className="dg-logs" tabIndex={0} aria-label={t("activity.title")}>
            {recentActivities.map((item) => (
              <li key={item.id} className="dg-log dg-log--stack">
                <span className="mono">{item.kind}</span>
                <details className="dg-more">
                  <summary>{t("activity.data")}</summary>
                  <pre className="code">{stringifyValue(item.payload)}</pre>
                </details>
              </li>
            ))}
          </ol>
        )}
      </Section>

      {product ? (
        <Section id="dg-product" title={t("product.title")}>
          <DiagnosticsProduct {...product} />
        </Section>
      ) : <Section id="dg-unavailable" title={t("unavailable.title")}>
        <p className="dg-sub">{t("unavailable.hint")}</p>
        <ul className="card dg-unavail">
          {UNAVAILABLE.map((item) => (
            <li key={item.key}>
              <Icon name={item.icon} />
              <div className="dg-unavail__text">
                <span className="dg-unavail__title">{t(`unavailable.${item.key}.title`)}</span>
                <span className="meta">{t(`unavailable.${item.key}.desc`)}</span>
              </div>
              <Pill tone="mut">{t("unavailable.pill")}</Pill>
            </li>
          ))}
        </ul>
      </Section>}

      {maintenance ? (
        <section className="dg-section" aria-labelledby="dg-maintenance">
          <div className="dg-section__head"><h2 className="h2" id="dg-maintenance">{t("maintenance.sectionTitle")}</h2></div>
          <div className="dg-stack">{maintenance}</div>
        </section>
      ) : null}

      {hasTechnical ? (
        <details className="card dg-tech">
          <summary>{t("technical.title")}</summary>
          <p className="meta">{t("technical.hint")}</p>
          <TechnicalGroup title={t("technical.snapshot")} rows={snapshotView.unknown} />
          <TechnicalGroup title={t("technical.capabilities")} rows={capabilityUnknown} />
          <TechnicalGroup title={t("technical.scope")} rows={scopeView.unknown} />
        </details>
      ) : null}
    </div>
  );
}

function Section({ id, title, aside, children }: { id: string; title: string; aside?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="dg-section" aria-labelledby={id}>
      <div className="dg-section__head">
        <h2 className="h2" id={id}>{title}</h2>
        {aside}
      </div>
      <div className="card dg-card">{children}</div>
    </section>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </>
  );
}

function TechnicalGroup({ title, rows }: { title: string; rows: readonly DiagRow[] }) {
  if (rows.length === 0) return null;
  return (
    <div className="dg-tech__group">
      <h3 className="lbl">{title}</h3>
      <dl className="dg-facts dg-facts--mono">
        {rows.map((row) => (
          <Fact key={row.key} label={row.key}>
            <span className="dg-wrap">{stringifyValue(row.value)}</span>
          </Fact>
        ))}
      </dl>
    </div>
  );
}

function yesNo(t: (key: string) => string, value: boolean): string {
  return value ? t("yes") : t("no");
}

function processingLabel(t: Translate, value: string): string {
  const known = ["threaded_cancelable"];
  return known.includes(value) ? t(`engine.processingValues.${value}`) : value;
}

function storageLabel(t: Translate, storage: string): string {
  return ["dpapi", "keyring", "file"].includes(storage) ? t(`credentials.${storage}`) : t("credentials.other");
}

/** Rol de carpeta del runtime (conversation_scope.py: primary | additional); otro valor se muestra tal cual. */
function roleLabel(t: Translate, role: string): string {
  return role === "primary" || role === "additional" ? t(`scope.roles.${role}`) : role;
}

function isPathKey(key: string): boolean {
  return key === "report_path" || key === "artifacts_path" || key === "dashboard_url_hint" || key === "active_job_id";
}

function formatScope(t: Translate, row: DiagRow): string {
  if (row.key === "permission_mode" && typeof row.value === "string" && ["ask", "accept_edits", "automatic"].includes(row.value)) {
    return t(`scope.permission.${row.value}`);
  }
  return stringifyValue(row.value);
}

interface ReportInput {
  readonly t: Translate;
  readonly sidecarState: string;
  readonly sidecarReason: string | null;
  readonly protocolLabel: string;
  readonly protocolReported: string | null;
  readonly capabilities: Json | null;
  readonly parallelism: number;
  readonly workspace: string | null;
  readonly snapshotRows: readonly DiagRow[];
  readonly scopeRows: readonly DiagRow[];
  readonly warnings: number;
  readonly errors: number;
  readonly logs: readonly string[];
}

/** Informe en texto plano con lo mismo que muestra la pantalla (datos ya redactados por el bridge). */
function buildReport(input: ReportInput): string {
  const { t } = input;
  const line = (label: string, value: string) => `${label}: ${value}`;
  const out: string[] = [t("report.title"), ""];
  out.push(`## ${t("engine.title")}`);
  out.push(line(t("engine.state"), t(`engine.${input.sidecarState}`)));
  if (input.sidecarReason) out.push(line(t("engine.reason"), input.sidecarReason));
  out.push(line(t("engine.protocol"), input.protocolLabel));
  if (input.protocolReported) out.push(line(t("engine.protocolVersion"), input.protocolReported));
  if (input.capabilities && isRecord(input.capabilities)) {
    for (const key of ["streaming", "network"] as const) {
      const value = input.capabilities[key];
      if (typeof value === "boolean") out.push(line(t(`engine.${key}`), yesNo(t, value)));
    }
  }
  out.push(line(t("engine.parallelism"), String(input.parallelism)));
  out.push("", `## ${t("scope.title")}`, line(t("scope.workspace"), input.workspace ?? t("none")));
  for (const row of input.scopeRows) out.push(line(t(row.key === "title" ? "scope.title_" : `scope.${row.key}`), formatScope(t, row)));
  out.push("", `## ${t("mission.title")}`);
  for (const row of input.snapshotRows) out.push(line(t(`snapshot.${row.key}`), formatSnapshot(t, row)));
  out.push("", `## ${t("logs.title")}`, line(t("kpi.warnings"), String(input.warnings)), line(t("kpi.errors"), String(input.errors)));
  out.push(...input.logs);
  return out.join("\n");
}
