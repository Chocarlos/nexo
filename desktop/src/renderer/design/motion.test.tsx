import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { DURATION, EASE_OUT, MotionBox, MotionProvider, Presence, motionRuntime } from "./motion";

const theme = readFileSync(resolve(process.cwd(), "src/renderer/design/theme.css"), "utf8");
const token = (name: string): string => theme.match(new RegExp(`--${name}:\\s*([^;]+);`))?.[1].trim() ?? "";

afterEach(() => {
  cleanup();
  motionRuntime.enabled = false;
});

describe("sistema de movimiento", () => {
  it("usa las mismas duraciones y curva que los tokens CSS", () => {
    expect(token("dur-1")).toBe(`${Math.round(DURATION.fast * 1000)}ms`);
    expect(token("dur-2")).toBe(`${Math.round(DURATION.base * 1000)}ms`);
    expect(token("dur-3")).toBe(`${Math.round(DURATION.slow * 1000)}ms`);
    expect(token("ease-out")).toBe(`cubic-bezier(${EASE_OUT.join(", ")})`);
  });

  it("en tests unitarios pinta elementos planos y el DOM cambia de forma sincrona", () => {
    const view = render(<Presence>{<MotionBox key="a" as="aside" preset="dockLeft" aria-label="panel">x</MotionBox>}</Presence>);
    expect(screen.getByRole("complementary", { name: "panel" }).getAttribute("style")).toBeNull();
    view.rerender(<Presence>{null}</Presence>);
    expect(screen.queryByRole("complementary", { name: "panel" })).toBeNull();
  });

  it("con motion activo, la salida espera a su animacion y luego desmonta", async () => {
    motionRuntime.enabled = true;
    const Tree = ({ open }: { open: boolean }) => (
      <MotionProvider>
        <Presence>{open ? <MotionBox key="t" preset="toast" role="status">aviso</MotionBox> : null}</Presence>
      </MotionProvider>
    );
    const view = render(<Tree open />);
    expect(screen.getByRole("status").textContent).toBe("aviso");
    view.rerender(<Tree open={false} />);
    // Sigue montado mientras sale…
    expect(screen.queryByRole("status")).not.toBeNull();
    // …y desaparece al terminar la salida.
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull(), { timeout: 2000 });
  });
});
