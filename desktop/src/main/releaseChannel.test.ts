import { describe, expect, it } from "vitest";
import { CORE_EVENT_TYPES, REQUEST_TYPES as CORE_REQUEST_TYPES, CONTRACT_NAME, PROTOCOL_VERSION, isReleaseChannelResult } from "../shared/protocol";
import { NdjsonParser } from "./ndjson";
import { releaseChannelRequest, releaseDestinationRequest, releaseTarget } from "./releaseChannel";

const base = { conversation_id: "c", id: "r1" };
const windows = { platform: "win32", arch: "x64", version: "0.1.0" };
const candidate = {
  repository: "owner/nexo", version: "1.2.0", release_url: "https://github.com/owner/nexo/releases/tag/v1.2.0",
  asset_name: "Nexo Desktop-1.2.0-x64.exe", size: 1234, sha256: "a".repeat(64), target: "windows-x64",
};
const result = { operation: "check", status: "available", reason: null, candidate, destination: null, download: null, approval_id: null, confirmation_token: null, expires_at: null };
const event = { type: "release.channel.result", id: "own", conversation_id: "a", result };

function parser(enabled = true) {
  const instance = new NdjsonParser();
  const ready = { type: "ready", contract: CONTRACT_NAME, protocol: PROTOCOL_VERSION,
    capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: CORE_REQUEST_TYPES, events: CORE_EVENT_TYPES }, features: enabled ? { release_channel: 1 } : {} } };
  expect(instance.push(JSON.stringify(ready) + "\n")[0].ok).toBe(true);
  return instance;
}
const parse = (value: unknown, enabled = true) => parser(enabled).push(JSON.stringify(value) + "\n")[0];

describe("destino de instalador", () => {
  it("traduce plataforma y arquitectura soportadas y rechaza el resto", () => {
    expect(releaseTarget("win32", "x64")).toBe("windows-x64");
    expect(releaseTarget("win32", "arm64")).toBe("windows-arm64");
    expect(releaseTarget("darwin", "arm64")).toBe("macos-arm64");
    expect(releaseTarget("linux", "x64")).toBe("linux-x64");
    for (const [platform, arch] of [["freebsd", "x64"], ["win32", "ia32"], ["linux", "riscv64"], ["__proto__", "x64"], ["linux", "constructor"]] as const) expect(releaseTarget(platform, arch)).toBeNull();
  });
});

describe("peticiones del canal desde el renderer", () => {
  it("check conserva solo el repositorio y fija destino y version desde el proceso principal", () => {
    expect(releaseChannelRequest({ operation: "check", repository: "owner/nexo" }, base, windows)).toEqual({
      type: "release.channel", ...base, operation: "check", repository: "owner/nexo", target: "windows-x64", current_version: "0.1.0",
    });
    expect(releaseChannelRequest({ operation: "check", repository: "owner/nexo", package_format: "deb" }, base, { platform: "linux", arch: "x64", version: "0.1.0" })).toMatchObject({ target: "linux-x64", package_format: "deb" });
  });
  it("rechaza repositorios, formatos y campos con autoridad que el renderer no puede aportar", () => {
    const check = (args: Record<string, unknown>, runtime = windows) => () => releaseChannelRequest({ operation: "check", repository: "owner/nexo", ...args }, base, runtime);
    for (const repository of ["", "owner", "owner/", "/repo", "a/b/c", "../x", "owner/repo?x=1", "https://github.com/o/r", " o/r", "o/r\n", "o\\r", "x".repeat(101) + "/r"]) expect(check({ repository })).toThrow();
    for (const extra of [{ target: "windows-arm64" }, { current_version: "99.0.0" }, { output_dir: "C:\\x" }, { download_url: "https://github.com/x" }, { approved: true }]) expect(check(extra)).toThrow();
    expect(check({ package_format: "deb" })).toThrow(); // deb solo existe en Linux
    expect(check({ package_format: "rpm" }, { platform: "linux", arch: "x64", version: "0.1.0" })).toThrow();
    expect(check({}, { platform: "freebsd", arch: "x64", version: "0.1.0" })).toThrow();
    expect(check({}, { ...windows, version: "" })).toThrow();
    expect(() => releaseChannelRequest({ operation: "prepare_download", output_dir: "C:\\x" }, base, windows)).toThrow();
    expect(() => releaseChannelRequest({ operation: "instalar" }, base, windows)).toThrow();
  });
  it("download solo reenvia la aprobacion; nada de rutas ni URL", () => {
    expect(releaseChannelRequest({ operation: "download", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", approved: true }, base, windows)).toEqual({
      type: "release.channel", ...base, operation: "download", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", approved: true,
    });
    const download = (args: Record<string, unknown>) => () => releaseChannelRequest({ operation: "download", approval_id: "g", confirmation_token: "t", approved: false, ...args }, base, windows);
    for (const args of [{ approved: "si" }, { approval_id: "" }, { confirmation_token: "x".repeat(201) }, { approval_id: "a\u202eb" }, { output_dir: "C:\\x" }, { download_url: "https://x" }, { repository: "o/r" }]) expect(download(args)).toThrow();
  });
  it("la carpeta solo entra por la peticion interna posterior al dialogo nativo", () => {
    expect(releaseDestinationRequest(base, "C:\\Descargas")).toEqual({ type: "release.channel", ...base, operation: "prepare_download", output_dir: "C:\\Descargas" });
  });
});

describe("resultado del canal en el cable negociado", () => {
  it("exige la feature, la conversacion y el id, y descarta campos ajenos", () => {
    expect(parse(event, false).ok).toBe(false);
    expect(parse({ ...event, conversation_id: "" }).ok).toBe(false);
    expect(parse({ ...event, id: {} }).ok).toBe(false);
    const parsed = parse({ ...event, result: { ...result, candidate: { ...candidate, download_url: "https://github.com/x", path: "C:\\x" }, injected: true } });
    expect(parsed).toMatchObject({ ok: true });
    expect(parsed.ok && parsed.event).toEqual(event);
  });
  it("valida cada estado y su coherencia", () => {
    const downloaded = { ...result, operation: "download", status: "downloaded", download: { path: "C:\\Descargas\\Nexo Desktop-1.2.0-x64.exe", sha256: "a".repeat(64), size: 1234 } };
    const approval = { ...result, operation: "prepare_download", status: "approval_required", destination: "C:\\Descargas", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", expires_at: "2026-10-26T10:00:00Z" };
    const failed = { ...result, status: "failed", reason: "network_unreachable", candidate: null };
    const good = [result, downloaded, approval, failed, { ...result, status: "current", candidate: null }, { ...result, operation: "download", status: "cancelled" }];
    for (const value of good) expect(isReleaseChannelResult(value)).toBe(true);
    const bad: unknown[] = [
      { ...result, status: "instalado" }, { ...result, operation: "run" }, { ...result, candidate: null }, { ...failed, reason: null }, { ...failed, reason: "Texto libre con espacios" },
      { ...result, candidate: { ...candidate, sha256: "A".repeat(64) } }, { ...result, candidate: { ...candidate, version: "1.2" } },
      { ...result, candidate: { ...candidate, target: "plan9-x64" } }, { ...result, candidate: { ...candidate, size: 0 } }, { ...result, candidate: { ...candidate, size: 2 ** 31 } },
      { ...result, candidate: { ...candidate, asset_name: "../x.exe" } }, { ...result, candidate: { ...candidate, repository: "otro/repo" } },
      { ...result, candidate: { ...candidate, release_url: "https://evil.example/owner/nexo/releases/tag/v1.2.0" } },
      { ...result, candidate: { ...candidate, release_url: "javascript:alert(1)" } },
      { ...downloaded, download: { ...downloaded.download, sha256: "x" } }, { ...downloaded, download: null }, { ...downloaded, reason: "x" },
      { ...approval, approval_id: null }, { ...approval, destination: null }, { ...result, approval_id: "hgrant_1" }, { ...result, destination: "C:\\x" },
      { ...approval, destination: "C:\\x\u202e" }, { ...result, download: { path: "C:\\x", sha256: "a".repeat(64), size: 1 } }, "texto", null,
    ];
    for (const value of bad) expect(isReleaseChannelResult(value)).toBe(false);
  });
});
