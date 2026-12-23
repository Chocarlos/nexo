import { useTranslation } from "react-i18next";
import { i18n } from "../i18n";
import { confirmScopeChange, dismissScopeChange, useScopeChange } from "../scopeChange";
import { Button, Dialog, DialogBody, DialogFooter } from "../ui";

const messages = {
  es: { folder: "Añadir carpeta de trabajo", project: "Abrir como proyecto", body: "Autoriza a esta conversación a trabajar con la carpeta seleccionada.", confirm: "Autorizar carpeta", cancel: "Cancelar", close: "Cerrar", working: "Actualizando la carpeta…", error: "No se pudo establecer la carpeta. Comprueba que existe y que tienes acceso, y vuelve a seleccionarla." },
  en: { folder: "Add working folder", project: "Open as project", body: "Allow this conversation to work with the selected folder.", confirm: "Allow folder", cancel: "Cancel", close: "Close", working: "Updating folder…", error: "Unable to set the folder. Check that it exists and is accessible, then select it again." },
};
for (const [language, resource] of Object.entries(messages)) i18n.addResourceBundle(language, "scopeChange", resource, true, true);

export function ScopeChangeDialog() {
  const { t } = useTranslation("scopeChange");
  const change = useScopeChange((s) => s.change);
  if (!change) return null;
  const running = change.phase === "running";
  return <Dialog open onOpenChange={(open) => { if (!open) dismissScopeChange(); }} dismissable={!running} hideClose={running}
    title={t(change.tool === "open_as_project" ? "project" : "folder")}>
    <DialogBody>
      <p>{t("body")}</p><p className="mono ui-dlg-text"><bdi>{change.path}</bdi></p>
      {running ? <p role="status">{t("working")}</p> : null}
      {change.phase === "error" ? <p role="alert">{t("error")}</p> : null}
    </DialogBody>
    <DialogFooter>
      <Button autoFocus isDisabled={running} onPress={dismissScopeChange}>{t(change.phase === "error" ? "close" : "cancel")}</Button>
      {change.phase === "confirm" ? <Button variant="primary" onPress={() => { void confirmScopeChange(); }}>{t("confirm")}</Button> : null}
    </DialogFooter>
  </Dialog>;
}
