import { isProjectCloudPolicy, type ProjectCloudPolicy } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";

export async function requestCloudPolicy(conversationId: string, kind: "cloud.policy.get" | "cloud.policy.set", args: Record<string, unknown>, signal: AbortSignal): Promise<ProjectCloudPolicy> {
  const bridge = getBridge();
  if (!bridge?.requestCloudPolicy) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestCloudPolicy!(conversationId, kind, args, id); },
    (event) => event.type === "cloud.policy.changed" ? { ...event.policy } : undefined,
    { signal, requestId: `desktop-cloud-policy-${globalThis.crypto.randomUUID()}` },
  );
  if (!isProjectCloudPolicy(result) || Boolean(result.confirmation) !== (args.prepare === true) || (args.project_id !== undefined && result.project_id !== args.project_id)) throw new Error("invalid-cloud-policy");
  return result;
}
