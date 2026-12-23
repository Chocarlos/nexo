// Entrada del canal de actualizaciones en el proceso principal.
//
// El renderer solo aporta lo que el usuario decide: el `owner/repo` y, en Linux, el formato `deb`. El destino
// (plataforma + arquitectura) y la version instalada los fija este proceso, y la carpeta de descarga sale de un
// dialogo nativo: ni rutas ni URL ni destinos cruzan desde el renderer.

import { RELEASE_REPOSITORY_PATTERN, type BridgeRequest, type ReleaseTarget } from "../shared/protocol";

export interface ReleaseRuntime {
  readonly platform: string;
  readonly arch: string;
  readonly version: string;
}

interface RequestBase { readonly conversation_id: string; readonly id: string }

const SYSTEMS: Readonly<Record<string, "windows" | "macos" | "linux">> = { win32: "windows", darwin: "macos", linux: "linux" };
const ARCHITECTURES: Readonly<Record<string, "x64" | "arm64">> = { x64: "x64", arm64: "arm64" };
const HIDDEN = /[\p{Cc}\p{Cf}]/u;

/** Destino del instalador para esta plataforma; null si el canal no publica instaladores para ella. */
export function releaseTarget(platform: string, arch: string): ReleaseTarget | null {
  const system = Object.hasOwn(SYSTEMS, platform) ? SYSTEMS[platform] : undefined;
  const cpu = Object.hasOwn(ARCHITECTURES, arch) ? ARCHITECTURES[arch] : undefined;
  return system && cpu ? `${system}-${cpu}` : null;
}

function exactKeys(args: Record<string, unknown>, allowed: readonly string[]): void {
  if (Object.keys(args).some((key) => !allowed.includes(key))) throw new Error("Campos de actualizacion invalidos.");
}

function token(value: unknown): string {
  if (typeof value !== "string" || value.length === 0 || value.length > 200 || HIDDEN.test(value)) throw new Error("Campo de actualizacion invalido.");
  return value;
}

/** `release.channel` desde el renderer: solo `check` y `download`; `prepare_download` nace del dialogo nativo. */
export function releaseChannelRequest(args: Record<string, unknown>, base: RequestBase, runtime: ReleaseRuntime): BridgeRequest {
  if (args.operation === "check") {
    exactKeys(args, ["operation", "repository", "package_format"]);
    if (typeof args.repository !== "string" || !RELEASE_REPOSITORY_PATTERN.test(args.repository)) throw new Error("Repositorio de actualizaciones invalido.");
    if (args.package_format !== undefined && (args.package_format !== "deb" || runtime.platform !== "linux")) throw new Error("Formato de instalador invalido.");
    const target = releaseTarget(runtime.platform, runtime.arch);
    if (target === null) throw new Error("Esta plataforma no tiene instalador en el canal.");
    if (typeof runtime.version !== "string" || runtime.version.length === 0 || runtime.version.length > 64) throw new Error("Version instalada invalida.");
    return {
      type: "release.channel", ...base, operation: "check", repository: args.repository, target, current_version: runtime.version,
      ...(args.package_format === "deb" ? { package_format: "deb" as const } : {}),
    };
  }
  if (args.operation === "download") {
    exactKeys(args, ["operation", "approval_id", "confirmation_token", "approved"]);
    if (typeof args.approved !== "boolean") throw new Error("Decision de descarga invalida.");
    return { type: "release.channel", ...base, operation: "download", approval_id: token(args.approval_id), confirmation_token: token(args.confirmation_token), approved: args.approved };
  }
  throw new Error("Operacion de actualizaciones invalida.");
}

/** Tras elegir la carpeta en el dialogo nativo: el host valida la ruta, retiene la oferta y pide la aprobacion. */
export function releaseDestinationRequest(base: RequestBase, directory: string): BridgeRequest {
  return { type: "release.channel", ...base, operation: "prepare_download", output_dir: directory };
}
