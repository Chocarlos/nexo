import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { BrandMark } from "./icons";

afterEach(cleanup);

describe("BrandMark", () => {
  it("consume el SVG canonico como imagen, sin geometria inline duplicada", () => {
    const { container } = render(<BrandMark alt="Marca Nexo" width={40} height={40} />);
    const image = screen.getByRole("img", { name: "Marca Nexo" });
    expect(image.getAttribute("src")).toMatch(/(?:nexo-mark\.svg|^data:image\/svg\+xml,)/u);
    expect(container.querySelector("svg")).toBeNull();
  });
});
