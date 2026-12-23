import { describe, expect, it } from "vitest";

import type { BridgeEvent } from "../shared/protocol";
import { Sidecar, type SidecarStatus, redactSensitiveLogText } from "./sidecar";

const spawnConfig = {
  mode: "python" as const,
  command: "",
  args: [],
  cwd: process.cwd(),
  env: {},
};

describe("sidecar diagnostics", () => {
  it("redacts supervisor log messages before emitting them", () => {
    const rendered = redactSensitiveLogText("stderr api_key=sk-12345678901234567890 token=supersecret");
    expect(rendered).toContain("api_key=[REDACTED]");
    expect(rendered).toContain("token=[REDACTED]");
    expect(rendered).not.toContain("sk-12345678901234567890");
    expect(rendered).not.toContain("supersecret");
  });

  it("emits redacted log events and a real down reason for launch errors", () => {
    const events: BridgeEvent[] = [];
    const states: SidecarStatus[] = [];
    const sidecar = new Sidecar(
      {
        ...spawnConfig,
        error: "python missing with api_key=sk-12345678901234567890",
      },
      () => undefined,
    );

    sidecar.on("event", (event) => events.push(event));
    sidecar.on("state", (_state, status) => states.push(status));
    sidecar.start();

    expect(sidecar.status.state).toBe("down");
    expect(sidecar.status.reason).toContain("python missing");
    expect(sidecar.status.reason).toContain("api_key=[REDACTED]");
    expect(sidecar.status.reason).not.toContain("sk-12345678901234567890");
    expect(states.at(-1)).toEqual(sidecar.status);

    const log = events.find((event): event is Extract<BridgeEvent, { type: "log" }> => event.type === "log");
    expect(log?.level).toBe("error");
    expect(log?.message).toContain("api_key=[REDACTED]");
    expect(log?.message).not.toContain("sk-12345678901234567890");
    expect(sidecar.recentLogEvents.at(-1)?.message).toBe(log?.message);
  });
});
