export function bridgeArgsForPython(
  workingDirectory: string | null,
  dataRoot: string,
  conversationId: string,
): string[] {
  return ["-m", "nexo.cli", "bridge", ...conversationArgs(workingDirectory, dataRoot, conversationId)];
}

export function bridgeArgsForBinary(
  workingDirectory: string | null,
  dataRoot: string,
  conversationId: string,
): string[] {
  return conversationArgs(workingDirectory, dataRoot, conversationId);
}

function conversationArgs(workingDirectory: string | null, dataRoot: string, conversationId: string): string[] {
  const args = ["--data-root", dataRoot, "--conversation-id", conversationId];
  if (workingDirectory) {
    args.push("--working-directory", workingDirectory);
  }
  return args;
}
