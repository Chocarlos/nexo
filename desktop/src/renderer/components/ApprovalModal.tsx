// Modal de aprobacion SOLO para envio a la nube (cloud_fallback / provider_egress).
// Las aprobaciones de parche, accion y plan viven en linea (InlineApproval).
// La vista recibe exclusivamente metadatos presentables: nunca rutas,
// credenciales, headers ni argumentos crudos del proveedor.
import { useId } from "react";
import { useTranslation } from "react-i18next";
import type { ApprovalKind } from "../../shared/protocol";
import { ChangesPanel } from "../diff/ChangesPanel";
import { useNexoStore } from "../store";
import { Button, Dialog, DialogBody, DialogFooter, Icon, Pill, type PillTone } from "../ui";
import { isInlineApprovalEvent, sameApprovalIdentity, useStrictToken, type ApprovalDecisionIdentity } from "./approvalLogic";
import { safeAttachmentName } from "./AttachmentList";
import { MAX_ATTACHMENT_IDS } from "./experienceTypes";
import "./cloudApproval.css";

export type CloudApprovalKindView = "cloud_fallback" | "provider_egress";
// Boundary deliberadamente tolerante: las pruebas adversariales y el renderer
// deben poder presentar fail-closed un payload desconocido, no convencer a
// TypeScript de que ya era un manifiesto confiable.
export interface ApprovalEventViewInput {
  readonly type: "approval";
  readonly conversation_id?: string;
  readonly turn_id: string;
  readonly job_id?: string;
  readonly approval_id?: unknown;
  readonly kind: ApprovalKind | CloudApprovalKindView;
  readonly confirm_strict: boolean;
  readonly confirmation_token?: string;
  readonly risk_level?: "low" | "medium" | "high";
  readonly risk_class?: string;
  readonly risk_reason?: string;
  readonly summary: string;
  readonly files?: readonly string[];
  readonly diff?: string;
  readonly egress?: unknown;
  readonly cloud_kind?: unknown;
}

export type { ApprovalDecisionIdentity };

export interface CloudAttachmentEgressView {
  readonly displayName: string;
  readonly sizeBytes: number;
  readonly mediaType: string;
  readonly sha256: string;
}

export interface CloudEgressView {
  readonly destination: string;
  readonly provider: string;
  readonly model: string;
  readonly retention: string;
  readonly delivery: string;
  readonly attachments: readonly CloudAttachmentEgressView[];
}

export interface ApprovalModalViewModel {
  readonly identity: ApprovalDecisionIdentity;
  // Clave de instancia interna para reset/anti-stale. Nunca cruza el callback
  // de decision, cuyo contrato wire es exactamente turnId + jobId.
  readonly approvalInstanceId?: string;
  readonly kind: ApprovalKind;
  readonly confirmStrict: boolean;
  readonly riskLevel?: "low" | "medium" | "high";
  readonly riskClass?: string;
  readonly riskReason?: string;
  readonly confirmationToken?: string;
  readonly summary: string;
  readonly files?: readonly string[];
  readonly diff?: string;
  readonly cloudKind?: CloudApprovalKindView;
  readonly invalidCloudKind?: boolean;
  readonly cloudEgress?: CloudEgressView;
}

export interface ApprovalModalViewProps {
  readonly approval: ApprovalModalViewModel;
  readonly resolving?: boolean;
  readonly onApprove: (
    identity: ApprovalDecisionIdentity,
    typedToken: string,
  ) => void;
  readonly onReject: (identity: ApprovalDecisionIdentity) => void;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function boundedText(value: unknown, fallback: string, limit = 160): string {
  if (typeof value !== "string") return fallback;
  const clean = value
    .replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, " ")
    .trim()
    .slice(0, limit);
  return clean || fallback;
}

function optionalText(value: unknown, limit = 160): string | undefined {
  if (typeof value !== "string") return undefined;
  const clean = boundedText(value, "", limit);
  return clean || undefined;
}

function safeSize(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value
    : undefined;
}

const UNSAFE_CONTROL_OR_BIDI = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;
const SECRET_MARKER = /(?:^|[^a-z0-9])(?:bearer|authorization|tokens?|(?:access|refresh|auth)[-_ ]?tokens?|(?:access|private)[-_ ]?keys?|secrets?|client[-_ ]?secrets?|password(?:[-_ ]?hash)?|passwd|credential(?:s|[-_ ]?ids?)?|api[-_ ]?keys?)(?:$|[^a-z0-9])|-----BEGIN|(?:^|[^a-z0-9])(?:sk-[a-z0-9]{8,}|gh[pousr]_[a-z0-9]{8,}|github_pat_[a-z0-9_]{8,}|glpat-[a-z0-9_-]{8,}|xox[baprs]-[a-z0-9-]{8,}|AIza[0-9a-z_-]{20,}|ya29\.[0-9a-z_-]{20,}|(?:AKIA|ASIA)[A-Z0-9]{12,})/i;
const HIGH_ENTROPY_SECRET = /(?:^|[^A-Za-z0-9])[A-Za-z0-9+/_-]{40,}(?:$|[^A-Za-z0-9])/;
const LOCAL_PATH = /(?:^[a-z]:|^\\\\|^\/\/(?![a-z][a-z0-9+.-]*:)|^\/(?!\/)|^~[\\/]|^\.\.?[\\/])/i;
const SAFE_LABEL = /^[\p{L}\p{N}][\p{L}\p{N} ._-]*$/u;
const SAFE_MODEL = /^[A-Za-z0-9][A-Za-z0-9._:+-]*(?:\/[A-Za-z0-9][A-Za-z0-9._:+-]*)*$/;
const SAFE_MIME = /^[a-z0-9][a-z0-9!#$&^_.+-]{0,126}\/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$/i;
const SAFE_RETENTION = /^(?:request|provider|none|sin persistencia|sin retencion|no retention|zero data retention|[1-9][0-9]{0,3} (?:dias?|days?|horas?|hours?|minutos?|minutes?))$/i;
const SAFE_DELIVERY = /^(?:auto|inline|files|upload|https|https cifrado|tls(?: 1\.[23])?|encrypted https|cifrado en transito)$/i;
const SAFE_API_PATH = /^(?:|\/|\/(?:v[1-9][0-9]*|api)(?:\/[A-Za-z0-9][A-Za-z0-9._~-]*)*)$/i;
const LOOPBACK_AUTHORITY = /^(?:127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?$/i;
const REMOTE_HTTPS_AUTHORITY = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])(?::([1-9][0-9]{0,4}))?$/i;
const URI_MODEL_SCHEME = /(?:^|[\/:])(?:(?:https?|file|ftp|data|javascript|mailto|ssh|wss?):|[a-z][a-z0-9+.-]*:(?:\/|[a-z]:\/))/i;

function hasValidAuthority(authority: string, loopback: boolean): boolean {
  const match = authority.match(loopback ? LOOPBACK_AUTHORITY : REMOTE_HTTPS_AUTHORITY);
  if (!match) return false;
  const port = match[1];
  return port === undefined || Number(port) <= 65_535;
}

function safeManifestText(value: unknown, limit: number): string | undefined {
  if (typeof value !== "string" || value.length === 0 || value.length > limit || value !== value.trim()) {
    return undefined;
  }
  if (
    UNSAFE_CONTROL_OR_BIDI.test(value)
    || SECRET_MARKER.test(value)
    || HIGH_ENTROPY_SECRET.test(value)
    || /[|;]/.test(value)
  ) {
    return undefined;
  }
  return value;
}

function safeDestination(value: unknown): string | undefined {
  const text = safeManifestText(value, 240);
  if (!text || LOCAL_PATH.test(text) || text.includes("\\")) return undefined;
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) {
    const isHttps = text.startsWith("https://");
    const isLoopbackHttp = text.startsWith("http://");
    if (
      (!isHttps && !isLoopbackHttp)
      || text.includes("?")
      || text.includes("#")
      || text.includes("@")
      || text.includes("%")
    ) {
      return undefined;
    }
    try {
      const url = new URL(text);
      const schemePrefix = isLoopbackHttp ? "http://" : "https://";
      const authority = text.slice(schemePrefix.length).split("/", 1)[0] ?? "";
      const encodedPath = text.slice(schemePrefix.length + authority.length);
      const decodedPath = decodeURIComponent(encodedPath);
      const loopbackHost = url.hostname === "127.0.0.1"
        || url.hostname === "localhost"
        || url.hostname === "[::1]";
      if (
        url.protocol !== (isLoopbackHttp ? "http:" : "https:")
        || authority.includes("@")
        || url.username.length > 0
        || url.password.length > 0
        || url.search.length > 0
        || url.hash.length > 0
        || (isLoopbackHttp ? !loopbackHost : false)
        || !hasValidAuthority(authority, isLoopbackHttp)
        || decodedPath.split("/").some((segment) => segment === "." || segment === "..")
        || UNSAFE_CONTROL_OR_BIDI.test(decodedPath)
        || SECRET_MARKER.test(decodedPath)
        || HIGH_ENTROPY_SECRET.test(decodedPath)
        || /[\\?#=|;]/.test(decodedPath)
        || /%[0-9a-f]{2}/i.test(decodedPath)
        || decodedPath.startsWith("//")
        || !SAFE_API_PATH.test(decodedPath)
        || /^\/(?:home|users|root|etc|usr|bin|sbin|var|tmp|opt|srv|mnt|private|dev|proc|run|sys|boot)(?:\/|$)/i.test(decodedPath)
        || /(?:^|\/)[a-z]:/i.test(decodedPath)
      ) return undefined;
      return text;
    } catch {
      return undefined;
    }
  }
  if (text.includes("/") || text.includes(":") || text.includes("@")) return undefined;
  return SAFE_LABEL.test(text) ? text : undefined;
}

function safeProvider(value: unknown): string | undefined {
  const text = safeManifestText(value, 80);
  return text && !LOCAL_PATH.test(text) && !/[\\/@:=]/.test(text) && SAFE_LABEL.test(text)
    ? text
    : undefined;
}

function safeModel(value: unknown): string | undefined {
  const text = safeManifestText(value, 128);
  return text
    && !LOCAL_PATH.test(text)
    && !URI_MODEL_SCHEME.test(text)
    && !text.includes("://")
    && !text.includes("..")
    && !text.includes("\\")
    && !/(?:^|\/)[a-z]:\//i.test(text)
    && SAFE_MODEL.test(text)
    ? text
    : undefined;
}

function safeRetention(value: unknown): string | undefined {
  const text = safeManifestText(value, 64);
  return text && !LOCAL_PATH.test(text) && !/[\\/@:=]/.test(text) && SAFE_RETENTION.test(text)
    ? text
    : undefined;
}

function safeDelivery(value: unknown): string | undefined {
  const text = safeManifestText(value, 40);
  return text && !LOCAL_PATH.test(text) && !/[\\/@:=]/.test(text) && SAFE_DELIVERY.test(text)
    ? text
    : undefined;
}

function safeDisplayName(value: unknown): string | undefined {
  const text = safeManifestText(value, 120);
  return text
    && text !== "."
    && text !== ".."
    && text !== "~"
    && !/^\.env(?:\.|$)/i.test(text)
    && !LOCAL_PATH.test(text)
    && !/[\\/:]/.test(text)
    ? text
    : undefined;
}

function safeMediaType(value: unknown): string | undefined {
  const text = safeManifestText(value, 255);
  return text && SAFE_MIME.test(text) ? text : undefined;
}

function safeSha256(value: unknown): string | undefined {
  return typeof value === "string" && /^[a-f0-9]{64}$/i.test(value)
    ? value
    : undefined;
}

function parseCloudDiscriminator(event: unknown): {
  readonly cloudKind?: CloudApprovalKindView;
  readonly invalidCloudKind: boolean;
} {
  if (!isRecord(event)) return { invalidCloudKind: false };
  const hasLegacyCloudKind = Object.prototype.hasOwnProperty.call(event, "cloud_kind");
  const value = event.kind;
  if (value === "provider_egress" || value === "cloud_fallback") {
    return { cloudKind: value, invalidCloudKind: hasLegacyCloudKind };
  }
  const validLocalKind = value === "patch" || value === "action" || value === "plan";
  return { invalidCloudKind: hasLegacyCloudKind || !validLocalKind };
}

function normalizeApprovalKind(value: unknown): ApprovalKind {
  return value === "patch" || value === "plan" || value === "action" ? value : "action";
}

function parseCloudEgressValue(
  value: unknown,
  shape: "wire" | "view",
  cloudKind: CloudApprovalKindView,
): CloudEgressView | undefined {
  if (!isRecord(value)) return undefined;
  const destination = safeDestination(value.destination);
  const provider = safeProvider(value.provider);
  const model = safeModel(value.model);
  const retention = safeRetention(value.retention);
  const delivery = safeDelivery(value.delivery);
  if (!destination || !provider || !model || !retention || !delivery) {
    return undefined;
  }

  const hasAttachments = Object.prototype.hasOwnProperty.call(value, "attachments");
  const hasManifests = Object.prototype.hasOwnProperty.call(value, "manifests");
  let rawAttachments: unknown;
  if (shape === "view") {
    if (!hasAttachments || hasManifests) return undefined;
    rawAttachments = value.attachments;
  } else if (cloudKind === "provider_egress") {
    if (hasAttachments === hasManifests) return undefined;
    rawAttachments = hasManifests ? value.manifests : value.attachments;
  } else {
    if (!hasAttachments || hasManifests) return undefined;
    rawAttachments = value.attachments;
  }
  if (!Array.isArray(rawAttachments) || rawAttachments.length > MAX_ATTACHMENT_IDS) {
    return undefined;
  }
  if (cloudKind === "provider_egress" && rawAttachments.length === 0) {
    return undefined;
  }

  const attachments: CloudAttachmentEgressView[] = [];
  for (const item of rawAttachments) {
    if (!isRecord(item)) return undefined;
    const displayName = safeDisplayName(shape === "wire" ? item.display_name : item.displayName);
    const sizeBytes = safeSize(shape === "wire" ? item.size_bytes : item.sizeBytes);
    const mediaType = safeMediaType(shape === "wire" ? item.media_type : item.mediaType);
    const sha256 = safeSha256(item.sha256);
    if (!displayName || sizeBytes === undefined || !mediaType || !sha256) {
      return undefined;
    }
    attachments.push({
      displayName: safeAttachmentName(displayName),
      sizeBytes,
      mediaType,
      sha256,
    });
  }

  return {
    destination,
    provider,
    model,
    retention,
    delivery,
    attachments,
  };
}

function parseCloudEgress(event: unknown, cloudKind: CloudApprovalKindView | undefined): CloudEgressView | undefined {
  if (!cloudKind || !isRecord(event)) return undefined;
  return parseCloudEgressValue(event.egress, "wire", cloudKind);
}

export function approvalEventToView(event: ApprovalEventViewInput): ApprovalModalViewModel {
  const record: unknown = event;
  const approvalId = isRecord(record) ? optionalText(record.approval_id, 128) : undefined;
  const { cloudKind, invalidCloudKind } = parseCloudDiscriminator(record);
  const cloudEgress = parseCloudEgress(record, cloudKind);
  return {
    identity: {
      turnId: event.turn_id,
      jobId: typeof event.job_id === "string" ? event.job_id : "",
    },
    ...(approvalId ? { approvalInstanceId: approvalId } : {}),
    kind: normalizeApprovalKind(event.kind),
    confirmStrict: event.confirm_strict,
    ...(event.risk_level === "low" || event.risk_level === "medium" || event.risk_level === "high" ? { riskLevel: event.risk_level } : {}),
    ...(optionalText(event.risk_class, 128) ? { riskClass: optionalText(event.risk_class, 128) } : {}),
    ...(optionalText(event.risk_reason, 1000) ? { riskReason: optionalText(event.risk_reason, 1000) } : {}),
    ...(event.confirmation_token ? { confirmationToken: event.confirmation_token } : {}),
    summary: cloudKind || invalidCloudKind
      ? "Solicitud de salida de datos a un proveedor externo."
      : event.summary,
    ...(event.files && !cloudKind && !invalidCloudKind ? { files: event.files } : {}),
    ...(event.diff && !cloudKind && !invalidCloudKind ? { diff: event.diff } : {}),
    ...(cloudKind ? { cloudKind } : {}),
    ...(invalidCloudKind ? { invalidCloudKind: true } : {}),
    ...(cloudEgress ? { cloudEgress } : {}),
  };
}

const shortHash = (value: string): string | null => (/^[a-f0-9]{64}$/i.test(value) ? `${value.slice(0, 12)}…` : null);

const KIND_TONE: Record<ApprovalKind | CloudApprovalKindView | "unknown", PillTone> = {
  patch: "acc", action: "warn", plan: "acc", cloud_fallback: "warn", provider_egress: "warn", unknown: "bad",
};

/**
 * Consentimiento de salida a la nube (y de cualquier aprobacion con shape desconocido).
 * Es modal porque la decision bloquea el envio; Esc rechaza (fail-closed) y pulsar
 * fuera no decide nada.
 */
export function ApprovalModalView({ approval, resolving = false, onApprove, onReject }: ApprovalModalViewProps) {
  const { t } = useTranslation("chat");
  const ids = useId().replace(/:/g, "-");
  const egressTitleId = `${ids}-egress`;
  const strict = approval.confirmStrict;
  const token = approval.confirmationToken ?? "";
  const { typed, setTyped, matches: tokenMatches } = useStrictToken({
    strict,
    token,
    resetKey: `${approval.approvalInstanceId ?? ""}\u0000${approval.identity.jobId}\u0000${approval.identity.turnId}`,
  });

  const invalidCloudApproval = Boolean(approval.invalidCloudKind || (approval.cloudEgress && !approval.cloudKind));
  const declaredKind = approval.cloudKind ?? approval.kind;
  // Un kind fuera del contrato se etiqueta como no reconocido, nunca con la clave cruda.
  const kindKey = invalidCloudApproval || !Object.hasOwn(KIND_TONE, declaredKind) ? "unknown" : declaredKind;
  const presentableCloudEgress = approval.cloudKind ? parseCloudEgressValue(approval.cloudEgress, "view", approval.cloudKind) : undefined;
  const completeCloudManifest = !invalidCloudApproval
    && (!approval.cloudKind || (approval.identity.jobId.trim().length > 0 && presentableCloudEgress !== undefined));
  const canApprove = completeCloudManifest && tokenMatches && !resolving;
  const approve = () => { if (canApprove) onApprove(approval.identity, strict ? typed : ""); };
  const isCloud = Boolean(approval.cloudKind) || invalidCloudApproval;
  const blockedReason = !completeCloudManifest ? t("cloud.needsManifest") : strict && !tokenMatches ? t("approval.approveNeedsToken") : null;

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open && !resolving) onReject(approval.identity); }}
      title={t("cloud.title")}
      role="alertdialog"
      dismissable={false}
      hideClose
      className="cloud-dlg"
    >
      <DialogBody className="cloud-body">
        <div className="cloud-kind">
          <Pill tone={KIND_TONE[kindKey]}><Icon name={isCloud ? "cloud" : "shield"} size="s" />{t(`cloud.kind.${kindKey}`)}</Pill>
        </div>
        <p className="ui-dlg-text">{isCloud ? t("cloud.summary") : approval.summary}</p>

        {!isCloud && approval.files && approval.files.length > 0 ? (
          <ul className="cloud-files" aria-label={t("approval.filesLabel")}>
            {approval.files.map((file) => <li key={file} className="tag mono" title={file}><bdi>{file}</bdi></li>)}
          </ul>
        ) : null}
        {!isCloud && approval.diff ? <ChangesPanel diffText={approval.diff} hideTitle /> : null}

        {presentableCloudEgress && completeCloudManifest ? (
          <section className="cloud-egress" aria-labelledby={egressTitleId}>
            <h3 id={egressTitleId} className="h2">{t("cloud.egressTitle")}</h3>
            <p className="meta">{t("cloud.egressLead")}</p>
            <dl className="cloud-facts">
              <div><dt>{t("cloud.destination")}</dt><dd className="mono">{presentableCloudEgress.destination}</dd></div>
              <div><dt>{t("cloud.provider")}</dt><dd>{presentableCloudEgress.provider}</dd></div>
              <div><dt>{t("cloud.model")}</dt><dd className="mono">{presentableCloudEgress.model}</dd></div>
              <div><dt>{t("cloud.retention")}</dt><dd>{presentableCloudEgress.retention}</dd></div>
              <div><dt>{t("cloud.delivery")}</dt><dd>{presentableCloudEgress.delivery}</dd></div>
            </dl>
            <h4 className="cloud-sub">{t("cloud.attachmentsTitle")}</h4>
            {presentableCloudEgress.attachments.length > 0 ? (
              <ul className="cloud-atts" aria-label={t("cloud.attachmentsList")}>
                {presentableCloudEgress.attachments.map((attachment, index) => (
                  <li key={`${attachment.sha256}-${index}`}>
                    <strong>{safeAttachmentName(attachment.displayName)}</strong>
                    <dl className="cloud-facts">
                      <div><dt>{t("cloud.size")}</dt><dd>{t("cloud.bytes", { count: attachment.sizeBytes })}</dd></div>
                      <div><dt>{t("cloud.type")}</dt><dd>{boundedText(attachment.mediaType, t("cloud.notReported"), 100)}</dd></div>
                      <div><dt>{t("cloud.hash")}</dt><dd className="mono">{shortHash(attachment.sha256) ?? t("cloud.unavailable")}</dd></div>
                    </dl>
                  </li>
                ))}
              </ul>
            ) : <p className="meta">{t("cloud.noAttachments")}</p>}
          </section>
        ) : isCloud ? (
          <section className="cloud-egress" aria-labelledby={egressTitleId}>
            <h3 id={egressTitleId} className="h2">{t("cloud.egressTitle")}</h3>
            <p className="cloud-bad" role="alert">{t("cloud.incomplete")}</p>
          </section>
        ) : null}

        {strict ? (
          <div className="cloud-strict">
            <p className="cloud-strict-lead"><Icon name="shield" size="s" />{t("approval.strict.lead")}</p>
            <input className="field mono" value={token} readOnly tabIndex={-1} aria-label={t("approval.strict.hintLabel")} onFocus={(event) => event.currentTarget.blur()} />
            <label className="meta" htmlFor={`${ids}-token`}>{t("approval.strict.inputLabel")}</label>
            <input
              id={`${ids}-token`}
              className={`field mono${typed.length > 0 && !tokenMatches ? " is-invalid" : ""}`}
              value={typed}
              onChange={(event) => setTyped(event.target.value)}
              onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); approve(); } }}
              autoComplete="off"
              autoCorrect="off"
              spellCheck={false}
              autoFocus
              placeholder={t("approval.strict.placeholder")}
              aria-invalid={typed.length > 0 && !tokenMatches ? true : undefined}
              aria-describedby={`${ids}-token-status`}
            />
            <span id={`${ids}-token-status`} className={`meta cloud-token${tokenMatches ? " ok" : ""}`} aria-live="polite">
              {tokenMatches ? t("approval.strict.ok") : t("approval.strict.mismatch")}
            </span>
          </div>
        ) : null}
      </DialogBody>
      <DialogFooter className="cloud-foot">
        <span className="meta"><span className="kbd">Esc</span> {t("approval.keyReject")}</span>
        <span className="grow" />
        <Button variant="danger" isDisabled={resolving} onPress={() => onReject(approval.identity)}>{t("approval.reject")}</Button>
        <Button variant="primary" isDisabled={!canApprove} autoFocus={!strict && canApprove} onPress={approve} aria-describedby={blockedReason ? `${ids}-why` : undefined}>
          {t("approval.approve")}
        </Button>
        {blockedReason ? <span id={`${ids}-why`} className="sr">{blockedReason}</span> : null}
      </DialogFooter>
    </Dialog>
  );
}

export function ApprovalModal() {
  const event = useNexoStore((state) => state.pendingApproval);
  const resolving = useNexoStore((state) => event ? state.conversationsById[event.conversation_id]?.sendPending ?? false : false);
  const approveFor = useNexoStore((state) => state.approveFor);
  const rejectFor = useNexoStore((state) => state.rejectFor);
  // Parche/accion/plan validos se deciden en linea; la salida a la nube y cualquier
  // shape desconocido pasan por el modal (fail-closed, pero visibles y rechazables).
  if (!event || isInlineApprovalEvent(event)) return null;
  const approval = approvalEventToView(event);
  return (
    <ApprovalModalView
      approval={approval}
      resolving={resolving}
      onApprove={(identity, typedToken) => {
        const current = useNexoStore.getState().pendingApproval;
        if (current === event && sameApprovalIdentity(identity, approval.identity)) {
          approveFor(event.conversation_id, identity.turnId, identity.jobId, typedToken);
        }
      }}
      onReject={(identity) => {
        const current = useNexoStore.getState().pendingApproval;
        if (current === event && sameApprovalIdentity(identity, approval.identity)) {
          rejectFor(event.conversation_id, identity.turnId, identity.jobId);
        }
      }}
    />
  );
}
