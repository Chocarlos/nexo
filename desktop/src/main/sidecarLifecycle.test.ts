import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CONTRACT_NAME, CORE_EVENT_TYPES, PROTOCOL_VERSION, REQUEST_TYPES } from "../shared/protocol";
import { Sidecar } from "./sidecar";

const { spawnMock } = vi.hoisted(() => ({ spawnMock: vi.fn() }));
vi.mock("node:child_process", () => ({ spawn: spawnMock, default: { spawn: spawnMock } }));

function childProcess(exitOnTerm = true) {
  const child = Object.assign(new EventEmitter(), {
    stdin: new PassThrough(), stdout: new PassThrough(), stderr: new PassThrough(),
    kill: vi.fn<(signal: NodeJS.Signals) => boolean>(),
  });
  child.kill.mockImplementation((signal) => {
    if (exitOnTerm || signal === "SIGKILL") child.emit("exit", null, signal);
    return true;
  });
  return child;
}

function ready(child: ReturnType<typeof childProcess>, protocol = PROTOCOL_VERSION) {
  child.stdout.write(`${JSON.stringify({
    type: "ready", contract: CONTRACT_NAME, protocol,
    capabilities: { streaming: true, network: false, processing: "threaded_cancelable",
      core: { requests: [...REQUEST_TYPES], events: [...CORE_EVENT_TYPES] }, features: {} },
  })}\n`);
}

function supervisor(mode: "python" | "binary" = "python") {
  return new Sidecar({ mode, command: "test-bridge", args: [], cwd: process.cwd(), env: {} }, () => {});
}

beforeEach(() => { vi.useFakeTimers(); spawnMock.mockReset(); });
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); });

describe("sidecar process generations", () => {
  it("lets the frozen runtime finish a measured 15s startup without terminating it", async () => {
    const binary = childProcess();
    spawnMock.mockReturnValueOnce(binary);
    const sidecar = supervisor("binary");
    sidecar.start();
    await vi.advanceTimersByTimeAsync(15_100);
    expect(binary.kill).not.toHaveBeenCalled();
    ready(binary);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(sidecar.state).toBe("ready");
    expect(binary.kill).not.toHaveBeenCalled();
    expect(spawnMock).toHaveBeenCalledTimes(1);
  });

  it("still terminates a frozen runtime that exceeds its bounded 30s startup", async () => {
    const binary = childProcess(false);
    spawnMock.mockReturnValueOnce(binary);
    const sidecar = supervisor("binary");
    sidecar.start();
    await vi.advanceTimersByTimeAsync(29_999);
    expect(binary.kill).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(binary.kill.mock.calls).toEqual([["SIGTERM"]]);
    await vi.advanceTimersByTimeAsync(3000);
    expect(binary.kill.mock.calls).toEqual([["SIGTERM"], ["SIGKILL"]]);
  });

  it("does not kill a recovered ready process with a previous attempt's escalation", async () => {
    const first = childProcess();
    const replacement = childProcess();
    spawnMock.mockReturnValueOnce(first).mockReturnValueOnce(replacement);
    const sidecar = supervisor();
    sidecar.start();

    await vi.advanceTimersByTimeAsync(8000);
    expect(first.kill).toHaveBeenCalledWith("SIGTERM");
    expect(sidecar.state).toBe("reconnecting");
    await vi.advanceTimersByTimeAsync(500);
    ready(replacement);
    expect(sidecar.state).toBe("ready");

    await vi.advanceTimersByTimeAsync(2500);
    expect(replacement.kill).not.toHaveBeenCalled();
    expect(sidecar.state).toBe("ready");
    expect(spawnMock).toHaveBeenCalledTimes(2);
  });

  it("still escalates a wedged process and recovers after its actual exit", async () => {
    const wedged = childProcess(false);
    const replacement = childProcess();
    spawnMock.mockReturnValueOnce(wedged).mockReturnValueOnce(replacement);
    const sidecar = supervisor();
    sidecar.start();

    await vi.advanceTimersByTimeAsync(8000);
    expect(wedged.kill.mock.calls).toEqual([["SIGTERM"]]);
    expect(spawnMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(3000);
    expect(wedged.kill.mock.calls).toEqual([["SIGTERM"], ["SIGKILL"]]);
    await vi.advanceTimersByTimeAsync(500);
    ready(replacement);
    expect(sidecar.state).toBe("ready");
  });

  it("does not let a protocol-drift termination kill a manually restarted process", async () => {
    const incompatible = childProcess();
    const replacement = childProcess();
    spawnMock.mockReturnValueOnce(incompatible).mockReturnValueOnce(replacement);
    const sidecar = supervisor();
    sidecar.start();
    ready(incompatible, "0.5.0");
    expect(sidecar.state).toBe("down");
    expect(sidecar.status.reason).toContain("incompatible");

    await sidecar.restart({ mode: "binary", command: "updated-bridge", args: [], cwd: process.cwd(), env: {} });
    ready(replacement);
    await vi.advanceTimersByTimeAsync(3000);
    expect(replacement.kill).not.toHaveBeenCalled();
    expect(sidecar.state).toBe("ready");
  });

  it.each(["python", "binary"] as const)("ends %s down after five real handshake failures without unlimited retries", async (mode) => {
    spawnMock.mockImplementation(() => childProcess());
    const sidecar = supervisor(mode);
    sidecar.start();
    await vi.runAllTimersAsync();

    expect(spawnMock).toHaveBeenCalledTimes(5);
    expect(sidecar.state).toBe("down");
    expect(sidecar.status.reason).toContain("fallo 5 veces");
    expect(sidecar.status.reason).toContain("Timeout de handshake");
  });
});
