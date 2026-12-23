import { describe, expect, it } from "vitest";

import { bridgeArgsForBinary, bridgeArgsForPython } from "./spawnConfig";

describe("bridge spawn config", () => {
  it("builds dev python args without treating the technical cwd as a project", () => {
    expect(bridgeArgsForPython(null, "C:\\AppData\\Nexo", "desktop-default")).toEqual([
      "-m",
      "nexo.cli",
      "bridge",
      "--data-root",
      "C:\\AppData\\Nexo",
      "--conversation-id",
      "desktop-default",
    ]);
  });

  it("adds a working directory without opening it as a project", () => {
    expect(bridgeArgsForPython("C:\\repo with spaces", "C:\\AppData\\Nexo", "desktop-default")).toEqual([
      "-m",
      "nexo.cli",
      "bridge",
      "--data-root",
      "C:\\AppData\\Nexo",
      "--conversation-id",
      "desktop-default",
      "--working-directory",
      "C:\\repo with spaces",
    ]);
  });

  it("builds packaged args with explicit conversation storage", () => {
    expect(bridgeArgsForBinary(null, "C:\\AppData\\Nexo", "desktop-default")).toEqual([
      "--data-root",
      "C:\\AppData\\Nexo",
      "--conversation-id",
      "desktop-default",
    ]);
  });
});
