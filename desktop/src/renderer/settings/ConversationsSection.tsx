import { useTranslation } from "react-i18next";
import { Switch } from "../ui";
import { useUiStore } from "../uiStore";

/** Preferencias locales de las conversaciones (Ajustes → General). No viajan al motor: son de esta ventana. */
export function ConversationsSection() {
  const { t } = useTranslation("settings");
  const enabled = useUiStore((s) => s.prefs.confirmDeletePhrase);
  const setPref = useUiStore((s) => s.setPref);
  return (
    <section className="settings-sec" aria-labelledby="conversations-heading">
      <h2 id="conversations-heading" className="h2">{t("conversations.section")}</h2>
      <div className="card">
        <div className="set">
          <div className="txt"><b id="conversations-delete-phrase">{t("conversations.deletePhrase")}</b><span>{t("conversations.deletePhraseHint")}</span></div>
          <Switch aria-labelledby="conversations-delete-phrase" isSelected={enabled} onChange={(selected) => setPref("confirmDeletePhrase", selected)} />
        </div>
      </div>
    </section>
  );
}
