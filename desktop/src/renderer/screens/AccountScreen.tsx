// Pantalla de Cuenta y licencia (ruta account del riel).
// Muestra con honestidad el licenciamiento local-first de Nexo (README): la
// edicion, el estado y la expiracion llegan del motor local (RuntimeAccountScreen
// los pide con diagnostics.get) y, sin esa lectura, no se inventan usuarios,
// planes, ediciones ni fechas. Sin enlaces de red: solo rutas de documentacion
// del repositorio para copiar.
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { CONTRACT_NAME, PROTOCOL_VERSION } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { Button, Icon, Pill } from "../ui";
import "./account.css";

export interface AccountLicenseSnapshot {
  readonly status?: string | null;
  readonly edition?: string | null;
  readonly effectiveEdition?: string | null;
  readonly licenseType?: string | null;
  readonly licenseId?: string | null;
  readonly customerId?: string | null;
  readonly issuedAt?: string | null;
  readonly expiresAt?: string | null;
  readonly enforcementMode?: "advisory" | "enforced" | string | null;
  readonly degradedToFree?: boolean | null;
  readonly localFirst?: boolean | null;
  readonly limits?: Readonly<Record<string, number>> | null;
  readonly features?: Readonly<Record<string, boolean>> | null;
  readonly messages?: readonly string[] | null;
}

export interface AccountScreenProps {
  readonly snapshot?: AccountLicenseSnapshot | null;
  /** El motor aun esta respondiendo: se muestra una lectura en curso en lugar del aviso de licencia no disponible. */
  readonly loading?: boolean;
}

type CliCommandId = "status" | "activation" | "import" | "clear";

// Subcomandos reales de nexo/commands/license_commands.py. El token de `clear`
// es CLEAR_LICENSE_TOKEN de nexo/licensing.py; el test lo contrasta con el runtime.
export const LICENSE_CLEAR_TOKEN = "CONFIRM-CLEAR-LICENSE";
const CLI_COMMAND_IDS: readonly CliCommandId[] = ["status", "activation", "import", "clear"];

interface DocFileItem {
  readonly id: "licenseArtifact" | "updateContract" | "securityModel" | "desktopBridge";
  readonly path: string;
}

export const ACCOUNT_DOC_FILES: readonly DocFileItem[] = [
  { id: "licenseArtifact", path: "docs/contracts/license-artifact.md" },
  { id: "updateContract", path: "docs/update-contract.md" },
  { id: "securityModel", path: "docs/security-model.md" },
  { id: "desktopBridge", path: "docs/contracts/desktop-bridge.md" },
];

export function AccountScreen({ snapshot, loading = false }: AccountScreenProps = {}) {
  const { t } = useTranslation("account");
  const sidecarState = useNexoStore((s) => s.sidecarState);
  const [notice, setNotice] = useState<string | null>(null);

  const copyText = useCallback(
    async (text: string) => {
      // Sin API de portapapeles no se anuncia una copia que no ha ocurrido.
      if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
        setNotice(t("noticeCopyFailed"));
        return;
      }
      try {
        await navigator.clipboard.writeText(text);
        setNotice(t("noticeCopied", { value: text }));
      } catch {
        setNotice(t("noticeCopyFailed"));
      }
    },
    [t],
  );

  const hasSnapshot = Boolean(snapshot);
  const unknown = t("unknownValue");
  // Sin snapshot del runtime no se afirma ninguna edicion: Desktop no sabe si hay
  // una licencia importada en este equipo.
  const missing = loading ? t("loading") : t("unavailable");
  const effectiveEdition = snapshot
    ? (snapshot.effectiveEdition ?? snapshot.edition ?? unknown)
    : missing;
  // Free sin licencia importada es el estado normal; solo lo demas pide atencion.
  const statusTone = snapshot?.status === "active" || snapshot?.status === "free" ? "ok" : "warn";
  const engineText =
    sidecarState === "ready" || sidecarState === "starting" || sidecarState === "reconnecting"
      ? t(`technical.engine.${sidecarState}`)
      : t("technical.engine.down");
  const cliCommand = (id: CliCommandId) => t(`cli.commands.${id}.cmd`, { token: LICENSE_CLEAR_TOKEN });

  return (
    <div className="page acc-page">
      <header className="acc-head">
        <div className="acc-head__avatar" aria-hidden="true">
          <Icon name="users" size="m" />
        </div>
        <div className="acc-head__text">
          <h1 className="h1">{t("title")}</h1>
          <p className="acc-head__sub">{t("subtitle")}</p>
        </div>
      </header>

      {notice ? (
        <p className="acc-notice" role="status" aria-live="polite">
          {notice}
        </p>
      ) : null}

      <div className="kpis acc-kpis" role="region" aria-label={t("kpis.label")}>
        <div className="kpi">
          <span className="meta">{t("kpis.accountEnv")}</span>
          <span className="acc-kpi__val acc-kpi__val--accent">{t("kpis.accountEnvValue")}</span>
        </div>
        <div className="kpi">
          <span className="meta">{t("kpis.effectiveEdition")}</span>
          <span className="acc-kpi__val">{effectiveEdition}</span>
        </div>
        <div className="kpi">
          <span className="meta">{t("kpis.licenseStatus")}</span>
          <span className="acc-kpi__val">
            {hasSnapshot ? (
              <Pill tone={statusTone}>{snapshot?.status ?? unknown}</Pill>
            ) : (
              <Pill tone="mut">{missing}</Pill>
            )}
          </span>
        </div>
        <div className="kpi">
          <span className="meta">{t("kpis.verification")}</span>
          <span className="acc-kpi__val">{t("kpis.verificationValue")}</span>
        </div>
      </div>

      <section className="acc-section" aria-labelledby="h-acc-profile">
        <div className="acc-section__head">
          <h2 id="h-acc-profile" className="h2">{t("profile.title")}</h2>
          <Pill tone="acc">{t("profile.badge")}</Pill>
        </div>
        <div className="card acc-card">
          <div className="acc-callout acc-callout--accent">
            <span className="acc-callout__icon"><Icon name="shieldOk" size="m" /></span>
            <div className="acc-callout__text">
              <span className="acc-callout__body">{t("profile.body")}</span>
            </div>
          </div>
          <ul className="acc-notes">
            <li>{t("profile.credentialsNote")}</li>
            <li>{t("profile.localFirstNote")}</li>
          </ul>
        </div>
      </section>

      <section className="acc-section" aria-labelledby="h-acc-license">
        <div className="acc-section__head">
          <h2 id="h-acc-license" className="h2">{t("license.title")}</h2>
          <Pill tone="mut">{t("license.badge")}</Pill>
        </div>
        <div className="card acc-card">
          <div className="acc-callout">
            <span className="acc-callout__icon"><Icon name="box" size="m" /></span>
            <div className="acc-callout__text">
              <span className="acc-callout__title">{t("license.modelTitle")}</span>
              <span className="acc-callout__body">{t("license.modelBody")}</span>
              <details className="acc-tech-note">
                <summary>{t("license.modelTechTitle")}</summary>
                <p className="acc-callout__body">{t("license.modelTech")}</p>
              </details>
            </div>
          </div>

          {!hasSnapshot && loading ? (
            <div className="acc-callout" role="status">
              <span className="acc-callout__icon"><Icon name="box" size="m" /></span>
              <div className="acc-callout__text">
                <span className="acc-callout__title">{t("license.loadingTitle")}</span>
                <span className="acc-callout__body">{t("license.loadingBody")}</span>
              </div>
            </div>
          ) : !hasSnapshot ? (
            <div className="acc-callout acc-callout--warn">
              <span className="acc-callout__icon"><Icon name="alert" size="m" /></span>
              <div className="acc-callout__text">
                <span className="acc-callout__title">{t("license.unavailableTitle")}</span>
                <span className="acc-callout__body">{t("license.unavailableBody")}</span>
              </div>
              <Pill tone="warn">{t("unavailable")}</Pill>
            </div>
          ) : (
            <div className="acc-facts-container">
              {snapshot?.degradedToFree ? (
                <div className="acc-callout acc-callout--warn">
                  <span className="acc-callout__icon"><Icon name="alert" size="m" /></span>
                  <div className="acc-callout__text">
                    <span className="acc-callout__body">{t("license.degradedNotice")}</span>
                  </div>
                </div>
              ) : null}
              <dl className="acc-facts">
                <dt>{t("license.editionLabel")}</dt>
                <dd>{snapshot?.edition ?? unknown}</dd>

                <dt>{t("license.effectiveEditionLabel")}</dt>
                <dd>{effectiveEdition}</dd>

                <dt>{t("license.licenseTypeLabel")}</dt>
                <dd>{snapshot?.licenseType ?? unknown}</dd>

                <dt>{t("license.statusLabel")}</dt>
                <dd>
                  <Pill tone={statusTone}>{snapshot?.status ?? unknown}</Pill>
                </dd>

                {snapshot?.licenseId ? (
                  <>
                    <dt>{t("license.licenseIdLabel")}</dt>
                    <dd className="mono">{snapshot.licenseId}</dd>
                  </>
                ) : null}

                {snapshot?.customerId ? (
                  <>
                    <dt>{t("license.customerIdLabel")}</dt>
                    <dd className="mono">{snapshot.customerId}</dd>
                  </>
                ) : null}

                <dt>{t("license.expiresAtLabel")}</dt>
                <dd>{snapshot?.expiresAt ?? t("license.noExpiration")}</dd>

                {snapshot?.enforcementMode ? (
                  <>
                    <dt>{t("license.enforcementLabel")}</dt>
                    <dd><span className="mono">{snapshot.enforcementMode}</span></dd>
                  </>
                ) : null}
              </dl>
            </div>
          )}
        </div>
      </section>

      <section className="acc-section" aria-labelledby="h-acc-cli">
        <div className="acc-section__head">
          <h2 id="h-acc-cli" className="h2">{t("cli.title")}</h2>
        </div>
        <p className="meta">{t("cli.hint")}</p>
        <ul className="acc-list" aria-label={t("cli.title")}>
          {CLI_COMMAND_IDS.map((id) => (
            <li key={id} className="acc-item">
              <span className="acc-callout__icon" aria-hidden="true">
                <Icon name="terminal" size="m" />
              </span>
              <div className="acc-item__content">
                <span className="acc-item__title">
                  <code className="acc-code">{cliCommand(id)}</code>
                </span>
                <span className="acc-item__desc">{t(`cli.commands.${id}.desc`)}</span>
              </div>
              <Button
                size="sm"
                variant="ghost"
                icon="copy"
                onPress={() => copyText(cliCommand(id))}
                aria-label={`${t("cli.copyAction")}: ${cliCommand(id)}`}
              >
                {t("cli.copyAction")}
              </Button>
            </li>
          ))}
        </ul>
      </section>

      <section className="acc-section" aria-labelledby="h-acc-docs">
        <div className="acc-section__head">
          <h2 id="h-acc-docs" className="h2">{t("docs.title")}</h2>
        </div>
        <p className="meta">{t("docs.hint")}</p>
        <ul className="acc-list" aria-label={t("docs.title")}>
          {ACCOUNT_DOC_FILES.map((item) => (
            <li key={item.id} className="acc-item">
              <span className="acc-callout__icon" aria-hidden="true">
                <Icon name="file" size="m" />
              </span>
              <div className="acc-item__content">
                <span className="acc-item__title">
                  <span>{t(`docs.items.${item.id}.title`)}</span>
                  <code className="acc-code">{item.path}</code>
                </span>
                <span className="acc-item__desc">{t(`docs.items.${item.id}.desc`)}</span>
              </div>
              <Button
                size="sm"
                variant="ghost"
                icon="copy"
                onPress={() => copyText(item.path)}
                aria-label={`${t("docs.copyPath")}: ${item.path}`}
              >
                {t("docs.copyPath")}
              </Button>
            </li>
          ))}
        </ul>
      </section>

      <section className="acc-section" aria-labelledby="h-acc-tech">
        <div className="acc-section__head">
          <h2 id="h-acc-tech" className="h2">{t("technical.title")}</h2>
        </div>
        <div className="card acc-card">
          <div className="acc-tech-grid">
            <div className="acc-tech-box">
              <span className="acc-tech-box__label">{t("technical.protocolLabel")}</span>
              <span className="acc-tech-box__value mono">{`${CONTRACT_NAME} ${PROTOCOL_VERSION}`}</span>
            </div>
            <div className="acc-tech-box">
              <span className="acc-tech-box__label">{t("technical.engineLabel")}</span>
              <span className="acc-tech-box__value">{engineText}</span>
            </div>
            <div className="acc-tech-box">
              <span className="acc-tech-box__label">{t("technical.licenseSourceLabel")}</span>
              <span className="acc-tech-box__value">{t("technical.licenseSourceValue")}</span>
            </div>
          </div>
          <p className="meta">{t("technical.note")}</p>
        </div>
      </section>
    </div>
  );
}
