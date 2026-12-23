export interface MemoryPatternSnapshot {
  title: string;
  detail: string;
  confidence?: number;
  observations?: number;
  /** Solo reparaciones: si los tests pasaron tras el cambio. */
  testsPassed?: boolean;
}

export interface MemorySnapshot {
  operational?: { repairs?: MemoryPatternSnapshot[]; failures?: MemoryPatternSnapshot[]; preferences?: MemoryPatternSnapshot[] };
  risk?: Array<{ module: string; score: number }>;
  dream?: { due: boolean; lastDreamAt: string | null; secondsUntilDue: number | null; turnsUntilDue?: number | null };
  index?: { fileCount: number; chunkCount: number; updatedAt: string | null; semanticSearch: boolean; truncated?: boolean };
  /** true: viene del runtime; una lista vacia significa «sin registros», no «no disponible». */
  loaded?: boolean;
}
