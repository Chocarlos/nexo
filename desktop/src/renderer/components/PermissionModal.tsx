import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { ConfirmDialog, Dialog, DialogBody, DialogFooter, Button } from "../ui";

export function PermissionModal() {
  const { t } = useTranslation("system");
  const warning = useNexoStore((s) => s.permissionWarning);
  const decisionMode = useNexoStore((s) => s.permissionDecisionMode);
  const confirmAutomatic = useNexoStore((s) => s.confirmAutomatic);
  const dismissWarning = useNexoStore((s) => s.dismissPermissionWarning);
  const resolveReduction = useNexoStore((s) => s.resolvePermissionReduction);

  if (warning?.mode === "ask") {
    return (
      <Dialog open onOpenChange={(open) => { if (!open) dismissWarning(); }} title={t("permissionDegradedTitle")}>
        <DialogBody><p role="alert">{warning.warning}</p></DialogBody>
        <DialogFooter><Button onPress={dismissWarning}>{t("permissionDegradedDismiss")}</Button></DialogFooter>
      </Dialog>
    );
  }

  if (warning) {
    return (
      <ConfirmDialog
        open={true}
        onOpenChange={(open) => {
          if (!open) dismissWarning();
        }}
        title={t("permissionWarningTitle")}
        confirmLabel={t("permissionWarningConfirm")}
        cancelLabel={t("cancel", { ns: "common" })}
        danger={true}
        onConfirm={confirmAutomatic}
      >
        {warning.warning}
      </ConfirmDialog>
    );
  }

  if (decisionMode) {
    return (
      <Dialog
        open={true}
        // Sin decision implicita: Esc, la X o pulsar fuera no eligen por la persona.
        // Solo los dos botones resuelven la reduccion (igual que el modal anterior).
        onOpenChange={() => undefined}
        dismissable={false}
        hideClose
        title={t("permissionReductionTitle")}
      >
        <DialogBody>
          <div className="ui-dlg-text">
            {t("permissionReductionBody", { mode: t(`composer.permission.${decisionMode}`, { ns: "conversation", defaultValue: decisionMode }) })}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button onPress={() => resolveReduction("next_turn")}>
            {t("permissionReductionNext")}
          </Button>
          <Button variant="danger" solid onPress={() => resolveReduction("interrupt_now")}>
            {t("permissionReductionInterrupt")}
          </Button>
        </DialogFooter>
      </Dialog>
    );
  }

  return null;
}
