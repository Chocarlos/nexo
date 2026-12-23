// Formulario y lista de credenciales de proveedores (compartidos por ModelsScreen y FirstRun).
// El secreto vive solo en estado local y efimero: no pasa a Zustand, localStorage, el chat
// ni ningun payload de evento, y se limpia en cuanto Electron acepta el mensaje IPC.
import { useEffect, useId, useMemo, useState, type FormEvent } from "react";
import { Input, Label, TextField } from "react-aria-components";
import { useTranslation } from "react-i18next";
import type { CredentialDescriptor } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { Button, ConfirmDialog, Pill } from "../ui";
import { DEFAULT_CREDENTIAL_NAME, isValidCredentialName, SUGGESTED_CREDENTIAL_NAMES } from "./modelsView";

export function CredentialForm() {
  const { t } = useTranslation("models");
  const refresh = useNexoStore((state) => state.refreshCredentials);
  const save = useNexoStore((state) => state.saveCredential);
  const credentials = useNexoStore((state) => state.credentials);
  const credentialError = useNexoStore((state) => state.credentialError);
  const clearCredentialError = useNexoStore((state) => state.clearCredentialError);
  const sidecarState = useNexoStore((state) => state.sidecarState);
  const listId = useId();
  const [credentialName, setCredentialName] = useState<string>(DEFAULT_CREDENTIAL_NAME);
  const [secret, setSecret] = useState("");
  const [formError, setFormError] = useState<string | null>(null);

  const names = useMemo(
    () => [...new Set<string>([...SUGGESTED_CREDENTIAL_NAMES, ...credentials.map((item) => item.name)])],
    [credentials],
  );
  const ready = sidecarState === "ready";

  // Al montar se pide el estado actual de las credenciales (como hacia el modal anterior).
  useEffect(() => { refresh(); }, [refresh]);

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    clearCredentialError();
    const name = credentialName.trim();
    if (!isValidCredentialName(name)) {
      setFormError(t("credentials.errorName"));
      return;
    }
    if (!secret) {
      setFormError(t("credentials.errorSecret"));
      return;
    }
    setFormError(null);
    const accepted = save(name, secret);
    // Se limpia en cuanto el mensaje IPC de un solo uso ha sido aceptado (o rechazado).
    setSecret("");
    if (!accepted) setFormError(t("credentials.errorRuntime"));
  };

  const message = credentialError ? `${t("credentials.errorPrefix")} ${credentialError}` : formError;

  return (
    <form className="mdl-form" onSubmit={submit} noValidate>
      {message ? <p className="mdl-alert" role="alert">{message}</p> : null}
      <div className="mdl-form__row">
        <TextField
          className="mdl-field"
          value={credentialName}
          onChange={(value) => {
            clearCredentialError();
            setFormError(null);
            setCredentialName(value.toUpperCase());
          }}
        >
          <Label className="meta">{t("credentials.alias")}</Label>
          <Input className="field mono" list={listId} autoComplete="off" spellCheck={false} />
          <datalist id={listId}>{names.map((name) => <option key={name} value={name} />)}</datalist>
        </TextField>
        <TextField
          className="mdl-field"
          type="password"
          value={secret}
          onChange={(value) => {
            clearCredentialError();
            setFormError(null);
            setSecret(value);
          }}
        >
          <Label className="meta">{t("credentials.secret")}</Label>
          <Input className="field" autoComplete="new-password" spellCheck={false} placeholder={t("credentials.secretPlaceholder")} />
        </TextField>
      </div>
      <div className="mdl-form__actions">
        <Button type="submit" variant="primary" icon="key" isDisabled={!ready}>{t("credentials.save")}</Button>
        <Button variant="ghost" icon="refresh" onPress={refresh} isDisabled={!ready}>{t("credentials.refresh")}</Button>
      </div>
    </form>
  );
}

function storageLabel(t: (key: string) => string, storage: CredentialDescriptor["storage"]): string {
  switch (storage) {
    case "dpapi":
      return t("credentials.storageDpapi");
    case "keyring":
      return t("credentials.storageKeyring");
    case "file":
      return t("credentials.storageFile");
    case "environment":
      return t("credentials.storageEnvironment");
    default:
      return storage;
  }
}

export function CredentialList() {
  const { t } = useTranslation("models");
  const credentials = useNexoStore((state) => state.credentials);
  const remove = useNexoStore((state) => state.deleteCredential);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);

  return (
    <>
      {credentials.length === 0 ? (
        <p className="meta">{t("credentials.empty")}</p>
      ) : (
        <ul className="mdl-creds" aria-label={t("credentials.listLabel")}>
          {credentials.map((credential) => (
            <li key={credential.name} className="mdl-cred">
              <div className="mdl-cred__text">
                <span className="mono mdl-cred__name">{credential.name}</span>
                <span className="meta">
                  {credential.source === "environment"
                    ? t("credentials.sourceEnvironment")
                    : credential.source === "store"
                      ? (credential.hint
                        ? `${credential.hint} · ${storageLabel(t, credential.storage)}`
                        : storageLabel(t, credential.storage))
                      : t("credentials.sourceMissing")}
                </span>
                {credential.profiles.length > 0 ? (
                  <span className="meta">{t("credentials.profiles", { list: credential.profiles.join(", ") })}</span>
                ) : null}
              </div>
              {credential.source === "store" ? (
                <Button
                  size="sm"
                  variant="danger"
                  icon="trash"
                  isDisabled={!ready}
                  aria-label={t("credentials.deleteLabel", { name: credential.name })}
                  onPress={() => setPendingDelete(credential.name)}
                >
                  {t("credentials.delete")}
                </Button>
              ) : (
                <Pill tone={credential.source === "environment" ? "acc" : "mut"}>
                  {credential.source === "environment" ? t("credentials.storageEnvironment") : t("credentials.sourceMissing")}
                </Pill>
              )}
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
        title={t("credentials.deleteTitle")}
        confirmLabel={t("credentials.delete")}
        danger
        onConfirm={() => { if (pendingDelete) remove(pendingDelete); }}
      >
        {t("credentials.deleteBody", { name: pendingDelete ?? "" })}
      </ConfirmDialog>
    </>
  );
}
