export type PlatformCategory = "auth" | "code" | "system" | "ok";

export interface PlatformStatus {
  platform: string;
  title: string;
  slug: string;
  status: string;
  category?: PlatformCategory;
  needsAttention: boolean;
  actionRequired: string;
  errorMessage?: string;
  reasoningEffort?: string;
  attemptsCount?: number;
  passedTestCases?: number | null;
  totalTestCases?: number | null;
}

export interface WorkerStatus {
  date?: string;
  targetIst?: string;
  status: string;
  dryRun?: boolean | null;
  elapsedMs?: number | null;
  httpStatus?: number;
  finishedAt?: string;
  triggeredAt?: string;
  error?: string;
  detail?: string;
  platforms?: PlatformStatus[];
  authAlerts?: PlatformStatus[];
  codeFailures?: PlatformStatus[];
  alerts?: PlatformStatus[];
}

export type TokenState = "valid" | "expired" | "missing" | "error" | "unchecked";

export interface PlatformTokenHealth {
  platform: string;
  state: TokenState;
  http_status?: number | null;
}

export interface TokenHealth {
  checked_at: string | null;
  platforms: Record<string, PlatformTokenHealth>;
  expired: string[];
  missing: string[];
}

export interface WorkerEvents {
  date: string;
  today: WorkerStatus;
  latestRun: WorkerStatus | null;
  tokenHealth: TokenHealth | null;
  updatedAt: string;
  revision: string;
}

export interface AppSettings {
  workerUrl: string;
  renderUrl: string;
  agentSecret: string;
}

export interface AppReleaseInfo {
  tagName: string;
  versionName: string;
  releaseTitle: string;
  releaseNotes: string;
  publishedAt: string;
  apkDownloadUrl: string;
  apkSizeBytes: number | null;
  releasePageUrl: string;
  isNewer: boolean;
}
