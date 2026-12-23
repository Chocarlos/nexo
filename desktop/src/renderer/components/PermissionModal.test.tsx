import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { PermissionModal } from "./PermissionModal";
import "../i18n";

describe("PermissionModal", () => {
  beforeEach(() => {
    useNexoStore.setState({
      activeConversationId: "conv-1",
      permissionWarning: null,
      permissionDecisionMode: null,
      conversationsById: {
        "conv-1": {
          summary: {
            conversation_id: "conv-1",
            title: "Test",
            project_id: null,
            primary_working_directory: null,
            permission_mode: "ask",
            reasoning_effort: "medium",
            model_target_id: "auto",
            runtime_status: "idle",
            queued_position: null,
            created_at: "",
            updated_at: "",
            archived_at: null,
          },
          messages: [],
          historyHydrated: true,
          turnInFlight: false,
          sendPending: false,
          activeTurnId: null,
          pendingApproval: null,
          statusSnapshot: null,
          attachments: {},
          attachmentOrder: [],
          attachmentOperations: {},
          models: [],
          commands: [],
          model: null,
          effort: null,
          scope: null,
          permissionMode: "ask",
          permissionWarning: null,
          permissionDecisionMode: null,
          searchSuggestions: [],
          authorizedPaths: [],
          activeFile: null,
          activities: [],
        },
      },
    });
  });

  afterEach(() => {
    delete (window as unknown as { nexo?: NexoBridgeApi }).nexo;
  });

  it("no renderiza nada cuando no hay advertencia ni decision pendiente", () => {
    const { container } = render(<PermissionModal />);
    expect(container.firstChild).toBeNull();
  });

  it("muestra el modal de activar automatico y cancela correctamente", () => {
    useNexoStore.setState({
      permissionWarning: {
        mode: "automatic",
        warning: "El modo automatico ejecutara acciones sin pedir confirmacion.",
      },
    });
    render(<PermissionModal />);
    expect(screen.getByRole("alertdialog")).toBeTruthy();
    expect(screen.getByText("Activar Automático")).toBeTruthy();
    expect(screen.getByText(/El modo automatico ejecutara acciones/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(useNexoStore.getState().permissionWarning).toBeNull();
  });

  it("cierra el modal y envia confirmacion al pulsar Entiendo y activar", () => {
    const setPermission = vi.fn();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setPermission };

    useNexoStore.setState({
      permissionWarning: {
        mode: "automatic",
        warning: "Atencion con el modo automatico.",
      },
    });
    render(<PermissionModal />);

    fireEvent.click(screen.getByRole("button", { name: "Entiendo y activar" }));
    expect(setPermission).toHaveBeenCalledWith("conv-1", "automatic", true);
    // Debe cerrarse optimisticamente
    expect(useNexoStore.getState().permissionWarning).toBeNull();
  });

  it("muestra el modal de reduccion de permisos y maneja siguiente turno", () => {
    const setPermission = vi.fn();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setPermission };

    // Simula conversación con permissionDecisionMode
    useNexoStore.setState((state) => ({
      ...state,
      permissionDecisionMode: "ask",
      conversationsById: {
        ...state.conversationsById,
        "conv-1": {
          ...state.conversationsById["conv-1"],
          permissionDecisionMode: "ask",
        },
      },
    }));

    render(<PermissionModal />);
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getByText("Reducir permisos durante el turno")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Siguiente turno" }));
    expect(setPermission).toHaveBeenCalledWith("conv-1", "ask", false, "next_turn");
    expect(useNexoStore.getState().permissionDecisionMode).toBeNull();
  });

  it("Escape no decide la reduccion por la persona y el modo sale traducido", () => {
    const setPermission = vi.fn();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setPermission };
    useNexoStore.setState((state) => ({
      ...state,
      permissionDecisionMode: "ask",
      conversationsById: { ...state.conversationsById, "conv-1": { ...state.conversationsById["conv-1"], permissionDecisionMode: "ask" } },
    }));
    render(<PermissionModal />);
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("aplicar Preguntar antes");
    expect(screen.queryByRole("button", { name: "Cerrar" })).toBeNull();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(setPermission).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(useNexoStore.getState().conversationsById["conv-1"].permissionDecisionMode).toBe("ask");
  });

  it("Escape en el aviso de Automatico cancela sin activar", () => {
    const setPermission = vi.fn();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setPermission };
    useNexoStore.setState({ permissionWarning: { mode: "automatic", warning: "Aviso real" } });
    render(<PermissionModal />);
    // Foco inicial en Cancelar: Enter no activa Automatico por accidente.
    expect(document.activeElement?.textContent).toBe("Cancelar");
    fireEvent.keyDown(screen.getByRole("alertdialog"), { key: "Escape" });
    expect(setPermission).not.toHaveBeenCalled();
    expect(useNexoStore.getState().permissionWarning).toBeNull();
  });

  it("maneja detener ahora en la reduccion de permisos", () => {
    const setPermission = vi.fn();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setPermission };

    useNexoStore.setState((state) => ({
      ...state,
      permissionDecisionMode: "ask",
      conversationsById: {
        ...state.conversationsById,
        "conv-1": {
          ...state.conversationsById["conv-1"],
          permissionDecisionMode: "ask",
        },
      },
    }));

    render(<PermissionModal />);
    fireEvent.click(screen.getByRole("button", { name: "Detener ahora" }));
    expect(setPermission).toHaveBeenCalledWith("conv-1", "ask", false, "interrupt_now");
    expect(useNexoStore.getState().permissionDecisionMode).toBeNull();
  });
});


describe("permission_degraded", () => {
  it("solo permite reconocer el degradado, sin volver a activar Automatico", () => {
    const originalActions = { confirmAutomatic: useNexoStore.getState().confirmAutomatic, dismissPermissionWarning: useNexoStore.getState().dismissPermissionWarning };
    const confirmAutomatic = vi.fn();
    const dismissPermissionWarning = vi.fn();
    useNexoStore.setState({ permissionWarning: { mode: "ask", warning: "scope.json ausente" }, permissionDecisionMode: null, confirmAutomatic, dismissPermissionWarning });
    render(<PermissionModal />);
    expect(screen.getByRole("alert").textContent).toBe("scope.json ausente");
    expect(screen.queryByRole("button", { name: /activar/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Entendido" }));
    expect(dismissPermissionWarning).toHaveBeenCalledOnce();
    expect(confirmAutomatic).not.toHaveBeenCalled();
    useNexoStore.setState({ ...originalActions, permissionWarning: null });
  });
});
