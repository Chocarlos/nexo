import "../i18n";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ComposerView, type ComposerViewProps } from "./Composer";
import { useComposerBus } from "./composerBus";

const props = (draftScope: string): ComposerViewProps => ({ draftScope, busy: false, turnInFlight: false,
  attachments: [], commands: [], effort: "none", onSend: vi.fn(), onCancel: vi.fn(),
  onPickAttachments: vi.fn(), onRemoveAttachment: vi.fn(), onEffortChange: vi.fn(),
});
beforeEach(() => useComposerBus.setState({ request: null, drafts: {} }));
afterEach(() => cleanup());

describe("borradores de contexto por conversacion/proyecto", () => {
  it("conserva el borrador propio y no lo presenta en otro proyecto", () => {
    const { rerender, unmount } = render(<ComposerView {...props("a")} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "borrador privado A" } });
    rerender(<ComposerView {...props("b")} />);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    rerender(<ComposerView {...props("a")} />);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("borrador privado A");
    unmount();
    render(<ComposerView {...props("a")} />);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("borrador privado A");
  });
  it("descarta insercion destinada a otro scope sin enviar ni reemplazar el borrador", () => {
    const own = props("b");
    render(<ComposerView {...own} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "borrador B" } });
    act(() => useComposerBus.getState().insert("contenido A", "a"));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("borrador B");
    expect(own.onSend).not.toHaveBeenCalled();
    expect(useComposerBus.getState().request).toBeNull();
  });
  it("inserta contenido real como borrador revisable sin enviarlo", () => {
    const own = props("a");
    render(<ComposerView {...own} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "revisa" } });
    act(() => useComposerBus.getState().insert("contenido del archivo", "a"));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("revisa contenido del archivo");
    expect(own.onSend).not.toHaveBeenCalled();
  });
});
