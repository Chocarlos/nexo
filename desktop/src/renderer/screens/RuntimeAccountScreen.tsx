import { useEffect, useState } from "react";
import { isDiagnosticsView, type DiagnosticsView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { useNexoStore } from "../store";
import { AccountScreen, type AccountLicenseSnapshot } from "./AccountScreen";

/** El motor informa la edicion efectiva: la declarada por una licencia degradada a Free no llega al Desktop. */
export function licenseSnapshot(license: DiagnosticsView["license"]): AccountLicenseSnapshot {
  return {
    status: license.status,
    effectiveEdition: license.edition,
    expiresAt: license.expires_at,
    enforcementMode: license.enforcement,
    degradedToFree: license.degraded_to_free,
  };
}

type Reading =
  | { readonly state: "idle" }
  | { readonly state: "loading" }
  | { readonly state: "ready"; readonly snapshot: AccountLicenseSnapshot }
  | { readonly state: "failed" };

/** Composicion de produccion: lee la licencia del motor local con la misma peticion que Diagnostico (`diagnostics.get`). */
export function RuntimeAccountScreen() {
  const id = useNexoStore((state) => state.activeConversationId);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.diagnostics_view === 1);
  const enabled = ready && supported && !!id;
  const [reading, setReading] = useState<Reading>({ state: "idle" });

  useEffect(() => {
    const bridge = getBridge();
    // Sin motor listo, sin la capacidad o sin conversacion abierta no se pide nada ni se inventa ningun dato.
    if (!enabled || !id || !bridge?.requestView) {
      setReading({ state: "idle" });
      return undefined;
    }
    const controller = new AbortController();
    setReading({ state: "loading" });
    void runRuntimeRequest(id, (requestId) => { bridge.requestView!(id, "diagnostics.get", requestId); },
      (event) => event.type === "diagnostics.snapshot" ? { diagnostics: event.diagnostics } : undefined,
      { signal: controller.signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 })
      .then((result) => {
        if (controller.signal.aborted) return;
        if (!isDiagnosticsView(result.diagnostics)) throw new Error("invalid-diagnostics");
        setReading({ state: "ready", snapshot: licenseSnapshot(result.diagnostics.license) });
      })
      .catch(() => { if (!controller.signal.aborted) setReading({ state: "failed" }); });
    return () => controller.abort();
  }, [enabled, id]);

  return <AccountScreen snapshot={reading.state === "ready" ? reading.snapshot : null} loading={reading.state === "loading"} />;
}
