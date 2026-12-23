// Estado «No disponible todavia»: el bridge 0.5 no expone el grafo de codigo. Ademas del
// aviso honesto ofrece la unica consulta REAL posible hoy: dependencias del inventario y
// tests relacionados por nombre de UN archivo, con las herramientas de solo lectura
// `expand_dependencies` y `read_related_tests` de `tool.run`.
import { useId, useMemo, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { Button, Icon, Pill } from "../ui";
import { createRuntimeLookup, type PathLookupResult, type RuntimeLookupPort } from "./runtimeLookup";

export interface UnavailableViewProps {
  /** Puerto de consulta (inyectable en tests). Por defecto, el bridge real. `null` la oculta. */
  readonly lookup?: RuntimeLookupPort | null;
}

type LookupState =
  | { readonly status: "idle" }
  | { readonly status: "running" }
  | { readonly status: "done"; readonly result: PathLookupResult }
  | { readonly status: "error"; readonly message: string };

export function UnavailableView({ lookup }: UnavailableViewProps) {
  const { t } = useTranslation("graph");
  const fallback = useMemo(() => createRuntimeLookup(), []);
  const port = lookup === undefined ? fallback : lookup;
  const [path, setPath] = useState("");
  const [state, setState] = useState<LookupState>({ status: "idle" });
  const inputId = useId().replace(/:/g, "-");
  const token = useRef(0);
  // Se suscribe al estado que decide si se puede consultar para que el aviso se actualice solo.
  useNexoStore((state) => `${state.sidecarState}|${state.activeConversationId ?? ""}`);
  const blocked = port ? port.unavailable() : null;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!port) return;
    if (!path.trim()) {
      setState({ status: "error", message: t("lookup.emptyPath") });
      return;
    }
    const mine = ++token.current;
    setState({ status: "running" });
    port.lookup(path).then(
      (result) => { if (token.current === mine) setState({ status: "done", result }); },
      (error: unknown) => {
        if (token.current !== mine) return;
        const raw = error instanceof Error ? error.message : "";
        const message = raw === "timeout" ? t("lookup.timeout") : raw === "busy" ? t("lookup.busy") : raw === "unavailable" ? t("lookup.unavailable.sidecar") : raw === "empty-path" ? t("lookup.emptyPath") : raw || "error";
        setState({ status: "error", message });
      },
    );
  };

  return (
    <div className="gr-unavailable">
      <div className="gr-unavailable-card">
        <Pill tone="mut">{t("unavailable.badge")}</Pill>
        <h1 className="h2">{t("title")}</h1>
        <p className="gr-unavailable-title">{t("unavailable.title")}</p>
        <p className="meta">{t("unavailable.body")}</p>
      </div>
      {port ? (
        <section className="gr-lookup card" aria-labelledby={`${inputId}-title`}>
          <h2 id={`${inputId}-title`} className="h2">{t("lookup.title")}</h2>
          <p className="meta">{t("unavailable.meanwhile")} {t("lookup.hint")}</p>
          {blocked ? <p className="meta" role="status">{t(`lookup.unavailable.${blocked}`)}</p> : null}
          <form className="gr-lookup-form" onSubmit={submit}>
            <label className="sr" htmlFor={inputId}>{t("lookup.label")}</label>
            <input
              id={inputId}
              className="field mono"
              value={path}
              placeholder={t("lookup.placeholder")}
              autoComplete="off"
              spellCheck={false}
              disabled={blocked !== null}
              onChange={(event) => setPath(event.target.value)}
            />
            <Button variant="primary" type="submit" isDisabled={blocked !== null || state.status === "running"}>
              {state.status === "running" ? t("lookup.running") : t("lookup.action")}
            </Button>
          </form>
          <div aria-live="polite">
            {state.status === "error" ? <p className="gr-lookup-error" role="alert"><Icon name="alert" size="s" /> {t("lookup.failed", { message: state.message })}</p> : null}
            {state.status === "done" ? <LookupResult result={state.result} /> : null}
          </div>
        </section>
      ) : null}
    </div>
  );
}

function PathList({ items, empty }: { readonly items: readonly string[]; readonly empty: string }) {
  if (items.length === 0) return <p className="meta">{empty}</p>;
  return (
    <ul className="gr-lookup-list">
      {items.map((item) => (
        <li key={item} className="mono" title={item}><bdi>{item}</bdi></li>
      ))}
    </ul>
  );
}

function LookupResult({ result }: { readonly result: PathLookupResult }) {
  const { t } = useTranslation("graph");
  return (
    <div className="gr-lookup-result">
      <p className="mono gr-lookup-path">{result.path}</p>
      <p className="lbl">{t("lookup.deps")}</p>
      <PathList items={result.dependencies} empty={t("lookup.depsEmpty")} />
      <p className="lbl">{t("lookup.tests")}</p>
      <PathList items={result.tests} empty={t("lookup.testsEmpty")} />
      <p className="meta">{t("lookup.testsNote")}</p>
    </div>
  );
}
