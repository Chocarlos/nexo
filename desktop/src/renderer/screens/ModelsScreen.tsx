// Pantalla «Modelos y proveedores». Todo sale de datos reales del runtime (ModelTarget y
// credenciales). Lo que el bridge aun no expone (prueba de conexion, descargas, benchmark,
// orden de respaldo) se declara «no disponible todavia»: no se inventan cifras.
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { MODEL_BLOCKER_CLOUD_LICENSE, type ModelTarget } from "../../shared/protocol";
import { SETTING_BUSY, useNexoStore } from "../store";
import { Button, Icon, Pill, Segmented, type PillTone } from "../ui";
import { cx } from "../ui/cx";
import { CredentialForm, CredentialList } from "./Credentials";
import { groupModelsByProvider, isKnownProvider, providerIcon, selectableModels, type ProviderGroup, type ProviderStatus } from "./modelsView";
import { ModelManagement } from "./ModelManagement";
import "./models.css";

const STATUS_TONE: Readonly<Record<ProviderStatus, PillTone>> = {
  ready: "ok",
  partial: "warn",
  blocked: "bad",
  none: "mut",
};
const STATUS_KEY: Readonly<Record<ProviderStatus, string>> = {
  ready: "provider.statusReady",
  partial: "provider.statusPartial",
  blocked: "provider.statusBlocked",
  none: "provider.statusNone",
};
const SCOPE_KEY = {
  local: "provider.kindLocal",
  cloud: "provider.kindCloud",
  mixed: "provider.kindMixed",
  unknown: "provider.kindUnknown",
} as const;

export interface ModelsScreenProps {
  /** Si se pasa, muestra el acceso al asistente de primer uso. */
  readonly onOpenFirstRun?: () => void;
}

export function ModelsScreen({ onOpenFirstRun }: ModelsScreenProps = {}) {
  const { t } = useTranslation("models");
  const management = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.model_management === 1);
  const models = useNexoStore((state) => state.models);
  const activeConversationId = useNexoStore((state) => state.activeConversationId);
  const conversation = useNexoStore((state) => state.activeConversationId ? state.conversationsById[state.activeConversationId] : undefined);
  const sidecarState = useNexoStore((state) => state.sidecarState);
  const setModel = useNexoStore((state) => state.setModel);
  const requestModels = useNexoStore((state) => state.requestModels);
  const createConversation = useNexoStore((state) => state.createConversation);

  // currentModelId es solo lo CONFIRMADO por model.changed; lo solicitado queda en pendingModelId.
  const currentModelId = conversation?.summary.model_target_id ?? null;
  const pendingModelId = conversation?.pendingModelId ?? null;
  // `busy` del bridge no trae texto: se traduce aqui; el resto son mensajes literales del bridge.
  const reason = (value: string | null | undefined): string | null => value == null ? null : value === SETTING_BUSY ? t("screen.busyReason") : value;
  const modelError = reason(conversation?.modelError);
  const effortError = reason(conversation?.effortError);
  const catalogStatus = conversation?.catalogStatus ?? "idle";
  const catalogError = reason(conversation?.catalogError);
  const catalogReady = catalogStatus === "ready";
  const hasConversation = activeConversationId !== null;
  const groups = groupModelsByProvider(models);
  const list = selectableModels(models);
  const autoTarget = models.find((model) => model.target_id === "auto");
  // La intencion «Manual» es local y de la conversacion en la que se eligio: no se arrastra a otra.
  const [manualFor, setManualFor] = useState<string | null>(null);
  const manualIntent = manualFor !== null && manualFor === activeConversationId;
  const setManualIntent = (value: boolean) => setManualFor(value ? activeConversationId : null);

  // Catalogo aun no solicitado en esta conversacion: se pide al entrar (no se reintenta solo tras un error).
  useEffect(() => {
    if (activeConversationId && sidecarState === "ready" && catalogStatus === "idle") requestModels(activeConversationId);
  }, [activeConversationId, sidecarState, catalogStatus, requestModels]);

  return (
    <section className="page mdl" aria-labelledby="mdl-title">
      <header className="mdl-head">
        <div className="mdl-head__text">
          <h1 className="h1" id="mdl-title">{t("screen.title")}</h1>
          <p className="mdl-sub">{t("screen.subtitle")}</p>
        </div>
        {onOpenFirstRun ? <Button size="sm" variant="ghost" icon="route" onPress={onOpenFirstRun}>{t("screen.openFirstRun")}</Button> : null}
      </header>

      {sidecarState !== "ready" ? <p className="mdl-alert mdl-alert--warn" role="status">{t("screen.engineDown")}</p> : null}

      <section className="mdl-section" aria-labelledby="mdl-prov">
        <h2 className="h2" id="mdl-prov">{t("screen.providersTitle")}</h2>
        {!hasConversation ? (
          <div className="card mdl-empty">
            <p className="mdl-empty__title">{t("screen.noConversationTitle")}</p>
            <p className="meta">{t("screen.noConversationHint")}</p>
            <div><Button size="sm" icon="plus" onPress={createConversation} isDisabled={sidecarState !== "ready"}>{t("screen.createConversation")}</Button></div>
          </div>
        ) : !catalogReady ? (
          <CatalogPending status={catalogStatus} error={catalogError} onRetry={() => { if (activeConversationId) requestModels(activeConversationId); }} />
        ) : (
          <div className="grid2 mdl-providers">
            {groups.filter((group) => isKnownProvider(group.provider) || group.models.length > 0).map((group) => (
              <ProviderCard key={group.provider} group={group} />
            ))}
          </div>
        )}
      </section>

      {hasConversation && catalogReady && autoTarget ? (
        <section className="mdl-section" aria-labelledby="mdl-mode">
          <h2 className="h2" id="mdl-mode">{t("mode.title")}</h2>
          <div className="card mdl-mode">
            <Segmented
              aria-label={t("mode.label")}
              value={currentModelId === "auto" && !manualIntent ? "auto" : "manual"}
              options={[{ id: "auto", label: t("mode.auto") }, { id: "manual", label: t("mode.manual") }]}
              isDisabled={pendingModelId !== null || sidecarState !== "ready"}
              onChange={(next) => {
                if (next === "auto") { setManualIntent(false); if (activeConversationId && currentModelId !== "auto") setModel(activeConversationId, "auto"); }
                else setManualIntent(true);
              }}
            />
            {pendingModelId === "auto" ? <Pill tone="warn">{t("model.pending")}</Pill> : null}
            <p className="meta">{currentModelId === "auto" && !manualIntent ? t("mode.autoHint") : t("mode.manualHint")}</p>
          </div>
        </section>
      ) : null}

      {hasConversation ? (
        <section className="mdl-section" aria-labelledby="mdl-models">
          <h2 className="h2" id="mdl-models">{t("screen.modelsTitle")}</h2>
          {modelError ? <p className="mdl-alert" role="alert">{t("model.rejected", { reason: modelError })}</p> : null}
          {/* El esfuerzo se elige en el compositor; su confirmacion o rechazo se ve aqui aunque el catalogo no traiga «auto». */}
          {conversation?.pendingEffort ? <p className="meta" role="status">{t("mode.effortPending")}</p> : null}
          {effortError ? <p className="mdl-alert" role="alert">{t("mode.effortRejected", { reason: effortError })}</p> : null}
          {!catalogReady ? (
            // El estado completo (con Reintentar) ya esta en Proveedores: aqui solo se nombra, sin duplicar alertas ni botones.
            <p className="meta">{catalogStatus === "loading" ? t("screen.catalogLoading") : t("screen.catalogUnavailable")}</p>
          ) : list.length === 0 ? (
            <p className="meta">{t("screen.noModels")}</p>
          ) : (
            <ul className="card mdl-models" aria-label={t("model.listLabel")}>
              {list.map((model) => (
                <ModelRow
                  key={model.target_id}
                  model={model}
                  inUse={model.target_id === currentModelId}
                  pending={model.target_id === pendingModelId}
                  busy={pendingModelId !== null}
                  onUse={() => { setManualIntent(false); if (activeConversationId) setModel(activeConversationId, model.target_id); }}
                />
              ))}
            </ul>
          )}
        </section>
      ) : null}

      <section className="mdl-section" aria-labelledby="mdl-cloud">
        <h2 className="h2" id="mdl-cloud">{t("cloud.title")}</h2>
        <div className="card mdl-cloud">
          <Icon name="shieldOk" size="l" />
          <div>
            <p className="mdl-cloud__badge">{t("cloud.badge")}</p>
            <p className="meta">{t("cloud.body")}</p>
          </div>
        </div>
      </section>

      <section className="mdl-section" aria-labelledby="mdl-creds">
        <h2 className="h2" id="mdl-creds">{t("credentials.title")}</h2>
        <p className="mdl-sub">{t("credentials.intro")}</p>
        <div className="card mdl-creds-card">
          <CredentialForm />
          <CredentialList />
          <p className="meta">{t("credentials.note")}</p>
        </div>
      </section>

      {management && activeConversationId ? <ModelManagement key={activeConversationId} conversationId={activeConversationId} /> : <section className="mdl-section" aria-labelledby="mdl-unavail">
        <h2 className="h2" id="mdl-unavail">{t("unavailable.title")}</h2>
        <p className="mdl-sub">{t("unavailable.hint")}</p>
        <ul className="card mdl-unavail">
          {(["connection", "download", "benchmark", "fallback"] as const).map((key) => (
            <li key={key}>
              <span>{t(`unavailable.${key}`)}</span>
              <Pill tone="mut">{t("unavailable.pill")}</Pill>
            </li>
          ))}
        </ul>
      </section>}
    </section>
  );
}

function CatalogPending({ status, error, onRetry }: { readonly status: "idle" | "loading" | "ready" | "error"; readonly error: string | null; readonly onRetry: () => void }) {
  const { t } = useTranslation("models");
  if (status === "error") {
    return (
      <div className="card mdl-empty" role="alert">
        <p className="mdl-empty__title">{t("screen.catalogError", { reason: error ?? t("provider.blockerUnknown") })}</p>
        <div><Button size="sm" icon="refresh" onPress={onRetry}>{t("screen.catalogRetry")}</Button></div>
      </div>
    );
  }
  return (
    <div className="card mdl-empty" role="status">
      <p className="mdl-empty__title">{status === "loading" ? t("screen.catalogLoading") : t("screen.catalogUnavailable")}</p>
      {status === "idle" ? <p className="meta">{t("screen.catalogUnavailableHint")}</p> : null}
    </div>
  );
}

function ProviderCard({ group }: { readonly group: ProviderGroup }) {
  const { t } = useTranslation("models");
  const name = isKnownProvider(group.provider) ? t(`provider.${group.provider}`) : group.provider;
  const headingId = `mdl-prov-${group.provider}`;
  return (
    <article className="card mdl-prov" aria-labelledby={headingId}>
      <div className="mdl-prov__head">
        <span className="mdl-prov__icon"><Icon name={providerIcon(group.provider)} /></span>
        <div className="mdl-prov__title">
          <h3 id={headingId} className="mdl-prov__name">{name}</h3>
          <p className="meta">{t(SCOPE_KEY[group.scope])}</p>
        </div>
        <Pill tone={STATUS_TONE[group.status]}>{t(STATUS_KEY[group.status])}</Pill>
      </div>
      <p className="mdl-prov__text">
        {group.status === "none"
          ? t("provider.summaryNone")
          : t("provider.summary", { ready: group.readyCount, total: group.models.length })}
      </p>
      {group.blockers.map((reason) => (
        <p key={reason} className="mdl-prov__blocker">{t("provider.blocker", { reason: reason === MODEL_BLOCKER_CLOUD_LICENSE ? t("provider.blockerLicense") : reason })}</p>
      ))}
      {group.blockerUnknown ? <p className="mdl-prov__blocker">{t("provider.blocker", { reason: t("provider.blockerUnknown") })}</p> : null}
    </article>
  );
}

function ModelRow({ model, inUse, pending, busy, onUse }: { readonly model: ModelTarget; readonly inUse: boolean; readonly pending: boolean; readonly busy: boolean; readonly onUse: () => void }) {
  const { t } = useTranslation("models");
  const providerName = isKnownProvider(model.provider) ? t(`provider.${model.provider}`) : model.provider;
  return (
    <li className={cx("mdl-model", inUse && "is-current")}>
      <div className="mdl-model__main">
        <div className="mdl-model__line">
          <span className="mdl-model__name">{model.display_name}</span>
          <Pill tone={model.scope === "cloud" ? "warn" : "mut"}>{model.scope === "cloud" ? t("model.scopeCloud") : t("model.scopeLocal")}</Pill>
          <Pill tone={model.ready ? "ok" : "bad"}>{model.ready ? t("model.ready") : t("model.blocked")}</Pill>
        </div>
        <p className="meta mono">{providerName} · {model.model}</p>
        {!model.ready ? (
          <p className="mdl-prov__blocker">{t("provider.blocker", { reason: model.blocker === MODEL_BLOCKER_CLOUD_LICENSE ? t("provider.blockerLicense") : (model.blocker?.trim() || t("provider.blockerUnknown")) })}</p>
        ) : null}
        <p className="mdl-model__caps">
          <span className="meta">{t("model.capabilities")}:</span>
          {model.capabilities.length > 0
            ? model.capabilities.map((capability) => <span key={capability} className="tag">{capability}</span>)
            : <span className="meta">{t("model.noCapabilities")}</span>}
        </p>
      </div>
      {inUse ? (
        <Pill tone="acc">{t("model.inUse")}</Pill>
      ) : pending ? (
        <Pill tone="warn">{t("model.pending")}</Pill>
      ) : (
        <Button size="sm" onPress={onUse} isDisabled={!model.ready || busy} aria-label={t("model.useLabel", { name: model.display_name })}>
          {t("model.use")}
        </Button>
      )}
    </li>
  );
}
