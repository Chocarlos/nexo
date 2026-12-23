// Ajustes (Ajustes.dc.html). Navegacion por secciones a la izquierda y contenido a la
// derecha. Apariencia usa preferencias locales; las demás secciones reflejan
// capacidades reales del Desktop y declaran con claridad lo que aún no existe.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useUiStore, type Accent, type Density, type LanguagePref, type MotionPref, type ThemeMode } from "../uiStore";
import { Ic } from "../shell/Ic";
import type { IconName } from "../ui/iconPaths";
import { radioGroupKeyDown } from "../ui/radioKeys";
import { ConversationsSection } from "../settings/ConversationsSection";
import { ExecutionSection } from "../settings/ExecutionSection";
import { IsolationSection } from "../settings/IsolationSection";
import { CloudPolicySection } from "../settings/CloudPolicySection";
import { useNexoStore } from "../store";
import { version as appVersion } from "../../../package.json";
import { CONTRACT_NAME, PROTOCOL_VERSION, type PermissionMode } from "../../shared/protocol";
import { Button, Kbd } from "../ui";

type SectionId =
  | "general" | "appearance" | "shortcuts" | "notifications"
  | "models" | "credentials"
  | "permissions" | "risk" | "isolation" | "cloud"
  | "projects" | "editors" | "library"
  | "api" | "license" | "updates" | "diagnostics" | "about";

const NAV: Array<{ group: string; items: Array<{ id: SectionId; icon: IconName }> }> = [
  { group: "personal", items: [{ id: "general", icon: "gear" }, { id: "appearance", icon: "palette" }, { id: "shortcuts", icon: "keyboard" }, { id: "notifications", icon: "bell" }] },
  { group: "models", items: [{ id: "models", icon: "cpu" }, { id: "credentials", icon: "key" }] },
  { group: "security", items: [{ id: "permissions", icon: "shield" }, { id: "risk", icon: "alert" }, { id: "isolation", icon: "box" }, { id: "cloud", icon: "cloud" }] },
  { group: "projects", items: [{ id: "projects", icon: "folder" }, { id: "editors", icon: "plug" }, { id: "library", icon: "library" }] },
  { group: "system", items: [{ id: "api", icon: "api" }, { id: "license", icon: "badge" }, { id: "updates", icon: "refresh" }, { id: "diagnostics", icon: "shieldOk" }, { id: "about", icon: "info" }] },
];

const ACCENT_SWATCH: Record<Accent, string> = { blue: "#2f6ae0", indigo: "#5a4fe0", teal: "#0f7a6d", coral: "#b8502b" };
const ACCENTS = Object.keys(ACCENT_SWATCH) as Accent[];

export function SettingsScreen() {
  const { t } = useTranslation("settings");
  const [section, setSection] = useState<SectionId>("appearance");
  const [query, setQuery] = useState("");
  const navigate = useUiStore((s) => s.navigate);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const activeTitle = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.summary.title ?? null : null));
  const permissionMode = useNexoStore((s) => s.permissionMode);
  const setPermissionMode = useNexoStore((s) => s.setPermissionMode);
  const q = query.trim().toLocaleLowerCase();

  return (
    <div className="settings">
      <aside className="subnav settings-nav" aria-label={t("navLabel")}>
        <h2 className="subnav-title">{t("title")}</h2>
        <div className="settings-search">
          <Ic name="search" />
          <label className="sr" htmlFor="settings-search">{t("search")}</label>
          <input id="settings-search" className="field" type="search" placeholder={t("search")} value={query} onChange={(event) => setQuery(event.currentTarget.value)} />
        </div>
        <nav aria-label={t("navLabel")}>
          {NAV.map(({ group, items }) => {
            const visible = items.filter((item) => !q || t(`nav.${item.id}`).toLocaleLowerCase().includes(q));
            if (visible.length === 0) return null;
            return (
              <div key={group}>
                <p className="lbl settings-group">{t(`groups.${group}`)}</p>
                {visible.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="row"
                    aria-current={section === item.id ? "page" : undefined}
                    onClick={() => {
                      if (item.id === "models" || item.id === "credentials") navigate("models");
                      else if (item.id === "diagnostics") navigate("diagnostics");
                      else if (item.id === "library") navigate("library");
                      else setSection(item.id);
                    }}
                  >
                    <Ic name={item.icon} /><span className="ttl">{t(`nav.${item.id}`)}</span>
                  </button>
                ))}
              </div>
            );
          })}
        </nav>
      </aside>
      <section className="settings-main" aria-labelledby="settings-h1">
        <div key={section} className="settings-page enter-screen">
          <h1 id="settings-h1" className="h1">{t(`nav.${section}`)}</h1>
          {section === "appearance" ? <AppearanceSection /> : section === "general" ? <><ConversationsSection /><ExecutionSection /></> : section === "isolation" ? <IsolationSection /> : section === "models" || section === "diagnostics" || section === "library" ? null : (
            <SettingsSection section={section} activeId={activeId} activeTitle={activeTitle} permissionMode={permissionMode} setPermissionMode={setPermissionMode} navigate={navigate} />
          )}
        </div>
      </section>
    </div>
  );
}

const SHORTCUTS = ["sidebar", "newConversation", "settings", "attach", "send", "newline", "reject"] as const;
const PERMISSION_MODES: readonly PermissionMode[] = ["ask", "accept_edits", "automatic"];
const WEB_ACCESS = ["off", "docs", "todo"] as const;
type InfoSection = "general" | "notifications" | "risk" | "cloud" | "projects" | "editors" | "api";

function ConversationNetworkSection() {
  const { t } = useTranslation("settings");
  const state = useNexoStore((s) => s.activeConversationId ? s.conversationsById[s.activeConversationId] : undefined);
  const ready = useNexoStore((s) => s.sidecarState === "ready");
  const sendChat = useNexoStore((s) => s.sendChat);
  const saved = state?.scope?.network_access;
  const access = WEB_ACCESS.find((value) => value === saved);
  return (
    <div className="card">
      <div className="set">
        <div className="txt">
          <label htmlFor="conversation-web-access">{t("permissions.web.title")}</label>
          <span>{t("permissions.web.scope")}</span>
        </div>
        <select
          id="conversation-web-access"
          className="field"
          disabled={!ready || !access || Boolean(state?.turnInFlight || state?.sendPending || state?.pendingApproval)}
          value={access ?? ""}
          onChange={(event) => {
            const next = WEB_ACCESS.find((value) => value === event.currentTarget.value);
            if (next && next !== access) sendChat(`/web ${next}`);
          }}
        >
          {!access ? <option value="">{t("permissions.web.unavailable")}</option> : null}
          {WEB_ACCESS.map((value) => <option value={value} key={value}>{t(`permissions.web.modes.${value}`)}</option>)}
        </select>
      </div>
    </div>
  );
}

// Secciones sin controles reales en el bridge 0.5: texto honesto, sin interruptores ficticios.
// Atajos: solo los que existen en AppShell (Ctrl B/N/,), Composer (Ctrl U, Enter, Mayus Enter)
// y ApprovalModal (Esc). Permisos: textos fieles a nexo/permission_policy.py.
function SettingsSection({ section, activeId, activeTitle, permissionMode, setPermissionMode, navigate }: {
  section: SectionId; activeId: string | null; activeTitle: string | null; permissionMode: PermissionMode;
  setPermissionMode: (mode: PermissionMode) => void;
  navigate: (route: "models") => void;
}) {
  const { t } = useTranslation("settings");
  const openDiagnostics = useUiStore((s) => s.openDiagnostics);
  if (section === "cloud") return <CloudPolicySection />;
  // Licencia y actualizaciones se gestionan en Diagnostico (un solo sitio, sin controles duplicados): aqui se explica y se lleva a la tarjeta.
  if (section === "license" || section === "updates") {
    return (
      <section className="settings-sec">
        <div className="card"><div className="set">
          <div className="txt"><b>{t(`${section}.title`)}</b><span>{t(`${section}.body`)}</span></div>
          <Button onPress={() => openDiagnostics(section)}>{t(`${section}.action`)}</Button>
        </div></div>
      </section>
    );
  }
  if (section === "shortcuts") {
    return (
      <section className="settings-sec" aria-labelledby="h-shortcuts">
        <h2 id="h-shortcuts" className="h2">{t("shortcuts.title")}</h2>
        <p className="meta">{t("shortcuts.hint")}</p>
        <dl className="card" style={{ margin: 0 }}>
          {SHORTCUTS.map((key) => (
            <div className="set" key={key}>
              <dt className="txt"><b>{t(`shortcuts.${key}`)}</b></dt>
              <dd style={{ margin: 0 }}><Kbd>{t(`shortcuts.keys.${key}`)}</Kbd></dd>
            </div>
          ))}
        </dl>
      </section>
    );
  }
  if (section === "credentials") {
    return (
      <section className="settings-sec">
        <div className="card"><div className="set">
          <div className="txt"><b>{t("credentials.title")}</b><span>{t("credentials.body")}</span></div>
          <Button onPress={() => navigate("models")}>{t("credentials.action")}</Button>
        </div></div>
      </section>
    );
  }
  if (section === "permissions") {
    return (
      <section className="settings-sec" aria-labelledby="h-permissions">
        <h2 id="h-permissions" className="h2">{t("permissions.title")}</h2>
        <p className="meta">{t("permissions.scope")}</p>
        <p className="meta">{activeId ? t("permissions.activeConversation", { title: activeTitle || activeId }) : t("permissions.noConversation")}</p>
        <div className="card">
          {PERMISSION_MODES.map((mode) => {
            const current = activeId !== null && permissionMode === mode;
            return (
              <div className="set" key={mode}>
                <div className="txt"><b>{t(`permissions.modes.${mode}.title`)}</b><span>{t(`permissions.modes.${mode}.body`)}</span></div>
                <Button
                  variant={mode === "automatic" ? "danger" : "default"}
                  isDisabled={!activeId || current}
                  aria-label={`${current ? t("permissions.current") : t("permissions.choose")}: ${t(`permissions.modes.${mode}.title`)}`}
                  onPress={() => setPermissionMode(mode)}
                >
                  {current ? t("permissions.current") : t("permissions.choose")}
                </Button>
              </div>
            );
          })}
        </div>
        <ConversationNetworkSection />
      </section>
    );
  }
  if (section === "about") {
    return (
      <section className="settings-sec">
        <div className="card">
          <div className="set"><div className="txt"><b>{t("about.version")}</b><span>{appVersion}</span></div></div>
          <div className="set"><div className="txt"><b>{t("about.protocol")}</b><span>{CONTRACT_NAME} · {PROTOCOL_VERSION}</span></div></div>
        </div>
      </section>
    );
  }
  const key = section as InfoSection;
  return (
    <section className="settings-sec">
      <div className="card"><div className="set"><div className="txt"><b>{t(`${key}.title`)}</b><span>{t(`${key}.body`)}</span></div></div></div>
    </section>
  );
}

function AppearanceSection() {
  const { t } = useTranslation("settings");
  const prefs = useUiStore((s) => s.prefs);
  const setPref = useUiStore((s) => s.setPref);
  return (
    <section className="settings-sec" aria-labelledby="h-theme">
      <h2 id="h-theme" className="h2">{t("appearance.section")}</h2>
      <div className="card">
        <div className="set">
          <div className="txt"><b>{t("appearance.theme")}</b><span>{t("appearance.themeHint")}</span></div>
          <Radio<ThemeMode> label={t("appearance.theme")} value={prefs.themeMode} onChange={(value) => setPref("themeMode", value)}
            options={[["system", t("appearance.system")], ["light", t("appearance.light")], ["dark", t("appearance.dark")]]} />
        </div>
        <div className="set">
          <div className="txt"><b>{t("appearance.density")}</b><span>{t("appearance.densityHint")}</span></div>
          <Radio<Density> label={t("appearance.density")} value={prefs.density} onChange={(value) => setPref("density", value)}
            options={[["comfortable", t("appearance.comfortable")], ["compact", t("appearance.compact")]]} />
        </div>
        <div className="set">
          <div className="txt"><b>{t("appearance.accent")}</b><span>{t("appearance.accentHint")}</span></div>
          <div className="swatches" role="radiogroup" aria-label={t("appearance.accent")} onKeyDown={(event) => radioGroupKeyDown(event, ACCENTS, prefs.accent, (value) => setPref("accent", value))}>
            {ACCENTS.map((accent) => (
              <button
                key={accent}
                type="button"
                role="radio"
                aria-checked={prefs.accent === accent}
                tabIndex={prefs.accent === accent ? 0 : -1}
                aria-label={t(`appearance.accents.${accent}`)}
                title={t(`appearance.accents.${accent}`)}
                className="swatch"
                style={{ background: ACCENT_SWATCH[accent] }}
                onClick={() => setPref("accent", accent)}
              >
                {prefs.accent === accent ? <Ic name="check" size="s" /> : null}
              </button>
            ))}
          </div>
        </div>
        <div className="set">
          <div className="txt"><b>{t("appearance.motion")}</b><span>{t("appearance.motionHint")}</span></div>
          <Radio<MotionPref> label={t("appearance.motion")} value={prefs.motion} onChange={(value) => setPref("motion", value)}
            options={[["system", t("appearance.system")], ["full", t("appearance.full")], ["reduced", t("appearance.reduced")]]} />
        </div>
        <div className="set">
          <div className="txt"><b>{t("appearance.language")}</b><span>{t("appearance.languageHint")}</span></div>
          <Radio<LanguagePref> label={t("appearance.language")} value={prefs.language} onChange={(value) => setPref("language", value)}
            options={[["system", t("appearance.system")], ["es", "Español"], ["en", "English"]]} />
        </div>
      </div>
    </section>
  );
}

/** Grupo de opciones exclusivas con semantica de radio y navegacion por flechas. */
function Radio<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: Array<[T, string]>; onChange: (value: T) => void }) {
  return (
    <div
      className="seg"
      role="radiogroup"
      aria-label={label}
      onKeyDown={(event) => radioGroupKeyDown(event, options.map(([id]) => id), value, onChange)}
    >
      {options.map(([id, text]) => (
        <button key={id} type="button" role="radio" aria-checked={value === id} tabIndex={value === id ? 0 : -1} data-selected={value === id || undefined} onClick={() => onChange(id)}>{text}</button>
      ))}
    </div>
  );
}
