// Aprobación compartida por la transcripción y el detalle de la Bandeja.
// Sustituye al modal para parche/accion/plan; el modal queda solo para envio a la
// nube. La tarjeta muestra unicamente datos reales del evento `approval`: summary,
// files, diff y, si procede, el token de confirmacion estricta. No hay pildora de
// «aprobar siempre» ni «deshacer» porque el runtime no los expone.
import { createContext, useContext, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { DiffView } from "../diff/DiffView";
import { parseUnifiedDiff } from "../diff/unifiedDiff";
import { ActivityDots, Ic } from "../shell/Ic";
import { useNexoStore } from "../store";
import { approvalEventToView, type ApprovalModalViewModel } from "./ApprovalModal";
import { approvalKey, isInlineApprovalEvent, sameApprovalIdentity, useStrictToken, type ApprovalDecisionIdentity } from "./approvalLogic";
import { approvalFirstSeen, turnKey, useApprovalDecisions, type ApprovalDecisionRecord } from "./approvalDecisions";
import { formatElapsed } from "./stepsLogic";
import "./InlineApproval.css";

const MAX_CHIPS = 6;

export type ApprovalTitleLevel = 2 | 3 | 4 | 5 | 6;

/**
 * Nivel de encabezado del título cuando la tarjeta vive en una pantalla con jerarquía
 * propia (Bandeja). Sin valor, el título es un párrafo, como en el chat. La prop
 * `titleLevel` de la tarjeta tiene prioridad sobre este contexto.
 */
export const ApprovalTitleLevelContext = createContext<ApprovalTitleLevel | undefined>(undefined);

export interface InlineApprovalViewProps {
  readonly approval: ApprovalModalViewModel;
  /** Decision ya enviada y a la espera de respuesta del runtime. */
  readonly resolving?: boolean;
  /** Instante (ms) en que la aprobacion aparecio; alimenta el contador de espera. */
  readonly startedAt?: number;
  /** Nivel de encabezado (h2-h6) del título. Por defecto, un párrafo con el mismo aspecto. */
  readonly titleLevel?: ApprovalTitleLevel;
  readonly onApprove: (identity: ApprovalDecisionIdentity, typedToken: string) => void;
  readonly onReject: (identity: ApprovalDecisionIdentity) => void;
}

/**
 * Nadie tiene el foco: <body>, el contenedor principal (`#content`, tabIndex -1, no es un
 * control) o la propia tarjeta. Cualquier otro elemento enfocado es una persona usando
 * otro control y la tarjeta no debe quitarselo.
 */
export function focusIsFree(card: HTMLElement | null): boolean {
  const active = document.activeElement;
  if (!active || active === document.body || active === document.documentElement) return true;
  if (card?.contains(active)) return true;
  return active.id === "content";
}

function useElapsed(startedAt: number | undefined): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [startedAt]);
  return startedAt === undefined ? 0 : Math.max(0, now - startedAt);
}

function DiffBlocks({ diff }: { readonly diff: string }) {
  const { t } = useTranslation("chat");
  const parsed = useMemo(() => parseUnifiedDiff(diff), [diff]);
  if (parsed.files.length === 0) {
    return (
      <div className="cv-appr-diff-fallback rise">
        <p className="meta">{t("approval.diffUnreadable")}</p>
        <pre className="code">{diff}</pre>
      </div>
    );
  }
  return (
    <div className="cv-appr-diff-list rise">
      {parsed.files.map((file, index) => (
        <div className="cv-appr-diff" key={`${file.path}:${index}`}>
          <DiffView file={file} maxHeight={280} />
        </div>
      ))}
    </div>
  );
}

export function InlineApprovalView({ approval, resolving = false, startedAt, titleLevel, onApprove, onReject }: InlineApprovalViewProps) {
  const { t } = useTranslation("chat");
  const contextLevel = useContext(ApprovalTitleLevelContext);
  const level = titleLevel ?? contextLevel;
  const TitleTag = level === undefined ? "p" : (`h${level}` as const);
  const cardRef = useRef<HTMLElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [changesOpen, setChangesOpen] = useState(false);
  const idBase = useId().replace(/:/g, "-");
  const strict = approval.confirmStrict;
  const token = approval.confirmationToken ?? "";
  const { typed, setTyped, matches } = useStrictToken({
    strict,
    token,
    resetKey: `${approval.approvalInstanceId ?? ""}\u0000${approval.identity.jobId}\u0000${approval.identity.turnId}`,
  });
  const elapsed = useElapsed(startedAt);
  // Una aprobacion cloud o con shape desconocido NUNCA se decide en linea.
  const blocked = Boolean(approval.cloudKind || approval.invalidCloudKind || approval.cloudEgress);
  const canApprove = !blocked && matches && !resolving;

  // El runtime esta bloqueado a la espera de esta decision: el foco va a la tarjeta
  // (o al campo del token si es estricta) para decidir con el teclado, pero SOLO si
  // nadie lo tiene. Nunca se lo quita al compositor ni al control con el que se acaba
  // de navegar: un Enter para enviar el mensaje o un Esc reflejo decidirian sin querer.
  useEffect(() => {
    if (blocked) return;
    const card = cardRef.current;
    if (!focusIsFree(card)) return;
    const target = strict ? inputRef.current : card;
    target?.focus({ preventScroll: true });
  }, [approval.approvalInstanceId, approval.identity.turnId, approval.identity.jobId, strict, blocked]);

  if (blocked) return null;

  const approve = () => {
    if (canApprove) onApprove(approval.identity, strict ? typed : "");
  };
  const reject = () => {
    if (!resolving) onReject(approval.identity);
  };

  // Enter aprueba y Esc rechaza SOLO con el foco dentro de la tarjeta. Un Enter sobre
  // un boton activa ese boton (nunca aprueba por encima de «Rechazar»).
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.defaultPrevented || event.nativeEvent.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      reject();
      return;
    }
    if (event.key !== "Enter" || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target as HTMLElement;
    if (target.closest("button, a, summary, textarea")) return;
    event.preventDefault();
    approve();
  };

  const files = approval.files ?? [];
  const title = t(`approval.title.${approval.kind}`);
  const hasDiff = approval.kind === "patch" && Boolean(approval.diff);
  const titleId = `${idBase}-title`;
  const changesId = `${idBase}-changes`;

  return (
    <div className="cv-appr-wrap">
      <section
        ref={cardRef}
        className="rise cv-appr"
        aria-labelledby={titleId}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <div className="cv-appr-head">
          <span className="cv-appr-icon"><Ic name="shield" /></span>
          <div className="cv-appr-text">
            <TitleTag id={titleId} className="cv-appr-title">{title}</TitleTag>
            {approval.summary ? <p className="cv-appr-summary">{approval.summary}</p> : null}
            {approval.riskLevel ? <p className="meta" title={approval.riskReason}>
              {t(`approval.risk.${approval.riskLevel}`)}{approval.riskClass ? ` · ${approval.riskClass}` : ""}
            </p> : null}
          </div>
        </div>

        {files.length > 0 ? (
          <ul className="cv-appr-files" aria-label={t("approval.filesLabel")}>
            {files.slice(0, MAX_CHIPS).map((file) => (
              <li key={file} className="tag mono" title={file}><bdi>{file}</bdi></li>
            ))}
            {files.length > MAX_CHIPS ? <li className="meta">{t("approval.filesMore", { count: files.length - MAX_CHIPS })}</li> : null}
          </ul>
        ) : null}

        {hasDiff ? (
          <div className="cv-appr-changes">
            <button
              type="button"
              className="link cv-appr-toggle"
              aria-expanded={changesOpen}
              aria-controls={changesId}
              onClick={() => setChangesOpen((open) => !open)}
            >
              <Ic name={changesOpen ? "chevD" : "chevR"} size="s" />
              {changesOpen ? t("approval.hideChanges") : t("approval.viewChanges")}
              {files.length > 0 ? <span className="meta">{t("approval.files", { count: files.length })}</span> : null}
            </button>
            <div id={changesId} hidden={!changesOpen}>
              {changesOpen ? <DiffBlocks diff={approval.diff ?? ""} /> : null}
            </div>
          </div>
        ) : null}

        {strict ? (
          <div className="cv-appr-strict">
            <p className="cv-appr-strict-lead"><Ic name="shield" size="s" />{t("approval.strict.lead")}</p>
            <input
              className="field mono"
              value={token}
              readOnly
              tabIndex={-1}
              aria-label={t("approval.strict.hintLabel")}
              onFocus={(event) => event.currentTarget.blur()}
            />
            <label className="meta" htmlFor={`${idBase}-token`}>{t("approval.strict.inputLabel")}</label>
            <input
              id={`${idBase}-token`}
              ref={inputRef}
              className={`field mono${typed.length > 0 && !matches ? " is-invalid" : ""}`}
              value={typed}
              onChange={(event) => setTyped(event.target.value)}
              autoComplete="off"
              autoCorrect="off"
              spellCheck={false}
              placeholder={t("approval.strict.placeholder")}
              aria-invalid={typed.length > 0 && !matches ? true : undefined}
              aria-describedby={`${idBase}-token-status`}
            />
            <span id={`${idBase}-token-status`} className={`meta cv-appr-token-status${matches ? " ok" : ""}`} aria-live="polite">
              {matches ? t("approval.strict.ok") : t("approval.strict.mismatch")}
            </span>
          </div>
        ) : null}

        <div className="cv-appr-foot">
          <span className="meta">
            <span className="kbd">Enter</span> {t("approval.keyApprove")} · <span className="kbd">Esc</span> {t("approval.keyReject")}
          </span>
          <span className="grow" />
          <button type="button" className="btn ghost" onClick={reject} disabled={resolving}>
            {t("approval.reject")}
          </button>
          <button
            type="button"
            className="btn pri"
            onClick={approve}
            disabled={!canApprove}
            title={!matches ? t("approval.approveNeedsToken") : undefined}
          >
            {t("approval.approve")}
          </button>
        </div>
      </section>
      <div className="cv-appr-wait">
        <ActivityDots size={20} />
        <span>{resolving ? t("approval.sending") : t("approval.waiting")}</span>
        <span className="meta mono" aria-hidden="true">{formatElapsed(elapsed)}</span>
      </div>
    </div>
  );
}

/**
 * Contenedor: conecta con el store la aprobacion pendiente de la conversacion activa o,
 * si se indica `conversationId` (Bandeja global), la de esa conversacion.
 */
export function InlineApproval({ conversationId }: { conversationId?: string } = {}) {
  const pick = (state: ReturnType<typeof useNexoStore.getState>) =>
    conversationId === undefined ? state.pendingApproval : state.conversationsById[conversationId]?.pendingApproval ?? null;
  const event = useNexoStore(pick);
  const resolving = useNexoStore((state) => (event ? state.conversationsById[event.conversation_id]?.sendPending ?? false : false));
  const approveFor = useNexoStore((state) => state.approveFor);
  const rejectFor = useNexoStore((state) => state.rejectFor);
  const record = useApprovalDecisions((state) => state.record);
  const view = useMemo(() => (event ? approvalEventToView(event) : null), [event]);
  if (!event || !view || !isInlineApprovalEvent(event) || view.cloudKind || view.invalidCloudKind) return null;

  const decide = (identity: ApprovalDecisionIdentity, decision: "approved" | "rejected", send: () => boolean) => {
    // Misma guarda anti-stale que el modal: solo se decide sobre el evento vigente.
    const current = pick(useNexoStore.getState());
    if (current !== event || !sameApprovalIdentity(identity, view.identity)) return;
    if (!send()) return;
    record({
      key: approvalKey(event.conversation_id, identity),
      conversationId: event.conversation_id,
      turnId: identity.turnId,
      kind: view.kind,
      summary: view.summary,
      decision,
      at: Date.now(),
    });
  };

  return (
    <InlineApprovalView
      approval={view}
      resolving={resolving}
      startedAt={approvalFirstSeen(approvalKey(event.conversation_id, view.identity))}
      onApprove={(identity, typedToken) => decide(identity, "approved", () => approveFor(event.conversation_id, identity.turnId, identity.jobId, typedToken))}
      onReject={(identity) => decide(identity, "rejected", () => rejectFor(event.conversation_id, identity.turnId, identity.jobId))}
    />
  );
}

/** Fila `.act` «Aprobaste/Rechazaste …» (sin «Deshacer»: el runtime no lo ofrece). */
export function ApprovalDecisionRow({ record }: { readonly record: ApprovalDecisionRecord }) {
  const { t } = useTranslation("chat");
  const approved = record.decision === "approved";
  return (
    <div className="act cv-act rise" role="group" aria-label={`${approved ? t("approval.approved") : t("approval.rejected")} ${record.summary}`}>
      <Ic name={approved ? "check" : "x"} style={{ color: approved ? "var(--ok)" : "var(--bad)" }} />
      <span>{approved ? t("approval.approved") : t("approval.rejected")}</span>
      <span className="mono cv-act-sum" title={record.summary}>{record.summary}</span>
    </div>
  );
}

/** Decisiones de un turno, salvo la que sigue pendiente (reintento tras error). */
export function ApprovalDecisionRows({ conversationId, turnId }: { readonly conversationId: string; readonly turnId: string }) {
  const records = useApprovalDecisions((state) => state.byTurn[turnKey(conversationId, turnId)]);
  const pending = useNexoStore((state) => state.pendingApproval);
  if (!records || records.length === 0) return null;
  const pendingKey = pending ? approvalKey(pending.conversation_id, { turnId: pending.turn_id, jobId: pending.job_id ?? "" }) : null;
  const visible = records.filter((record) => record.key !== pendingKey);
  if (visible.length === 0) return null;
  return (
    <>
      {visible.map((record) => (
        <ApprovalDecisionRow key={record.key} record={record} />
      ))}
    </>
  );
}
