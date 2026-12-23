// Asistente de primer arranque. Solo muestra datos reales del store (motor, protocolo,
// modelos, credenciales, carpeta); no navega fuera de sus pasos: avisa por onFinish,
// onSkip y onOpenModels. Si debe mostrarse lo decide shouldShowFirstRun (puro) y lo monta la app.
import { useEffect, useRef, useState, type RefObject } from "react";
import { Label, Radio, RadioGroup } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { useNexoStore, type NexoState } from "../store";
import { BrandMark } from "../components/icons";
import { ActivityMark, Button, Pill, type PillTone } from "../ui";
import { cx } from "../ui/cx";
import { CredentialForm } from "./Credentials";
import { isKnownProvider, selectableModels } from "./modelsView";
import "./models.css";

/**
 * El renderer no sabe si es el primer arranque: se infiere de datos reales. Es el primero
 * cuando el motor esta listo, el catalogo ya se hidrato (conversation.catalog recibido; sin
 * eso un catalogo sin cargar se confundiria con uno vacio), la persona no ha descartado ya
 * el asistente y el catalogo esta «en fresco»: vacio, o con una sola conversacion cuyo
 * historial ya se cargo y no tiene ningun mensaje. Ojo: en una instalacion nueva el runtime
 * crea y activa la conversacion «desktop-default» antes de emitir el catalogo
 * (`nexo/bridge/__init__.py::_select_initial_conversation`), asi que el catalogo real nunca
 * llega vacio. Mientras el historial no se haya cargado no se muestra (evita el parpadeo a
 * quien ya tiene mensajes). (Los modelos solo se conocen por conversacion, asi que no forman
 * parte de la condicion.)
 */
export interface FirstRunState {
  readonly sidecarState: NexoState["sidecarState"];
  readonly conversationOrder: readonly string[];
  readonly conversationsById?: Readonly<Record<string, { readonly historyHydrated: boolean; readonly messages: readonly unknown[] } | undefined>>;
  readonly catalogHydrated: boolean;
  readonly dismissed: boolean;
}

function isFreshCatalog(state: FirstRunState): boolean {
  if (state.conversationOrder.length === 0) return true;
  if (state.conversationOrder.length > 1) return false;
  const only = state.conversationsById?.[state.conversationOrder[0]!];
  return only !== undefined && only.historyHydrated && only.messages.length === 0;
}

export function shouldShowFirstRun(state: FirstRunState): boolean {
  return state.sidecarState === "ready"
    && state.catalogHydrated
    && !state.dismissed
    && isFreshCatalog(state);
}

type Step = "welcome" | "engine" | "model" | "cloud" | "project";
const FLOW = ["engine", "model", "cloud", "project"] as const;

export interface FirstRunProps {
  /** Completar el asistente después de verificar un modelo listo. */
  readonly onFinish: () => void;
  /** Descartar sin declarar completada la configuración; onFinish conserva compatibilidad. */
  readonly onSkip?: () => void;
  /** Abrir la pantalla de Modelos y proveedores (la navegacion la hace la app). */
  readonly onOpenModels: () => void;
}

const ENGINE_TONE = { starting: "acc", ready: "ok", reconnecting: "warn", down: "bad" } as const satisfies Record<string, PillTone>;

function hasReadyModel(state: Pick<NexoState, "activeConversationId" | "models">): boolean {
  // `auto` es una estrategia del runtime, no demuestra que haya un modelo utilizable.
  return state.activeConversationId !== null && selectableModels(state.models).some((model) => model.ready);
}

function hasReadyEngine(state: Pick<NexoState, "sidecarState" | "protocolOk">): boolean {
  return state.sidecarState === "ready" && state.protocolOk !== false;
}

export function FirstRun({ onFinish, onSkip = onFinish, onOpenModels }: FirstRunProps) {
  const { t } = useTranslation("models");
  const [step, setStep] = useState<Step>("welcome");
  const headingRef = useRef<HTMLHeadingElement>(null);
  const engineReady = useNexoStore(hasReadyEngine);
  const modelReady = useNexoStore(hasReadyModel);
  const finish = () => {
    // Revalidar al pulsar: un catálogo nuevo puede revocar readiness durante el asistente.
    const current = useNexoStore.getState();
    if (hasReadyEngine(current) && hasReadyModel(current)) onFinish();
  };

  // Al cambiar de paso el foco pasa al titulo: lectores de pantalla y teclado siguen el flujo.
  useEffect(() => {
    if (step !== "welcome") headingRef.current?.focus();
  }, [step]);

  const index = FLOW.indexOf(step as (typeof FLOW)[number]);
  const go = (delta: number) => {
    const next = FLOW[index + delta];
    if (next) setStep(next);
    else if (delta < 0) setStep("welcome");
  };

  if (step === "welcome") {
    return (
      <div className="fr">
        <section className="card fr-card" aria-label={t("firstRun.region")}>
          <div className="fr-hero">
            <div className="fr-hero__marks" aria-hidden="true">
              <BrandMark width={56} height={56} />
              <ActivityMark />
            </div>
            <h1 className="fr-title" id="fr-welcome" ref={headingRef} tabIndex={-1}>{t("firstRun.welcomeTitle")}</h1>
            <p className="fr-lead">{t("firstRun.welcomeBody")}</p>
            <p className="fr-body" id="fr-skip-hint">{t("firstRun.skipHint")}</p>
          </div>
          <div className="fr-foot">
            <Button variant="ghost" onPress={onSkip} aria-describedby="fr-skip-hint">{t("firstRun.skip")}</Button>
            <span className="fr-spacer" />
            <Button variant="primary" autoFocus onPress={() => setStep("engine")}>{t("firstRun.start")}</Button>
          </div>
        </section>
      </div>
    );
  }

  const isLast = index === FLOW.length - 1;
  const optional = step === "cloud";
  // Sin modelo listo se puede seguir (Nube puede ser lo que lo habilite); solo Terminar exige el modelo.
  const canContinue = step === "engine" || step === "model" ? engineReady : true;
  // Un paso solo se marca hecho si su requisito sigue verificado; pasar por él no basta.
  const stepDone = (name: (typeof FLOW)[number], position: number) =>
    position < index && (name === "engine" ? engineReady : name === "model" ? modelReady : true);
  const modelWarning = !modelReady && (step === "model" || step === "cloud" || isLast);
  const engineWarning = !engineReady && (step === "model" || step === "cloud" || isLast);
  const requirements = [engineWarning ? "fr-engine-required" : null, modelWarning ? "fr-model-required" : null]
    .filter(Boolean).join(" ") || undefined;

  return (
    <div className="fr">
      <section className="card fr-card" aria-label={t("firstRun.region")}>
        <ol className="fr-steps" aria-label={t("firstRun.stepsLabel")}>
          {FLOW.map((name, position) => (
            <li
              key={name}
              aria-current={position === index ? "step" : undefined}
              className={cx(stepDone(name, position) && "is-done")}
            >
              <span className="num">{position + 1}</span>
              <span>{t(`firstRun.steps.${name}`)}</span>
            </li>
          ))}
        </ol>
        <p className="fr-count" aria-live="polite">{t("firstRun.stepOf", { current: index + 1, total: FLOW.length })}</p>

        {step === "engine" ? <EngineStep headingRef={headingRef} /> : null}
        {step === "model" ? <ModelStep headingRef={headingRef} onOpenModels={onOpenModels} /> : null}
        {step === "cloud" ? <CloudStep headingRef={headingRef} /> : null}
        {step === "project" ? <ProjectStep headingRef={headingRef} /> : null}
        {engineWarning ? <p className="fr-body" id="fr-engine-required" role="status">{t("firstRun.engineRequired")}</p> : null}
        {modelWarning ? <p className="fr-body" id="fr-model-required" role="status">{t("firstRun.modelRequired")}</p> : null}
        <p className="fr-body" id="fr-skip-hint">{t("firstRun.skipHint")}</p>

        <div className="fr-foot">
          <Button variant="ghost" onPress={() => go(-1)}>{t("firstRun.back")}</Button>
          <Button variant="ghost" onPress={onSkip} aria-describedby="fr-skip-hint">{t("firstRun.skip")}</Button>
          <span className="fr-spacer" />
          {optional ? <Button onPress={() => go(1)}>{t("firstRun.skipStep")}</Button> : null}
          {isLast ? (
            <Button variant="primary" onPress={finish} isDisabled={!engineReady || !modelReady} aria-describedby={requirements}>{t("firstRun.finish")}</Button>
          ) : (
            <Button variant="primary" onPress={() => {
              const current = useNexoStore.getState();
              if (step === "engine" && !hasReadyEngine(current)) return;
              if (step === "model" && !hasReadyEngine(current)) return;
              go(1);
            }} isDisabled={!canContinue} aria-describedby={step === "model" ? requirements : undefined}>{t("firstRun.next")}</Button>
          )}
        </div>
      </section>
    </div>
  );
}

interface StepProps {
  readonly headingRef: RefObject<HTMLHeadingElement>;
}

function EngineStep({ headingRef }: StepProps) {
  const { t } = useTranslation("models");
  const sidecarState = useNexoStore((state) => state.sidecarState);
  const sidecarReason = useNexoStore((state) => state.sidecarReason);
  const protocolOk = useNexoStore((state) => state.protocolOk);
  const protocolReported = useNexoStore((state) => state.protocolReported);
  const failing = sidecarState === "down" || sidecarState === "reconnecting";
  return (
    <div className="fr-step">
      <h2 className="h2" ref={headingRef} tabIndex={-1}>{t("firstRun.engine.title")}</h2>
      <p className="fr-body">{t("firstRun.engine.body")}</p>
      <dl className="fr-facts">
        <dt>{t("firstRun.engine.stateLabel")}</dt>
        <dd><Pill tone={ENGINE_TONE[sidecarState]}>{t(`firstRun.engine.${sidecarState}`)}</Pill></dd>
        <dt>{t("firstRun.engine.protocolLabel")}</dt>
        <dd>
          {protocolOk === true ? <Pill tone="ok">{t("firstRun.engine.protocolOk")}</Pill> : null}
          {protocolOk === false ? (
            <Pill tone="bad">
              {protocolReported
                ? t("firstRun.engine.protocolBad", { version: protocolReported })
                : t("firstRun.engine.protocolBadUnknown")}
            </Pill>
          ) : null}
          {protocolOk === null ? <Pill tone="mut">{t("firstRun.engine.protocolPending")}</Pill> : null}
        </dd>
      </dl>
      {failing && sidecarReason ? <p className="fr-reason" role="status">{t("firstRun.engine.reason", { reason: sidecarReason })}</p> : null}
    </div>
  );
}

function ModelStep({ headingRef, onOpenModels }: StepProps & { readonly onOpenModels: () => void }) {
  const { t } = useTranslation("models");
  const models = useNexoStore((state) => state.models);
  const activeConversationId = useNexoStore((state) => state.activeConversationId);
  const currentModelId = useNexoStore((state) =>
    state.activeConversationId ? state.conversationsById[state.activeConversationId]?.summary.model_target_id ?? null : null);
  const setModel = useNexoStore((state) => state.setModel);
  const createConversation = useNexoStore((state) => state.createConversation);
  const sidecarState = useNexoStore((state) => state.sidecarState);

  const all = selectableModels(models);
  const ready = all.filter((model) => model.ready);
  const blocked = all.filter((model) => !model.ready);
  const chosen = ready.find((model) => model.target_id === currentModelId);

  return (
    <div className="fr-step">
      <h2 className="h2" ref={headingRef} tabIndex={-1}>{t("firstRun.model.title")}</h2>
      {activeConversationId === null ? (
        <>
          <p className="fr-body">{t("firstRun.model.needConversation")}</p>
          <div><Button icon="plus" onPress={createConversation} isDisabled={sidecarState !== "ready"}>{t("firstRun.model.createConversation")}</Button></div>
        </>
      ) : ready.length > 0 ? (
        <>
          <p className="fr-body">{t("firstRun.model.body")}</p>
          <RadioGroup
            className="fr-models"
            value={chosen?.target_id ?? null}
            onChange={(id) => setModel(activeConversationId, id)}
          >
            <Label className="sr">{t("firstRun.model.listLabel")}</Label>
            {ready.map((model) => (
              <Radio key={model.target_id} value={model.target_id} className="fr-model">
                <span className="fr-model__text">
                  <span>{model.display_name}</span>
                  <span className="meta mono">{isKnownProvider(model.provider) ? t(`provider.${model.provider}`) : model.provider} · {model.model}</span>
                </span>
                <Pill tone={model.scope === "cloud" ? "warn" : "mut"}>
                  {model.scope === "cloud" ? t("model.scopeCloud") : t("model.scopeLocal")}
                </Pill>
              </Radio>
            ))}
          </RadioGroup>
          {chosen ? <p className="fr-body" role="status">{t("firstRun.model.chosen", { name: chosen.display_name })}</p> : null}
        </>
      ) : (
        <>
          <p className="fr-body">{all.length > 0 ? t("firstRun.model.noneReady") : t("firstRun.model.none")}</p>
          {blocked.length > 0 ? (
            <ul className="fr-blocked">
              {blocked.map((model) => (
                <li key={model.target_id}>
                  <span>{model.display_name} <span className="meta mono">({model.provider})</span></span>
                  <span className="mdl-prov__blocker">{model.blocker?.trim() || t("firstRun.model.blockerUnknown")}</span>
                </li>
              ))}
            </ul>
          ) : null}
          <div><Button icon="sliders" onPress={onOpenModels}>{t("firstRun.model.openModels")}</Button></div>
        </>
      )}
    </div>
  );
}

function CloudStep({ headingRef }: StepProps) {
  const { t } = useTranslation("models");
  const credentials = useNexoStore((state) => state.credentials);
  const saved = credentials.filter((credential) => credential.source !== "missing").map((credential) => credential.name);
  return (
    <div className="fr-step">
      <h2 className="h2" ref={headingRef} tabIndex={-1}>{t("firstRun.cloud.title")}</h2>
      <p className="fr-body">{t("firstRun.cloud.body")}</p>
      <CredentialForm />
      {saved.length > 0 ? <p className="fr-body" role="status">{t("firstRun.cloud.saved", { list: saved.join(", ") })}</p> : null}
    </div>
  );
}

function ProjectStep({ headingRef }: StepProps) {
  const { t } = useTranslation("models");
  const workspace = useNexoStore((state) => state.workspace);
  const activeConversationId = useNexoStore((state) => state.activeConversationId);
  const openAsProject = useNexoStore((state) => state.openAsProject);
  const pickWorkspace = useNexoStore((state) => state.pickWorkspace);
  return (
    <div className="fr-step">
      <h2 className="h2" ref={headingRef} tabIndex={-1}>{t("firstRun.project.title")}</h2>
      <p className="fr-body">{t("firstRun.project.body")}</p>
      <div>
        <Button icon="folderOpen" onPress={() => void (activeConversationId ? openAsProject() : pickWorkspace())}>
          {t("firstRun.project.pick")}
        </Button>
      </div>
      <p className="fr-body" role="status">
        {workspace ? t("firstRun.project.chosen", { path: workspace }) : t("firstRun.project.none")}
      </p>
    </div>
  );
}
