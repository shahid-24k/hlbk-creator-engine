const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");
const TOKEN_KEY = "hlbk_api_token";

export function getStoredApiToken(): string {
  try {
    return localStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setStoredApiToken(token: string): void {
  try {
    if (token.trim()) {
      localStorage.setItem(TOKEN_KEY, token.trim());
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export function resolveMediaUrl(path: string): string {
  if (!path) return "";
  if (path.startsWith("http://") || path.startsWith("https://")) return path;
  return `${API_BASE}${path}`;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const token = getStoredApiToken();
  const headers = new Headers(options?.headers || {});
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (!res.ok) {
    const text = await res.text();
    const err: any = new Error(text || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export const api = {
  getOverview: () => request<any>("/api/overview"),
  getHealth: () => request<any>("/api/health"),
  getStreams: () => request<any[]>("/api/streams"),
  getHighlights: () => request<any[]>("/api/highlights"),
  getClips: () => request<any[]>("/api/clips"),
  getPublishJobs: () => request<any[]>("/api/publish-jobs"),
  getJobs: () => request<any[]>("/api/jobs"),
  getStreamingStatus: () => request<any>("/api/streaming/status"),
  getLogs: (level?: string) => request<any[]>(level ? `/api/logs?level=${level}` : "/api/logs"),

  ingestStream: (payload: { title: string; game_title: string; source_path: string }) =>
    request<any>("/api/streams/ingest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  uploadStream: (formData: FormData) =>
    request<any>("/api/streams/upload", { method: "POST", body: formData }),

  approveClip: (clipId: number) =>
    request<any>(`/api/clips/${clipId}/approve?auto_publish=true`, { method: "POST" }),

  rejectClip: (clipId: number) =>
    request<any>(`/api/clips/${clipId}/reject`, { method: "POST" }),

  retryJob: (jobId: number) =>
    request<any>(`/api/jobs/${jobId}/retry`, { method: "POST" }),

  resolvePublishJob: (
    publishJobId: number,
    payload: { resolution: "mark_published" | "retry_publish" | "dismiss"; external_url?: string; external_video_id?: string },
  ) =>
    request<any>(`/api/publish-jobs/${publishJobId}/resolve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  workerTick: () =>
    request<any>("/api/worker/tick", { method: "POST" }),

  updateSettings: (payload: {
    publishing_mode?: string;
    auto_render?: boolean;
    auto_compilation?: boolean;
    auto_title_enabled?: boolean;
    live_title_template?: string;
    live_description_template?: string;
  }) =>
    request<any>("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  cleanupStorage: () =>
    request<any>("/api/storage/cleanup", { method: "POST" }),

  obsStart: () => request<any>("/api/streaming/obs/start", { method: "POST" }),
  obsStop: () => request<any>("/api/streaming/obs/stop", { method: "POST" }),
  configureRestream: (restream_key: string, apply_to_obs = true) =>
    request<any>("/api/streaming/restream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ restream_key, apply_to_obs }),
    }),
  setupYouTubeDual: (title = "HLBK_24K Live Gameplay") =>
    request<any>(`/api/streaming/youtube/setup-dual?title=${encodeURIComponent(title)}`, {
      method: "POST",
    }),
  syncTwitchVods: (limit = 3) =>
    request<any>(`/api/twitch/sync-vods?limit=${limit}`, { method: "POST" }),
  configureDestination: (destId: string, payload: { stream_key?: string; enabled?: boolean }) =>
    request<any>(`/api/streaming/destinations/${destId}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  getSetupStatus: () => request<any>("/api/setup/status"),
  runSafeE2ETest: () => request<any>("/api/system/run-safe-e2e-test", { method: "POST" }),
};
