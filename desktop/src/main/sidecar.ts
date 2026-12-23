// Lanza y supervisa el sidecar Python `nexo bridge` (proceso hijo, stdio NDJSON).
//
// Responsabilidades:
//  - spawn del sidecar (dev: `python -m nexo.cli bridge`; prod: binario empaquetado).
//  - handshake: enviar `hello` y esperar `ready`; verificar `ready.protocol`
//    contra PROTOCOL_VERSION (bloquea con "down" si hay drift de version).
//  - framing NDJSON (ver ndjson.ts); reenvia cada BridgeEvent por el emitter.
//  - INVARIANTE DE SEGURIDAD: el stderr del hijo va SOLO al log de la app, jamas
//    al renderer como contenido.
//  - supervision: reinicio con backoff exponencial ante caidas inesperadas;
//    emite el estado (starting | ready | reconnecting | down).
//  - apagado limpio: `shutdown` por stdin -> SIGTERM -> kill duro tras una gracia
//    (evita sidecars huerfanos al cerrar la app).
//
// No importa `electron`: main.ts resuelve la config de arranque (dev/prod) y la
// inyecta, de modo que este modulo es puro Node y testeable en aislamiento.

import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { EventEmitter } from "node:events";

import { PROTOCOL_VERSION } from "../shared/protocol";
import type { BridgeEvent, BridgeRequest, LogEvent, ReadyEvent } from "../shared/protocol";
import { NdjsonParser, encodeRequest } from "./ndjson";

export type SidecarState = "starting" | "ready" | "reconnecting" | "down";
export interface SidecarStatus {
  state: SidecarState;
  reason: string | null;
}

export type LogLevel = "debug" | "info" | "warn" | "error";

// Config de arranque resuelta por main.ts segun dev/prod.
export interface SpawnConfig {
  // "python": dev (`python -m nexo.cli bridge`); "binary": prod (sidecar congelado).
  mode: "python" | "binary";
  command: string;
  args: string[];
  cwd: string;
  env: Record<string, string>;
  // Si el arranque no es posible (p.ej. no se hallo el repo root en dev), se
  // rellena aqui y start() pasa directo a "down" con el motivo en el log.
  error?: string;
}

const BACKOFF_BASE_MS = 500;
const BACKOFF_MAX_MS = 10_000;
const HANDSHAKE_TIMEOUT_MS = 8_000;
// El ejecutable congelado tambien extrae/inicializa su runtime antes de leer
// hello. QA nativo midio ready en 8,84 y 15,05 s; no reiniciar procesos validos
// por aplicarles el plazo del interprete de desarrollo. Sigue siendo acotado.
const PACKAGED_HANDSHAKE_TIMEOUT_MS = 30_000;
const SHUTDOWN_GRACE_MS = 3_000;
// Fallos de arranque consecutivos (sin llegar nunca a `ready`) antes de rendirse
// y quedar en "down". Un `ready` exitoso reinicia el contador, asi que las
// caidas transitorias que se recuperan no cuentan para este limite.
const MAX_CONSECUTIVE_FAILURES = 5;
const MAX_RECENT_LOGS = 200;

// Emitter tipado: eventos del protocolo y cambios de estado del sidecar.
export interface Sidecar {
  on(event: "event", listener: (bridgeEvent: BridgeEvent) => void): this;
  on(event: "state", listener: (state: SidecarState, status: SidecarStatus) => void): this;
  off(event: "event", listener: (bridgeEvent: BridgeEvent) => void): this;
  off(event: "state", listener: (state: SidecarState, status: SidecarStatus) => void): this;
  emit(event: "event", bridgeEvent: BridgeEvent): boolean;
  emit(event: "state", state: SidecarState, status: SidecarStatus): boolean;
}

export class Sidecar extends EventEmitter {
  private config: SpawnConfig;
  private readonly logger: (level: LogLevel, message: string) => void;

  private child: ChildProcessWithoutNullStreams | null = null;
  private readonly parser = new NdjsonParser();
  private currentState: SidecarState = "down";
  private currentReason: string | null = null;
  private lastFailureReason: string | null = null;

  private started = false;
  private stopping = false;
  private terminationHandled = false;
  private failures = 0;
  private generation = 0;

  private restartTimer: ReturnType<typeof setTimeout> | null = null;
  private handshakeTimer: ReturnType<typeof setTimeout> | null = null;
  // Motivo terminal de bloqueo (drift de protocolo): NO se reintenta.
  private disabledReason: string | null = null;
  private lastReady: ReadyEvent | null = null;
  private readonly recentLogs: LogEvent[] = [];

  constructor(config: SpawnConfig, logger?: (level: LogLevel, message: string) => void) {
    super();
    this.config = config;
    this.logger = logger ?? defaultLogger;
  }

  get state(): SidecarState {
    return this.currentState;
  }

  get status(): SidecarStatus {
    return { state: this.currentState, reason: this.currentReason };
  }

  get recentLogEvents(): LogEvent[] {
    return [...this.recentLogs];
  }

  // Ultimo `ready` valido (para reenviarlo a un renderer que recarga).
  get lastReadyEvent(): ReadyEvent | null {
    return this.lastReady;
  }

  // Arranca el sidecar. Idempotente: llamadas repetidas (p.ej. did-finish-load
  // en cada recarga del renderer) no relanzan el proceso.
  start(): void {
    if (this.started) {
      return;
    }
    this.started = true;
    if (this.config.error) {
      const reason = `No se puede lanzar el sidecar: ${this.config.error}`;
      this.recordFailure(reason);
      this.log("error", reason);
      this.setState("down", reason);
      return;
    }
    this.spawnChild();
  }

  // Reinicio controlado para cambios de workspace. Conserva el mismo emitter e
  // IPC wiring, pero mata el hijo viejo antes de lanzar uno con nueva config.
  async restart(config: SpawnConfig): Promise<void> {
    this.clearTimers();
    this.config = config;
    this.disabledReason = null;
    this.lastFailureReason = null;
    this.currentReason = null;
    this.lastReady = null;
    this.failures = 0;

    if (!this.started) {
      this.start();
      return;
    }

    this.stopping = true;
    await this.stopChild();
    this.stopping = false;
    this.terminationHandled = false;
    this.parser.reset();

    if (this.config.error) {
      const reason = `No se puede lanzar el sidecar: ${this.config.error}`;
      this.recordFailure(reason);
      this.log("error", reason);
      this.setState("down", reason);
      return;
    }
    this.spawnChild();
  }

  // Envia un request del renderer al sidecar. Se descarta (con log) si el
  // sidecar no esta "ready": la UI ya conoce el estado por onSidecarState.
  send(request: BridgeRequest): void {
    if (this.currentState !== "ready") {
      this.log("warn", `Request '${request.type}' descartado: sidecar en estado '${this.currentState}'.`);
      return;
    }
    this.writeRaw(encodeRequest(request));
  }

  // Apagado limpio para el cierre de la app: shutdown -> SIGTERM -> kill duro.
  async stop(shutdownRequestId?: string): Promise<void> {
    this.stopping = true;
    this.clearTimers();
    await this.stopChild(shutdownRequestId);
  }

  private async stopChild(shutdownRequestId?: string): Promise<void> {
    const child = this.child;
    if (child === null) {
      this.setState("down", null);
      return;
    }

    // 1) apagado cooperativo por stdin.
    this.writeRaw(encodeRequest({ type: "shutdown", ...(shutdownRequestId ? { id: shutdownRequestId } : {}) }));

    await new Promise<void>((resolve) => {
      let settled = false;
      const finish = (): void => {
        if (!settled) {
          settled = true;
          resolve();
        }
      };
      child.once("exit", finish);
      // 2) SIGTERM si no salio en la gracia.
      setTimeout(() => {
        if (!settled) {
          this.log("warn", "El sidecar no salio tras 'shutdown'; enviando SIGTERM.");
          this.killChild("SIGTERM");
        }
      }, SHUTDOWN_GRACE_MS);
      // 3) kill duro si sigue vivo tras otra gracia.
      setTimeout(() => {
        if (!settled) {
          this.log("error", "El sidecar sigue vivo; enviando SIGKILL.");
          this.killChild("SIGKILL");
          finish();
        }
      }, SHUTDOWN_GRACE_MS * 2);
    });

    this.child = null;
    this.setState("down", null);
  }

  // ------------------------------------------------------------------ //
  // Ciclo de vida del proceso hijo.
  // ------------------------------------------------------------------ //
  private spawnChild(): void {
    const generation = ++this.generation;
    this.terminationHandled = false;
    this.lastFailureReason = null;
    this.parser.reset();
    this.lastReady = null;
    this.setState("starting", null);

    let child: ChildProcessWithoutNullStreams;
    try {
      // stdio por defecto = pipe en las 3 vias (stdin/stdout/stderr).
      child = spawn(this.config.command, this.config.args, {
        cwd: this.config.cwd,
        env: { ...process.env, ...this.config.env },
        windowsHide: true,
      });
    } catch (error) {
      const reason = `spawn fallo: ${errorMessage(error)}`;
      this.recordFailure(reason);
      this.log("error", reason);
      this.onFailure();
      return;
    }
    this.child = child;

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      if (this.child === child && this.generation === generation) this.onStdout(chunk);
    });
    child.stderr.on("data", (chunk: string) => {
      if (this.child === child && this.generation === generation) this.onStderr(chunk);
    });
    child.on("error", (error: Error) => {
      if (this.child === child && this.generation === generation) this.onChildError(error);
    });
    child.on("exit", (code, signal) => {
      if (this.child === child && this.generation === generation) this.onChildExit(code, signal);
    });

    // Handshake: el sidecar solo emite `ready` en respuesta a `hello`.
    this.writeRaw(encodeRequest({ type: "hello" }));
    this.handshakeTimer = setTimeout(() => {
      this.handshakeTimer = null;
      const reason = "Timeout de handshake: el sidecar no envio 'ready'.";
      this.recordFailure(reason);
      this.log("error", reason);
      // Escala SIGTERM->SIGKILL: un sidecar wedged (import lento) podria ignorar
      // SIGTERM y nunca emitir exit -> sin escalado no se reinicia (el reinicio lo
      // dispara onFailure via exit) y quedaria orfano.
      this.terminateEscalating();
    }, this.config.mode === "binary" ? PACKAGED_HANDSHAKE_TIMEOUT_MS : HANDSHAKE_TIMEOUT_MS);
  }

  private onStdout(chunk: string): void {
    for (const parsed of this.parser.push(chunk)) {
      if (!parsed.ok) {
        // Linea NDJSON invalida: SOLO al log, nunca al renderer como contenido.
        this.log("error", `NDJSON invalido del sidecar: ${parsed.error.message}`);
        continue;
      }
      this.handleEvent(parsed.event);
    }
  }

  private onStderr(chunk: string): void {
    // INVARIANTE DE SEGURIDAD: el stderr del sidecar (prints del engine, trazas)
    // va SOLO al log de la app; jamas se reenvia al renderer.
    const text = chunk.replace(/\s+$/u, "");
    if (text) {
      this.log("debug", `[sidecar stderr] ${text}`);
    }
  }

  private handleEvent(event: BridgeEvent): void {
    const safeEvent = sanitizeBridgeEvent(event);
    if (safeEvent.type === "ready") {
      // onReady fija el estado (en drift de version: 'down' + mata, sin retry).
      // El `ready` se REENVIA igual al renderer: su `protocol` incompatible dispara
      // el aviso de "actualizar" (store.applyEvent -> protocolOk=false + banner),
      // que de otro modo seria inalcanzable.
      this.onReady(safeEvent);
    }
    if (safeEvent.type === "log") {
      this.rememberLog(safeEvent);
    }
    this.emit("event", safeEvent);
  }

  // Verifica el handshake. Devuelve false si el `ready` es incompatible (no
  // reenviar) y deja el sidecar en "down" terminal.
  private onReady(event: ReadyEvent): boolean {
    if (this.handshakeTimer !== null) {
      clearTimeout(this.handshakeTimer);
      this.handshakeTimer = null;
    }
    if (event.protocol !== PROTOCOL_VERSION) {
      this.disabledReason =
        `Protocolo del bridge incompatible: sidecar='${event.protocol}', app='${PROTOCOL_VERSION}'. ` +
        "Actualiza Nexo Desktop o el runtime de Nexo (upgrade needed).";
      this.log("error", this.disabledReason);
      this.setState("down", this.disabledReason);
      // Problema de version, no transitorio: se mata (escalando) y NO se reintenta.
      this.terminateEscalating();
      return false;
    }
    this.failures = 0;
    this.lastFailureReason = null;
    this.lastReady = event;
    this.setState("ready", null);
    this.log("info", "Sidecar listo (handshake 'ready' verificado).");
    return true;
  }

  private onChildError(error: Error): void {
    // p.ej. ENOENT si el ejecutable no existe. `exit` puede no dispararse tras
    // un fallo de arranque, asi que la terminacion se maneja aqui tambien.
    const reason = `Error del proceso sidecar: ${errorMessage(error)}`;
    this.recordFailure(reason);
    this.log("error", reason);
    this.onFailure();
  }

  private onChildExit(code: number | null, signal: NodeJS.Signals | null): void {
    const reason = `El sidecar termino (code=${code ?? "null"}, signal=${signal ?? "null"}).`;
    if (!this.stopping && this.disabledReason === null && this.lastFailureReason === null) {
      this.recordFailure(reason);
    }
    this.log("info", reason);
    this.onFailure();
  }

  // Punto unico de terminacion (error de arranque o exit), idempotente por
  // intento de spawn para no programar reinicios duplicados.
  private onFailure(): void {
    if (this.terminationHandled) {
      return;
    }
    this.terminationHandled = true;
    if (this.handshakeTimer !== null) {
      clearTimeout(this.handshakeTimer);
      this.handshakeTimer = null;
    }
    this.child = null;

    if (this.stopping || this.disabledReason !== null) {
      // Cierre intencional o drift de version: estado terminal, sin reintentos.
      this.setState("down", this.stopping ? null : this.disabledReason);
      return;
    }

    this.failures += 1;
    if (this.failures >= MAX_CONSECUTIVE_FAILURES) {
      const detail = this.lastFailureReason ? ` Ultima causa: ${this.lastFailureReason}` : "";
      const reason = `El sidecar fallo ${this.failures} veces seguidas; se marca 'down'.${detail}`;
      this.log("error", reason);
      this.setState("down", reason);
      return;
    }
    this.scheduleRestart();
  }

  private scheduleRestart(): void {
    const delay = Math.min(BACKOFF_BASE_MS * 2 ** (this.failures - 1), BACKOFF_MAX_MS);
    this.setState("reconnecting", this.lastFailureReason);
    this.log("info", `Reintentando el sidecar en ${delay}ms (intento ${this.failures}).`);
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null;
      if (this.stopping) {
        return;
      }
      this.spawnChild();
    }, delay);
  }

  private writeRaw(line: string): void {
    const child = this.child;
    if (child === null || !child.stdin.writable) {
      this.log("warn", "No se pudo escribir al sidecar: stdin no disponible.");
      return;
    }
    child.stdin.write(line, (error) => {
      if (error) {
        this.log("error", `Error escribiendo al sidecar: ${errorMessage(error)}`);
      }
    });
  }

  // Termina el hijo escalando SIGTERM -> SIGKILL tras una gracia (evita orfanos
  // si el proceso ignora SIGTERM, p.ej. wedged en un import lento). El exit final
  // dispara onFailure (reinicio con backoff, o 'down' terminal segun el caso).
  private terminateEscalating(): void {
    const child = this.child;
    const generation = this.generation;
    if (child === null) return;
    this.killChild("SIGTERM");
    setTimeout(() => {
      // El hijo puede salir y recuperarse antes de esta gracia. La escalada
      // pertenece al intento original, nunca al nuevo proceso ya conectado.
      if (this.child === child && this.generation === generation) {
        this.killChild("SIGKILL");
      }
    }, SHUTDOWN_GRACE_MS);
  }

  private killChild(signal: NodeJS.Signals): void {
    const child = this.child;
    // NO se filtra por `child.killed`: se vuelve true tras el PRIMER kill (aunque
    // el proceso lo ignore), lo que anularia la escalada SIGTERM->SIGKILL de stop()
    // y dejaria sidecars huerfanos. kill() sobre un proceso ya salido es un no-op.
    if (child === null) {
      return;
    }
    try {
      child.kill(signal);
    } catch (error) {
      this.log("error", `kill(${signal}) fallo: ${errorMessage(error)}`);
    }
  }

  private clearTimers(): void {
    if (this.restartTimer !== null) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
    if (this.handshakeTimer !== null) {
      clearTimeout(this.handshakeTimer);
      this.handshakeTimer = null;
    }
  }

  private setState(next: SidecarState, reason?: string | null): void {
    const nextReason = next === "ready" || next === "starting" ? null : reason ? redactSensitiveLogText(reason) : null;
    if (this.currentState === next && this.currentReason === nextReason) {
      return;
    }
    this.currentState = next;
    this.currentReason = nextReason;
    this.emit("state", next, this.status);
  }

  private recordFailure(message: string): void {
    this.lastFailureReason = redactSensitiveLogText(message);
  }

  private log(level: LogLevel, message: string): void {
    const safeMessage = redactSensitiveLogText(message);
    this.logger(level, safeMessage);
    const event: LogEvent = { type: "log", level, message: safeMessage };
    this.rememberLog(event);
    this.emit("event", event);
  }

  private rememberLog(event: LogEvent): void {
    this.recentLogs.push(event);
    if (this.recentLogs.length > MAX_RECENT_LOGS) {
      this.recentLogs.splice(0, this.recentLogs.length - MAX_RECENT_LOGS);
    }
  }
}

function defaultLogger(level: LogLevel, message: string): void {
  const line = `[nexo-sidecar] ${message}`;
  if (level === "error") {
    console.error(line);
  } else if (level === "warn") {
    console.warn(line);
  } else if (level === "debug") {
    console.debug(line);
  } else {
    console.info(line);
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

const LOG_MAX_CHARS = 2000;

const KNOWN_SECRET_PATTERNS: readonly [RegExp, string][] = [
  [
    /-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----/g,
    "[REDACTED_PRIVATE_KEY]",
  ],
  [/\bghp_[A-Za-z0-9]{16,}\b/g, "[REDACTED_GH_TOKEN]"],
  [/\bgithub_pat_[A-Za-z0-9_]{20,}\b/g, "[REDACTED_GH_TOKEN]"],
  [/\bxox[abprs]-[A-Za-z0-9-]{8,}\b/g, "[REDACTED_SLACK_TOKEN]"],
  [/\bsk-[A-Za-z0-9_-]{12,}\b/g, "[REDACTED_API_KEY]"],
  [/\bAKIA[0-9A-Z]{16}\b/g, "[REDACTED_AWS_KEY]"],
  [/\bASIA[0-9A-Z]{16}\b/g, "[REDACTED_AWS_KEY]"],
  [/\bBearer\s+[A-Za-z0-9._-]{12,}/gi, "Bearer [REDACTED_TOKEN]"],
  [/\bBasic\s+(?=[A-Za-z0-9+/]*[\d=])[A-Za-z0-9+/]{16,}={0,2}/gi, "Basic [REDACTED_TOKEN]"],
  [/\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g, "[REDACTED_JWT]"],
  [/\b([a-z][a-z0-9+.-]*:\/\/[^\s:/@]+):([^\s:/@]+)@/gi, "$1:[REDACTED]@"],
  [/(AccountKey|SharedAccessKey|Pwd|Password)=([^;\s]+)/gi, "$1=[REDACTED]"],
];

const SECRET_ASSIGNMENT_RE =
  /\b((?:[a-z0-9]+[_-]+)*(?:api[_-]?key|secret[_-]?key|access[_-]?key|client[_-]?secret|token|secret|password|passwd|authorization|auth[_-]?token))\s*[:=]\s*(?:'[^'\r\n]+'|"[^"\r\n]+"|[^\s,;'"\r\n]+)/gi;
const SECRET_MAPPING_RE =
  /((?:['"])(?:[a-z0-9]+[_-]+)*(?:api[_-]?key|secret[_-]?key|access[_-]?key|client[_-]?secret|token|secret|password|passwd|authorization|auth[_-]?token)(?:['"])\s*:\s*)(['"])([^'"]+)\2/gi;
const HIGH_ENTROPY_TOKEN_RE =
  /\b(?:(?=[A-Za-z0-9_-]{32,}\b)(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9_-]{32,}|[A-Za-z0-9_-]{48,})\b/g;

export function redactSensitiveLogText(value: unknown, maxChars = LOG_MAX_CHARS): string {
  let rendered = String(value ?? "");
  for (const [pattern, replacement] of KNOWN_SECRET_PATTERNS) {
    rendered = rendered.replace(pattern, replacement);
  }
  rendered = rendered.replace(SECRET_ASSIGNMENT_RE, (_match, key: string) => `${key}=[REDACTED]`);
  rendered = rendered.replace(
    SECRET_MAPPING_RE,
    (_match, prefix: string, quote: string, secret: string) =>
      `${prefix}${quote}${secret.startsWith("[REDACTED") ? secret : "[REDACTED]"}${quote}`,
  );
  rendered = rendered.replace(HIGH_ENTROPY_TOKEN_RE, (token) =>
    new Set(token).size > 1 ? "[REDACTED_TOKEN]" : token,
  );
  if (maxChars >= 0 && rendered.length > maxChars) {
    return `${rendered.slice(0, maxChars)}\n[contenido truncado]`;
  }
  return rendered;
}

function sanitizeBridgeEvent(event: BridgeEvent): BridgeEvent {
  if (event.type === "log") {
    return { ...event, level: normalizeLogLevel(event.level), message: redactSensitiveLogText(event.message) };
  }
  if (event.type === "error") {
    return { ...event, message: redactSensitiveLogText(event.message) };
  }
  return event;
}

function normalizeLogLevel(level: string): LogLevel {
  return level === "debug" || level === "info" || level === "warn" || level === "error" ? level : "info";
}
