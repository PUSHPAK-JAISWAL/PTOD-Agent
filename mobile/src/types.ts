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
  error?: string;
  detail?: string;
  platforms?: PlatformStatus[];
  authAlerts?: PlatformStatus[];
  codeFailures?: PlatformStatus[];
  alerts?: PlatformStatus[];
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
