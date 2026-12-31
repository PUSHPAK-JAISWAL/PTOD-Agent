export interface PlatformStatus {
  platform: string;
  title: string;
  slug: string;
  status: string;
  needsAttention: boolean;
  actionRequired: string;
}

export interface WorkerStatus {
  date?: string;
  targetIst?: string;
  status: string;
  dryRun?: boolean | null;
  elapsedMs?: number | null;
  httpStatus?: number;
  finishedAt?: string;
  error?: string;
  detail?: string;
  platforms?: PlatformStatus[];
  alerts?: PlatformStatus[];
}

export interface AppSettings {
  workerUrl: string;
  renderUrl: string;
  agentSecret: string;
}
