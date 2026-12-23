// Compatibilidad por archivo para runtimes sin la feature code_graph. `tool.run` acepta dos
// herramientas de solo lectura del inventario que dan una parte del dato:
//   - expand_dependencies {path}  -> artifacts.dependencies: dependencias conocidas del
//     archivo segun el inventario (importaciones directas, un salto).
//   - read_related_tests {path}   -> artifacts.paths: tests por coincidencia de NOMBRE.
//     Es una heuristica: si ningun test coincide el runtime devuelve los 4 primeros tests
//     del inventario, asi que se muestra como «aproximado».
// El resultado se atribuye por id de peticion y conversacion; nunca por orden
// de llegada o por el nombre compartido con otras consultas.
import { getBridge } from "../bridge";
import { runRuntimeTool } from "../runtimeTool";
import { normalizePath, useNexoStore } from "../store";

export interface PathLookupResult {
  readonly path: string;
  /** Dependencias del archivo segun el inventario del runtime (importaciones directas). */
  readonly dependencies: readonly string[];
  /** Tests relacionados por nombre (heuristico). */
  readonly tests: readonly string[];
}

export type LookupUnavailable = "no-bridge" | "sidecar" | "no-conversation";

export interface RuntimeLookupPort {
  /** null si se puede consultar; si no, el motivo. */
  unavailable(): LookupUnavailable | null;
  lookup(path: string): Promise<PathLookupResult>;
}

interface Options {
  readonly timeoutMs?: number;
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function failureMessage(payload: Record<string, unknown>): string {
  for (const key of ["output", "blocked_reason", "error"]) {
    const value = payload[key];
    if (typeof value === "string" && value.trim()) return value.trim().slice(0, 300);
  }
  return typeof payload.status === "string" ? payload.status : "error";
}

function isBusy(conversationId: string): boolean {
  const conversation = useNexoStore.getState().conversationsById[conversationId];
  if (!conversation) return false;
  const status = conversation.summary.runtime_status;
  return status === "running" || status === "queued" || conversation.pendingApproval !== null || conversation.turnInFlight || conversation.sendPending;
}

/** Espera a que la conversacion libere la operacion (runtime.status terminal tras el tool.result). */
function waitIdle(conversationId: string, deadline: number): Promise<void> {
  if (!isBusy(conversationId)) return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    let done = false;
    const finish = (fn: () => void) => {
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      unsubscribe();
      fn();
    };
    const unsubscribe = useNexoStore.subscribe(() => { if (!isBusy(conversationId)) finish(resolve); });
    const timer = window.setTimeout(() => finish(() => reject(new Error("timeout"))), Math.max(0, deadline - Date.now()));
  });
}

type ToolName = "expand_dependencies" | "read_related_tests";

/**
 * Lanza UNA herramienta y espera su `tool.result` nuevo. La sesion del bridge solo admite una
 * operacion activa por conversacion (BridgeSession._schedule_operation responde `busy` a la
 * segunda), asi que las dos herramientas se lanzan en serie, nunca a la vez.
 */
function runAndWait(
  conversationId: string,
  name: ToolName,
  path: string,
  accept: (artifacts: Record<string, unknown>) => boolean,
  deadline: number,
): Promise<Record<string, unknown>> {
  return runRuntimeTool(conversationId, name, { path }, { timeoutMs: Math.max(0, deadline - Date.now()) }).then((payload) => {
    if (payload.status !== "ok") throw new Error(failureMessage(payload));
    const artifacts = (typeof payload.artifacts === "object" && payload.artifacts !== null ? payload.artifacts : {}) as Record<string, unknown>;
    if (!accept(artifacts)) throw new Error("invalid-response");
    return artifacts;
  });
}

export function createRuntimeLookup(options: Options = {}): RuntimeLookupPort {
  const timeoutMs = options.timeoutMs ?? 15_000;
  // Las consultas de este puerto se encadenan: asi un `read_related_tests` (que no devuelve la
  // ruta consultada) solo puede pertenecer a la consulta en curso.
  let queue: Promise<unknown> = Promise.resolve();
  return {
    unavailable(): LookupUnavailable | null {
      if (!getBridge()) return "no-bridge";
      const state = useNexoStore.getState();
      if (state.sidecarState !== "ready") return "sidecar";
      if (!state.activeConversationId) return "no-conversation";
      return null;
    },
    lookup(path: string): Promise<PathLookupResult> {
      const run = async (): Promise<PathLookupResult> => {
        const initial = useNexoStore.getState();
        const conversationId = initial.activeConversationId;
        const clean = path.trim();
        if (!getBridge() || !conversationId || initial.sidecarState !== "ready") throw new Error("unavailable");
        if (!clean) throw new Error("empty-path");
        if (isBusy(conversationId)) throw new Error("busy");
        const wanted = normalizePath(clean);
        const deadline = Date.now() + timeoutMs;
        // Se correlaciona por la ruta que el runtime devuelve en artifacts.path.
        const deps = await runAndWait(conversationId, "expand_dependencies", clean, (artifacts) => typeof artifacts.path === "string" && normalizePath(artifacts.path) === wanted, deadline);
        // El tool.result llega ANTES de que la sesion libere la operacion: si se lanzara ya la
        // segunda herramienta, el bridge responderia `busy`.
        await waitIdle(conversationId, deadline);
        const related = await runAndWait(conversationId, "read_related_tests", clean, () => true, deadline);
        return { path: clean, dependencies: stringList(deps.dependencies), tests: stringList(related.paths) };
      };
      const result = queue.then(run, run);
      queue = result.catch(() => undefined);
      return result;
    },
  };
}
