// Logica de decision compartida por la aprobacion en linea (InlineApproval) y el
// modal de envio a la nube (ApprovalModal): identidad de la decision, deteccion
// de aprobaciones cloud y validacion del token de confirmacion estricta.
// Un unico sitio para estas reglas evita que las dos superficies diverjan.
import { useEffect, useState } from "react";
import { matchesStrictToken } from "../../shared/protocol";

/** Identidad wire de una decision: exactamente turn_id + job_id (job_id "" si no hay). */
export interface ApprovalDecisionIdentity {
  readonly turnId: string;
  readonly jobId: string;
}

export function sameApprovalIdentity(left: ApprovalDecisionIdentity, right: ApprovalDecisionIdentity): boolean {
  return left.turnId === right.turnId && left.jobId === right.jobId;
}

/** Clave estable de una aprobacion concreta dentro de una conversacion. */
export function approvalKey(conversationId: string, identity: ApprovalDecisionIdentity): string {
  return `${conversationId}\u0000${identity.turnId}\u0000${identity.jobId}`;
}

/**
 * Complemento exacto de lo que va al modal: solo un kind local valido (patch/action/plan)
 * SIN el shape legado `cloud_kind` se decide en linea. Cualquier otra cosa (cloud o kind
 * desconocido) va al modal, que la muestra fail-closed; asi ninguna aprobacion queda
 * invisible y sin forma de rechazarla.
 */
export function isInlineApprovalEvent(event: unknown): boolean {
  if (typeof event !== "object" || event === null) return false;
  const record = event as Record<string, unknown>;
  return (record.kind === "patch" || record.kind === "action" || record.kind === "plan")
    && !Object.prototype.hasOwnProperty.call(record, "cloud_kind");
}

/**
 * Estado del campo de confirmacion estricta. Se reinicia cuando cambia la instancia
 * de la aprobacion (resetKey), de modo que un token tecleado nunca se hereda a otra.
 * Nexo no rellena el campo: el usuario debe reteclear el token exacto.
 */
export function useStrictToken(options: { readonly strict: boolean; readonly token: string; readonly resetKey: string }): {
  readonly typed: string;
  readonly setTyped: (value: string) => void;
  readonly matches: boolean;
} {
  const { strict, token, resetKey } = options;
  const [typed, setTyped] = useState("");
  useEffect(() => {
    setTyped("");
  }, [resetKey, token]);
  return { typed, setTyped, matches: strict ? matchesStrictToken(typed, token) : true };
}
