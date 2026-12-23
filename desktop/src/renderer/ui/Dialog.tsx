import { useRef, useState, type ReactNode } from "react";
import {
  Dialog as AriaDialog,
  Heading,
  Input,
  Label,
  Modal,
  ModalOverlay,
  TextField,
} from "react-aria-components";
import { useTranslation } from "react-i18next";
import { Button } from "./Button";
import { cx } from "./cx";
import { IconButton } from "./IconButton";

export interface DialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  /** `alertdialog` para confirmaciones que interrumpen (lo usa ConfirmDialog). */
  role?: "dialog" | "alertdialog";
  /** Cerrar al pulsar fuera (true por defecto). Esc siempre cierra. */
  dismissable?: boolean;
  /** Oculta la X de la cabecera. */
  hideClose?: boolean;
  className?: string;
  /** Compone el contenido con `DialogBody` y `DialogFooter`. */
  children: ReactNode;
}

/** Dialogo modal: scrim `.scrim` + panel `.dlg`, foco atrapado, Esc para cerrar y foco devuelto al disparador. */
export function Dialog({
  open,
  onOpenChange,
  title,
  role = "dialog",
  dismissable = true,
  hideClose = false,
  className,
  children,
}: DialogProps) {
  const { t } = useTranslation("common");
  return (
    <ModalOverlay className="scrim" isOpen={open} onOpenChange={onOpenChange} isDismissable={dismissable}>
      <Modal className={cx("dlg", className)}>
        <AriaDialog role={role} className="ui-dlg">
          {({ close }) => (
            <>
              <header className="ui-dlg-head">
                <Heading slot="title" className="h2 ttl">
                  {title}
                </Heading>
                {hideClose ? null : <IconButton icon="x" label={t("close")} size="xs" onPress={close} />}
              </header>
              {children}
            </>
          )}
        </AriaDialog>
      </Modal>
    </ModalOverlay>
  );
}

export function DialogBody({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx("ui-dlg-body", className)}>{children}</div>;
}

export function DialogFooter({ children, className }: { children: ReactNode; className?: string }) {
  return <footer className={cx("ui-dlg-foot", className)}>{children}</footer>;
}

/* ---------- ConfirmDialog ---------- */

export interface ConfirmDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  /** Cuerpo del dialogo (que va a pasar y que consecuencias tiene). */
  children?: ReactNode;
  confirmLabel: string;
  /** Por defecto `common:cancel`. */
  cancelLabel?: string;
  /** Accion destructiva: boton de confirmar rojo y foco inicial en Cancelar. */
  danger?: boolean;
  /** Texto que la persona debe teclear exacto para habilitar la confirmacion (p. ej. el nombre de la accion). */
  confirmText?: string;
  /** Instruccion sobre el campo; por defecto `common:typeToConfirm`. */
  confirmTextHint?: string;
  onConfirm: (typedText?: string) => void;
}

export function ConfirmDialog({ open, onOpenChange, title, ...content }: ConfirmDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title={title} role="alertdialog" hideClose>
      <ConfirmContent {...content} onClose={() => onOpenChange(false)} />
    </Dialog>
  );
}

// Componente interno: su estado (texto tecleado) se descarta al cerrar el dialogo.
function ConfirmContent({
  children,
  onClose,
  confirmLabel,
  cancelLabel,
  danger = false,
  confirmText,
  confirmTextHint,
  onConfirm,
}: Omit<ConfirmDialogProps, "open" | "onOpenChange" | "title"> & { onClose: () => void }) {
  const { t } = useTranslation("common");
  const [typed, setTyped] = useState("");
  const needsText = confirmText !== undefined;
  const canConfirm = !needsText || typed.trim() === confirmText.trim();
  // Una sola confirmacion por apertura: el contenido sigue montado durante la animacion de
  // salida, y un doble clic o un Enter repetido no deben repetir una accion destructiva.
  const confirmed = useRef(false);
  const confirm = () => {
    if (!canConfirm || confirmed.current) return;
    confirmed.current = true;
    if (needsText) onConfirm(typed);
    else onConfirm();
    onClose();
  };
  return (
    <>
      <DialogBody>
        {children ? <div className="ui-dlg-text">{children}</div> : null}
        {needsText ? (
          <TextField value={typed} onChange={setTyped} className="ui-dlg-field">
            <Label className="meta">{confirmTextHint ?? t("typeToConfirm", { text: confirmText })}</Label>
            <Input
              className="field"
              autoFocus
              autoComplete="off"
              spellCheck={false}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  confirm();
                }
              }}
            />
          </TextField>
        ) : null}
      </DialogBody>
      <DialogFooter>
        <Button autoFocus={danger && !needsText} onPress={onClose}>
          {cancelLabel ?? t("cancel")}
        </Button>
        <Button
          variant={danger ? "danger" : "primary"}
          solid={danger}
          autoFocus={!danger && !needsText}
          isDisabled={!canConfirm}
          onPress={confirm}
        >
          {confirmLabel}
        </Button>
      </DialogFooter>
    </>
  );
}
