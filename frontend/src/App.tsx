import { useEffect, useState } from "react";
import {
  Activity,
  CheckCircle2,
  Clapperboard,
  Cpu,
  Film,
  HardDrive,
  Play,
  Radio,
  RefreshCw,
  Settings,
  ShieldCheck,
  Sparkles,
  Terminal,
  UploadCloud,
  XCircle,
  Youtube,
  Twitch,
} from "lucide-react";
import { api, getStoredApiToken, resolveMediaUrl, setStoredApiToken } from "./api";

type Tab = "overview" | "setup" | "streams" | "clips" | "publishing" | "streaming" | "system";

export default function App() {
  const [tab, setTab] = useState<Tab>("overview");
  const [overview, setOverview] = useState<any>(null);
  const [setupStatus, setSetupStatus] = useState<any>(null);
  const [safeTestResult, setSafeTestResult] = useState<any>(null);
  const [health, setHealth] = useState<any>(null);
  const [streams, setStreams] = useState<any[]>([]);
  const [highlights, setHighlights] = useState<any[]>([]);
  const [clips, setClips] = useState<any[]>([]);
  const [publishJobs, setPublishJobs] = useState<any[]>([]);
  const [jobs, setJobs] = useState<any[]>([]);
  const [streaming, setStreaming] = useState<any>(null);
  const [logs, setLogs] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Ingest form state
  const [uploadTitle, setUploadTitle] = useState("");
  const [uploadGame, setUploadGame] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [busyMsg, setBusyMsg] = useState<string | null>(null);
  const [streamKeyDrafts, setStreamKeyDrafts] = useState<Record<string, string>>({});
  const [restreamDraft, setRestreamDraft] = useState("");
  const [liveTitleDraft, setLiveTitleDraft] = useState<string | null>(null);
  const [liveDescDraft, setLiveDescDraft] = useState<string | null>(null);
  const [authRequired, setAuthRequired] = useState(false);
  const [tokenInput, setTokenInput] = useState("");

  const loadAll = async () => {
    try {
      setError(null);
      const [ov, hlth, st, hi, cl, pj, jb, sm, lg, su] = await Promise.all([
        api.getOverview(),
        api.getHealth(),
        api.getStreams(),
        api.getHighlights(),
        api.getClips(),
        api.getPublishJobs(),
        api.getJobs(),
        api.getStreamingStatus(),
        api.getLogs(),
        api.getSetupStatus(),
      ]);
      setOverview(ov);
      setHealth(hlth);
      setStreams(st);
      setHighlights(hi);
      setClips(cl);
      setPublishJobs(pj);
      setJobs(jb);
      setStreaming(sm);
      setLogs(lg);
      setSetupStatus(su);
      setAuthRequired(false);
    } catch (e: any) {
      if (e?.status === 401) {
        setAuthRequired(true);
      }
      setError(e.message || "Failed to connect to HLBK Creator Engine API");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
    const timer = setInterval(loadAll, 8000);
    return () => clearInterval(timer);
  }, []);

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!uploadFile) return;
    setBusyMsg("Uploading gameplay and queueing highlight analysis...");
    try {
      const fd = new FormData();
      fd.append("file", uploadFile);
      fd.append("title", uploadTitle || uploadFile.name);
      fd.append("game_title", uploadGame || "Any Game");
      await api.uploadStream(fd);
      setUploadTitle("");
      setUploadGame("");
      setUploadFile(null);
      await loadAll();
    } finally {
      setBusyMsg(null);
    }
  };

  const togglePubMode = async () => {
    if (!overview) return;
    const next = overview.runtime.publishing_mode === "autonomous" ? "approval" : "autonomous";
    await api.updateSettings({ publishing_mode: next });
    await loadAll();
  };

  const navItems: { id: Tab; label: string; icon: any }[] = [
    { id: "overview", label: "Overview", icon: Activity },
    { id: "setup", label: "Setup Wizard", icon: ShieldCheck },
    { id: "streams", label: "Streams & Highlights", icon: Sparkles },
    { id: "clips", label: "Clips & Shorts", icon: Clapperboard },
    { id: "publishing", label: "Publishing & Queue", icon: UploadCloud },
    { id: "streaming", label: "OBS & Multistream", icon: Radio },
    { id: "system", label: "System & Logs", icon: Terminal },
  ];

  return (
    <div className="min-h-screen bg-[#0a0b0f] text-slate-100 flex flex-col">
      {/* Header */}
      <header className="border-b border-white/10 bg-[#0d0f15]/90 backdrop-blur sticky top-0 z-30">
        <div className="max-w-7xl mx-auto px-5 py-3.5 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-lg bg-gradient-to-br from-violet-600 to-fuchsia-600 flex items-center justify-center font-bold tracking-tight text-white shadow-lg shadow-violet-600/20">
              H
            </div>
            <div>
              <div className="flex items-center gap-2.5">
                <h1 className="text-base font-semibold tracking-wide text-white">
                  HLBK CREATOR ENGINE
                </h1>
                <span className="text-[11px] px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-300 border border-violet-500/30 font-medium">
                  Twitch: hlbk_24k
                </span>
                {overview?.config?.dev_safe_mode && (
                  <span className="text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/30 font-medium">
                    DEV SAFE MODE
                  </span>
                )}
              </div>
              <p className="text-xs text-slate-400">Stream. Detect. Create. Publish.</p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              onClick={async () => {
                setBusyMsg("Running worker tick...");
                await api.workerTick();
                await loadAll();
                setBusyMsg(null);
              }}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-white/5 hover:bg-white/10 border border-white/10 flex items-center gap-1.5 transition"
            >
              <Play className="w-3.5 h-3.5 text-violet-400" />
              Run Worker Tick
            </button>
            <button
              onClick={loadAll}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-white/5 hover:bg-white/10 border border-white/10 flex items-center gap-1.5 transition"
            >
              <RefreshCw className="w-3.5 h-3.5 text-slate-300" />
              Refresh
            </button>
          </div>
        </div>

        {/* Navigation */}
        <div className="max-w-7xl mx-auto px-5 flex gap-1 overflow-x-auto">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                onClick={() => setTab(item.id)}
                className={`px-3.5 py-2.5 text-xs font-medium flex items-center gap-2 border-b-2 transition whitespace-nowrap ${
                  active
                    ? "border-violet-500 text-white"
                    : "border-transparent text-slate-400 hover:text-slate-200"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {item.label}
              </button>
            );
          })}
        </div>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-5 py-6 space-y-6">
        {authRequired && (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              setStoredApiToken(tokenInput);
              setTokenInput("");
              await loadAll();
            }}
            className="glass-panel rounded-xl p-5 border border-violet-500/40 flex flex-wrap items-center gap-3"
          >
            <div className="flex-1 min-w-[240px]">
              <div className="text-sm font-semibold text-white">API Authentication Required</div>
              <div className="text-xs text-slate-400">
                Enter your runtime <code className="text-violet-300">API_AUTH_TOKEN</code> (stored only in your browser session).
              </div>
            </div>
            <input
              type="password"
              autoComplete="off"
              placeholder="Paste API_AUTH_TOKEN"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              className="bg-black/50 border border-white/15 rounded-lg px-3 py-1.5 text-xs text-white min-w-[240px]"
            />
            <button
              type="submit"
              disabled={!tokenInput.trim()}
              className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
            >
              Unlock Dashboard
            </button>
            {getStoredApiToken() && (
              <button
                type="button"
                onClick={() => { setStoredApiToken(""); setTokenInput(""); }}
                className="px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 text-xs text-slate-300"
              >
                Clear
              </button>
            )}
          </form>
        )}
        {error && (
          <div className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">
            {error}
          </div>
        )}
        {busyMsg && (
          <div className="p-3.5 rounded-xl bg-violet-500/10 border border-violet-500/30 text-violet-200 text-xs">
            {busyMsg}
          </div>
        )}
        {overview && overview.kpis.queued_jobs > 0 && (
          <div className="p-3.5 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-emerald-200 text-xs flex items-center justify-between">
            <span>
              Autonomous Cloud Pipeline Active: <strong>{overview.kpis.queued_jobs}</strong> job(s) queued or processing in the cloud.
            </span>
            <button
              onClick={() => setTab("publishing")}
              className="px-2.5 py-1 rounded bg-emerald-500/20 hover:bg-emerald-500/30 text-emerald-200 font-medium transition"
            >
              View Queue
            </button>
          </div>
        )}

        {loading && !overview ? (
          <div className="text-sm text-slate-400 py-12 text-center">Loading HLBK Creator Engine...</div>
        ) : (
          <>
            {tab === "overview" && overview && (
              <div className="space-y-6">
                {/* KPI Cards */}
                <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
                  {[
                    { label: "Streams / VODs", value: overview.kpis.streams, icon: Film },
                    { label: "Highlights", value: overview.kpis.highlights, icon: Sparkles },
                    { label: "Generated Clips", value: overview.kpis.clips, icon: Clapperboard },
                    { label: "Published Shorts", value: overview.kpis.published_shorts, icon: Youtube },
                    { label: "Queued Jobs", value: overview.kpis.queued_jobs, icon: Cpu },
                    { label: "Storage Used", value: `${overview.storage.total_mb} MB`, icon: HardDrive },
                  ].map((kpi) => {
                    const Icon = kpi.icon;
                    return (
                      <div key={kpi.label} className="glass-panel rounded-xl p-4">
                        <div className="flex items-center justify-between text-slate-400 text-xs mb-2">
                          <span>{kpi.label}</span>
                          <Icon className="w-4 h-4 text-violet-400" />
                        </div>
                        <div className="text-2xl font-semibold text-white">{kpi.value}</div>
                      </div>
                    );
                  })}
                </div>

                {/* Connections + Automation Controls */}
                <div className="grid md:grid-cols-3 gap-4">
                  {/* Twitch Status */}
                  {/* Live Broadcast Status Matrix: Twitch + YouTube 16:9 + YouTube 9:16 + Restream */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:col-span-2">
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Twitch (hlbk_24k • 16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.twitch?.is_live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.twitch?.is_live ? "LIVE" : "Offline"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Horizontal (16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.horizontal?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.horizontal?.live ? "LIVE" : (streaming.youtube_live?.horizontal?.status || "Offline")}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Vertical (9:16 Shorts)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.vertical?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.vertical?.live
                        ? "LIVE (Paired)"
                        : streaming.youtube_live?.vertical?.encoder_configured
                        ? `Encoder Ready (${streaming.youtube_live?.vertical?.status || "paired"})`
                        : "Key Needed / Auto"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Restream Cloud Relay</div>
                    <div className={`text-sm font-semibold ${streaming.restream?.configured ? "text-emerald-300" : "text-amber-300"}`}>
                      {streaming.restream?.configured ? "Configured" : "Key Needed"}
                    </div>
                  </div>
                </div>

                {/* Cloud Restream.io Multistreaming (Zero Local FFmpeg Relay) */}
                <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                  <div className="flex justify-between items-center">
                    <div>
                      <h2 className="text-sm font-semibold">Cloud Multistream (Restream.io — Zero Local Relay)</h2>
                      <p className="text-xs text-slate-400">
                        OBS sends one stream to <code className="text-violet-300">rtmp://live.restream.io/live</code>; Restream distributes to Twitch (hlbk_24k) + YouTube Live in the cloud.
                      </p>
                    </div>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full ${streaming.restream?.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>
                      {streaming.restream?.configured ? `Configured (${streaming.restream.key_masked})` : "Key Needed"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="password"
                      autoComplete="off"
                      placeholder={streaming.restream?.configured ? "Paste new Restream key to update & apply to OBS" : "Paste your Restream.io Stream Key"}
                      value={restreamDraft}
                      onChange={(e) => setRestreamDraft(e.target.value)}
                      className="flex-1 min-w-[240px] bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                    />
                    <button
                      onClick={async () => {
                        const k = restreamDraft.trim();
                        if (!k) return;
                        setBusyMsg("Saving Restream key and updating OBS...");
                        try {
                          const res = await api.configureRestream(k, true);
                          setRestreamDraft("");
                          setBusyMsg(res.obs_applied ? "Restream key saved and applied to OBS Studio!" : "Restream key saved. Paste it in OBS Settings -> Stream -> Restream.io.");
                          await loadAll();
                        } finally {
                          setTimeout(() => setBusyMsg(null), 4000);
                        }
                      }}
                      disabled={!restreamDraft.trim()}
                      className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                    >
                      Save & Apply to OBS
                    </button>
                  </div>
                </div>

                <div className="glass-panel rounded-xl p-5 space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2 text-sm font-semibold">
                        <Twitch className="w-4 h-4 text-purple-400" />
                        Twitch Integration
                      </div>
                      <span
                        className={`text-[11px] px-2 py-0.5 rounded-full ${
                          overview.twitch.is_live
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-slate-700/60 text-slate-300"
                        }`}
                      >
                        {overview.twitch.is_live ? "LIVE" : overview.twitch.configured ? "CONNECTED" : "MOCK / UNCONFIGURED"}
                      </span>
                    </div>
                    <div className="text-xs text-slate-400 space-y-1">
                      <div>Channel: <span className="text-slate-200 font-medium">{overview.config.twitch_channel}</span></div>
                      <div>Link: <span className="text-violet-300">{overview.config.twitch_url}</span></div>
                      <div>Game: <span className="text-slate-200">{overview.twitch.game_name}</span></div>
                    </div>
                  </div>

                  {/* YouTube Status */}
                  {/* Live Broadcast Status Matrix: Twitch + YouTube 16:9 + YouTube 9:16 + Restream */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:col-span-2">
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Twitch (hlbk_24k • 16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.twitch?.is_live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.twitch?.is_live ? "LIVE" : "Offline"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Horizontal (16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.horizontal?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.horizontal?.live ? "LIVE" : (streaming.youtube_live?.horizontal?.status || "Offline")}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Vertical (9:16 Shorts)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.vertical?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.vertical?.live
                        ? "LIVE (Paired)"
                        : streaming.youtube_live?.vertical?.encoder_configured
                        ? `Encoder Ready (${streaming.youtube_live?.vertical?.status || "paired"})`
                        : "Key Needed / Auto"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Restream Cloud Relay</div>
                    <div className={`text-sm font-semibold ${streaming.restream?.configured ? "text-emerald-300" : "text-amber-300"}`}>
                      {streaming.restream?.configured ? "Configured" : "Key Needed"}
                    </div>
                  </div>
                </div>

                {/* Cloud Restream.io Multistreaming (Zero Local FFmpeg Relay) */}
                <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                  <div className="flex justify-between items-center">
                    <div>
                      <h2 className="text-sm font-semibold">Cloud Multistream (Restream.io — Zero Local Relay)</h2>
                      <p className="text-xs text-slate-400">
                        OBS sends one stream to <code className="text-violet-300">rtmp://live.restream.io/live</code>; Restream distributes to Twitch (hlbk_24k) + YouTube Live in the cloud.
                      </p>
                    </div>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full ${streaming.restream?.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>
                      {streaming.restream?.configured ? `Configured (${streaming.restream.key_masked})` : "Key Needed"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="password"
                      autoComplete="off"
                      placeholder={streaming.restream?.configured ? "Paste new Restream key to update & apply to OBS" : "Paste your Restream.io Stream Key"}
                      value={restreamDraft}
                      onChange={(e) => setRestreamDraft(e.target.value)}
                      className="flex-1 min-w-[240px] bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                    />
                    <button
                      onClick={async () => {
                        const k = restreamDraft.trim();
                        if (!k) return;
                        setBusyMsg("Saving Restream key and updating OBS...");
                        try {
                          const res = await api.configureRestream(k, true);
                          setRestreamDraft("");
                          setBusyMsg(res.obs_applied ? "Restream key saved and applied to OBS Studio!" : "Restream key saved. Paste it in OBS Settings -> Stream -> Restream.io.");
                          await loadAll();
                        } finally {
                          setTimeout(() => setBusyMsg(null), 4000);
                        }
                      }}
                      disabled={!restreamDraft.trim()}
                      className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                    >
                      Save & Apply to OBS
                    </button>
                  </div>
                </div>

                <div className="glass-panel rounded-xl p-5 space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2 text-sm font-semibold">
                        <Youtube className="w-4 h-4 text-rose-400" />
                        YouTube Data API v3
                      </div>
                      <span
                        className={`text-[11px] px-2 py-0.5 rounded-full ${
                          overview.youtube.configured
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-amber-500/20 text-amber-300"
                        }`}
                      >
                        {overview.youtube.configured ? "CONNECTED" : "SAFE / MOCK MODE"}
                      </span>
                    </div>
                    <div className="text-xs text-slate-400 space-y-1.5">
                      <div className="flex justify-between">
                        <span>Daily Quota Used</span>
                        <span className="text-slate-200">
                          {overview.youtube.quota.units_used} / {overview.youtube.quota.daily_limit}
                        </span>
                      </div>
                      <div className="w-full h-1.5 bg-white/10 rounded-full overflow-hidden">
                        <div
                          className="h-full bg-rose-500"
                          style={{
                            width: `${Math.min(
                              100,
                              (overview.youtube.quota.units_used / overview.youtube.quota.daily_limit) * 100
                            )}%`,
                          }}
                        />
                      </div>
                      <div>Mandatory CTA: <span className="text-slate-200">{overview.config.mandatory_short_cta}</span></div>
                    </div>
                  </div>

                  {/* Automation Controls */}
                  {/* Live Broadcast Status Matrix: Twitch + YouTube 16:9 + YouTube 9:16 + Restream */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:col-span-2">
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Twitch (hlbk_24k • 16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.twitch?.is_live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.twitch?.is_live ? "LIVE" : "Offline"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Horizontal (16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.horizontal?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.horizontal?.live ? "LIVE" : (streaming.youtube_live?.horizontal?.status || "Offline")}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Vertical (9:16 Shorts)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.vertical?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.vertical?.live
                        ? "LIVE (Paired)"
                        : streaming.youtube_live?.vertical?.encoder_configured
                        ? `Encoder Ready (${streaming.youtube_live?.vertical?.status || "paired"})`
                        : "Key Needed / Auto"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Restream Cloud Relay</div>
                    <div className={`text-sm font-semibold ${streaming.restream?.configured ? "text-emerald-300" : "text-amber-300"}`}>
                      {streaming.restream?.configured ? "Configured" : "Key Needed"}
                    </div>
                  </div>
                </div>

                {/* Cloud Restream.io Multistreaming (Zero Local FFmpeg Relay) */}
                <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                  <div className="flex justify-between items-center">
                    <div>
                      <h2 className="text-sm font-semibold">Cloud Multistream (Restream.io — Zero Local Relay)</h2>
                      <p className="text-xs text-slate-400">
                        OBS sends one stream to <code className="text-violet-300">rtmp://live.restream.io/live</code>; Restream distributes to Twitch (hlbk_24k) + YouTube Live in the cloud.
                      </p>
                    </div>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full ${streaming.restream?.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>
                      {streaming.restream?.configured ? `Configured (${streaming.restream.key_masked})` : "Key Needed"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="password"
                      autoComplete="off"
                      placeholder={streaming.restream?.configured ? "Paste new Restream key to update & apply to OBS" : "Paste your Restream.io Stream Key"}
                      value={restreamDraft}
                      onChange={(e) => setRestreamDraft(e.target.value)}
                      className="flex-1 min-w-[240px] bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                    />
                    <button
                      onClick={async () => {
                        const k = restreamDraft.trim();
                        if (!k) return;
                        setBusyMsg("Saving Restream key and updating OBS...");
                        try {
                          const res = await api.configureRestream(k, true);
                          setRestreamDraft("");
                          setBusyMsg(res.obs_applied ? "Restream key saved and applied to OBS Studio!" : "Restream key saved. Paste it in OBS Settings -> Stream -> Restream.io.");
                          await loadAll();
                        } finally {
                          setTimeout(() => setBusyMsg(null), 4000);
                        }
                      }}
                      disabled={!restreamDraft.trim()}
                      className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                    >
                      Save & Apply to OBS
                    </button>
                  </div>
                </div>

                <div className="glass-panel rounded-xl p-5 space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2 text-sm font-semibold">
                        <Settings className="w-4 h-4 text-violet-400" />
                        Automation Controls
                      </div>
                      <ShieldCheck className="w-4 h-4 text-emerald-400" />
                    </div>
                    <div className="space-y-2.5 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="text-slate-300">Publishing Mode</span>
                        <button
                          onClick={togglePubMode}
                          className={`px-2.5 py-1 rounded-md font-medium transition ${
                            overview.runtime.publishing_mode === "autonomous"
                              ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
                              : "bg-violet-500/20 text-violet-300 border border-violet-500/30"
                          }`}
                        >
                          {overview.runtime.publishing_mode.toUpperCase()}
                        </button>
                      </div>
                      <div className="flex items-center justify-between text-slate-400">
                        <span>Auto-Render Shorts</span>
                        <button
                          onClick={async () => {
                            await api.updateSettings({ auto_render: !overview.runtime.auto_render });
                            await loadAll();
                          }}
                          className={`px-2 py-0.5 rounded text-[11px] font-medium ${
                            overview.runtime.auto_render
                              ? "bg-emerald-500/20 text-emerald-300"
                              : "bg-slate-700/60 text-slate-300"
                          }`}
                        >
                          {overview.runtime.auto_render ? "Enabled" : "Disabled"}
                        </button>
                      </div>
                      <div className="flex items-center justify-between text-slate-400">
                        <span>Auto-Compilation (16:9)</span>
                        <button
                          onClick={async () => {
                            await api.updateSettings({ auto_compilation: !overview.runtime.auto_compilation });
                            await loadAll();
                          }}
                          className={`px-2 py-0.5 rounded text-[11px] font-medium ${
                            overview.runtime.auto_compilation
                              ? "bg-emerald-500/20 text-emerald-300"
                              : "bg-slate-700/60 text-slate-300"
                          }`}
                        >
                          {overview.runtime.auto_compilation ? "Enabled" : "Disabled"}
                        </button>
                      </div>
                      <div className="flex items-center justify-between text-slate-400">
                        <span>OBS WebSocket</span>
                        <span className="text-slate-200">{overview.obs.connected ? "Connected" : "Offline"}</span>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {tab === "setup" && setupStatus && (
              <div className="space-y-6">
                <div className="glass-panel rounded-xl p-5 flex flex-wrap items-center justify-between gap-4">
                  <div>
                    <h2 className="text-sm font-semibold text-white">First-Time Setup Wizard & Safe E2E Test</h2>
                    <p className="text-xs text-slate-400">
                      Connect Twitch (hlbk_24k), YouTube Data API v3, and OBS Studio, then validate the pipeline safely without publishing publicly.
                    </p>
                  </div>
                  <button
                    onClick={async () => {
                      setBusyMsg("Running Safe E2E Test (non-publishing)...");
                      try {
                        const res = await api.runSafeE2ETest();
                        setSafeTestResult(res);
                        await loadAll();
                      } finally {
                        setBusyMsg(null);
                      }
                    }}
                    className="px-4 py-2 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-xs font-medium transition"
                  >
                    Run Safe E2E Test
                  </button>
                </div>

                {safeTestResult && (
                  <div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-200 space-y-1">
                    <div className="font-semibold">Safe E2E Test Passed (Published Publicly: {String(safeTestResult.published_publicly)})</div>
                    <div>Highlights Detected: {safeTestResult.highlights_detected} • Rendered Short: {safeTestResult.rendered_duration_sec}s ({Math.round(safeTestResult.rendered_size_bytes / 1024)} KB) • Twitch CTA Verified: {String(safeTestResult.twitch_cta_present)}</div>
                  </div>
                )}

                <div className="grid md:grid-cols-2 gap-4">
                  {setupStatus.steps.map((step: any, idx: number) => (
                    <div key={step.id} className="glass-panel rounded-xl p-5 space-y-2.5">
                      <div className="flex items-center justify-between">
                        <span className="text-sm font-semibold text-white">
                          {idx + 1}. {step.title}
                        </span>
                        <span
                          className={`text-[11px] px-2 py-0.5 rounded-full ${
                            step.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"
                          }`}
                        >
                          {step.configured ? "READY" : "ACTION NEEDED"}
                        </span>
                      </div>
                      <p className="text-xs text-slate-300">{step.detail}</p>
                      <div className="text-[11px] text-slate-400">
                        Required <code>.env</code> keys: <span className="font-mono text-violet-300">{step.required_env.join(", ")}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {tab === "streams" && (
              <div className="space-y-6">
                {/* Upload Form */}
                <form onSubmit={handleUpload} className="glass-panel rounded-xl p-5 space-y-4">
                  <h2 className="text-sm font-semibold text-white">Ingest Gameplay Recording (Any Game)</h2>
                  <div className="grid md:grid-cols-4 gap-3">
                    <input
                      type="text"
                      placeholder="Stream / Session Title"
                      value={uploadTitle}
                      onChange={(e) => setUploadTitle(e.target.value)}
                      className="bg-black/40 border border-white/10 rounded-lg px-3 py-2 text-xs text-white"
                    />
                    <input
                      type="text"
                      placeholder="Game Title (e.g. Elden Ring, Valorant, Any)"
                      value={uploadGame}
                      onChange={(e) => setUploadGame(e.target.value)}
                      className="bg-black/40 border border-white/10 rounded-lg px-3 py-2 text-xs text-white"
                    />
                    <input
                      type="file"
                      accept="video/*"
                      onChange={(e) => setUploadFile(e.target.files?.[0] || null)}
                      className="bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-slate-300"
                    />
                    <button
                      type="submit"
                      disabled={!uploadFile}
                      className="bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white rounded-lg px-4 py-2 text-xs font-medium transition"
                    >
                      Ingest & Detect Highlights
                    </button>
                  </div>
                </form>

                {/* Streams Table */}
                <div className="glass-panel rounded-xl p-5">
                  <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                    <h2 className="text-sm font-semibold">Recent Streams & Recordings</h2>
                    <button
                      onClick={async () => {
                        setBusyMsg("Queueing Twitch VOD sync for hlbk_24k...");
                        try {
                          await api.syncTwitchVods(3);
                          await loadAll();
                        } finally {
                          setBusyMsg(null);
                        }
                      }}
                      className="px-3 py-1.5 rounded-lg bg-purple-600/25 hover:bg-purple-600/35 border border-purple-500/30 text-purple-200 text-xs font-medium transition"
                    >
                      Sync Twitch VODs Now
                    </button>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs text-left">
                      <thead className="text-slate-400 border-b border-white/10">
                        <tr>
                          <th className="py-2">ID</th>
                          <th>Title</th>
                          <th>Game</th>
                          <th>Resolution</th>
                          <th>Duration</th>
                          <th>Status</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/5">
                        {streams.map((s) => (
                          <tr key={s.id}>
                            <td className="py-2.5 text-slate-400">#{s.id}</td>
                            <td className="font-medium text-white">{s.title}</td>
                            <td className="text-slate-300">{s.game_title}</td>
                            <td className="text-slate-400">{s.resolution} @ {s.fps}fps</td>
                            <td className="text-slate-400">{s.duration_sec}s</td>
                            <td>
                              <span className="px-2 py-0.5 rounded bg-white/10 text-slate-200">{s.status}</span>
                            </td>
                          </tr>
                        ))}
                        {streams.length === 0 && (
                          <tr><td colSpan={6} className="py-6 text-center text-slate-500">No streams ingested yet.</td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>

                {/* Highlights */}
                <div className="glass-panel rounded-xl p-5">
                  <h2 className="text-sm font-semibold mb-3">Detected Highlights (Universal Multi-Signal)</h2>
                  <div className="grid md:grid-cols-2 gap-3">
                    {highlights.map((h) => (
                      <div key={h.id} className="p-3.5 rounded-lg bg-black/30 border border-white/10 space-y-2">
                        <div className="flex justify-between items-center">
                          <span className="text-xs font-semibold text-white">{h.event_label}</span>
                          <span className="text-xs px-2 py-0.5 rounded bg-violet-500/20 text-violet-300">
                            Score {(h.score * 100).toFixed(0)}%
                          </span>
                        </div>
                        <div className="text-[11px] text-slate-400">
                          Stream #{h.stream_id} • {h.start_sec}s → {h.end_sec}s (peak {h.peak_sec}s)
                        </div>
                        <div className="grid grid-cols-3 gap-2 text-[11px] text-slate-300">
                          <div>Visual: {(h.visual_score * 100).toFixed(0)}%</div>
                          <div>Audio: {(h.audio_score * 100).toFixed(0)}%</div>
                          <div>OCR: {(h.ocr_score * 100).toFixed(0)}%</div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {tab === "clips" && (
              <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-4">
                {clips.map((c) => (
                  <div key={c.id} className="glass-panel rounded-xl overflow-hidden flex flex-col">
                    {c.media_url ? (
                      <video
                        src={resolveMediaUrl(c.media_url)}
                        poster={c.thumbnail_url ? resolveMediaUrl(c.thumbnail_url) : undefined}
                        controls
                        className="w-full h-56 bg-black object-contain"
                      />
                    ) : (
                      <div className="w-full h-56 bg-black/60 flex items-center justify-center text-xs text-slate-500">
                        No media preview
                      </div>
                    )}
                    <div className="p-4 space-y-2.5 flex-1 flex flex-col justify-between">
                      <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[11px] px-2 py-0.5 rounded bg-white/10 text-slate-300">
                            {c.format_type === "short_9_16" ? "9:16 Short" : "16:9 Compilation"} • {c.duration_sec}s
                          </span>
                          <span className="text-[11px] text-violet-300">{c.approval_status}</span>
                        </div>
                        <h3 className="text-sm font-semibold text-white line-clamp-2">{c.title}</h3>
                        <p className="text-[11px] text-slate-400 line-clamp-2">{c.pinned_comment}</p>
                        {c.platforms && (
                          <div className="flex flex-wrap gap-1.5 pt-1 text-[10px]">
                            {c.platforms.youtube && (
                              <span
                                className={`px-2 py-0.5 rounded border ${
                                  c.platforms.youtube.status === "manual_review"
                                    ? "bg-amber-500/20 text-amber-300 border-amber-500/30"
                                    : "bg-rose-500/15 text-rose-300 border-rose-500/25"
                                }`}
                              >
                                YT: {c.platforms.youtube.status === "manual_review" ? "Manual Review" : c.platforms.youtube.status}
                                {c.platforms.youtube.url && (
                                  <> • <a href={c.platforms.youtube.url} target="_blank" rel="noreferrer" className="underline">Watch</a></>
                                )}
                              </span>
                            )}
                            {c.platforms.twitch && (
                              <span
                                className={`px-2 py-0.5 rounded border ${
                                  c.platforms.twitch.status === "manual_review"
                                    ? "bg-amber-500/20 text-amber-300 border-amber-500/30"
                                    : "bg-purple-500/15 text-purple-300 border-purple-500/25"
                                }`}
                              >
                                Twitch: {c.platforms.twitch.status === "manual_review" ? "Manual Review" : c.platforms.twitch.status}
                                {c.platforms.twitch.url && (
                                  <> • <a href={c.platforms.twitch.url} target="_blank" rel="noreferrer" className="underline">Clip</a></>
                                )}
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                      <div className="flex items-center gap-2 pt-2">
                        <button
                          onClick={async () => { await api.approveClip(c.id); await loadAll(); }}
                          className="flex-1 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-emerald-300 text-xs font-medium flex items-center justify-center gap-1"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" /> Approve & Queue
                        </button>
                        <button
                          onClick={async () => { await api.rejectClip(c.id); await loadAll(); }}
                          className="py-1.5 px-3 rounded-lg bg-rose-600/20 hover:bg-rose-600/30 border border-rose-500/30 text-rose-300 text-xs font-medium flex items-center justify-center gap-1"
                        >
                          <XCircle className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  </div>
                ))}
                {clips.length === 0 && (
                  <div className="col-span-full glass-panel rounded-xl p-10 text-center text-xs text-slate-500">
                    No generated clips yet. Ingest a recording to auto-generate Shorts.
                  </div>
                )}
              </div>
            )}

            {tab === "publishing" && (
              <div className="space-y-6">
                <div className="glass-panel rounded-xl p-5">
                  <h2 className="text-sm font-semibold mb-3">Upload Queue & Published Shorts</h2>
                  <table className="w-full text-xs text-left">
                    <thead className="text-slate-400 border-b border-white/10">
                      <tr>
                        <th className="py-2">Job</th>
                        <th>Clip</th>
                        <th>Platform</th>
                        <th>Status</th>
                        <th>Pinned Comment</th>
                        <th>URL / Note</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/5">
                      {publishJobs.map((p) => (
                        <tr key={p.id}>
                          <td className="py-2.5">#{p.id}</td>
                          <td>Clip #{p.clip_id}</td>
                          <td className="capitalize">{p.platform}</td>
                          <td>
                            <span
                              className={`px-2 py-0.5 rounded ${
                                p.status === "manual_review"
                                  ? "bg-amber-500/20 text-amber-300 border border-amber-500/30 font-medium"
                                  : p.status === "published"
                                  ? "bg-emerald-500/20 text-emerald-300"
                                  : "bg-white/10"
                              }`}
                            >
                              {p.status === "manual_review" ? "MANUAL REVIEW" : p.status}
                            </span>
                          </td>
                          <td>{p.pinned_comment_posted ? "Posted" : "Pending/Safe"}</td>
                          <td className="text-slate-400">
                            {p.status === "manual_review" ? (
                              <div className="space-y-1.5 py-1">
                                <div className="text-amber-300/90 text-[11px]">
                                  {p.error_message || "Verify on platform before retrying."}
                                </div>
                                <div className="flex flex-wrap gap-1.5">
                                  <button
                                    onClick={async () => {
                                      const url = window.prompt("Optional: paste the published YouTube/Twitch URL (or leave blank):", "") ?? undefined;
                                      await api.resolvePublishJob(p.id, {
                                        resolution: "mark_published",
                                        external_url: url?.trim() || undefined,
                                      });
                                      await loadAll();
                                    }}
                                    className="px-2 py-1 rounded bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-emerald-300 text-[11px]"
                                  >
                                    Confirm Published
                                  </button>
                                  <button
                                    onClick={async () => {
                                      if (!window.confirm(`Confirm you checked ${p.platform} and this clip was NOT published?`)) return;
                                      await api.resolvePublishJob(p.id, { resolution: "retry_publish" });
                                      await loadAll();
                                    }}
                                    className="px-2 py-1 rounded bg-amber-600/20 hover:bg-amber-600/30 border border-amber-500/30 text-amber-300 text-[11px]"
                                  >
                                    Not Published — Retry
                                  </button>
                                  <button
                                    onClick={async () => {
                                      await api.resolvePublishJob(p.id, { resolution: "dismiss" });
                                      await loadAll();
                                    }}
                                    className="px-2 py-1 rounded bg-white/5 hover:bg-white/10 border border-white/10 text-slate-300 text-[11px]"
                                  >
                                    Dismiss
                                  </button>
                                </div>
                              </div>
                            ) : (
                              p.external_url || p.error_message || "—"
                            )}
                          </td>
                        </tr>
                      ))}
                      {publishJobs.length === 0 && (
                        <tr><td colSpan={6} className="py-6 text-center text-slate-500">No publish jobs yet.</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>

                <div className="glass-panel rounded-xl p-5">
                  <h2 className="text-sm font-semibold mb-3">Persistent Background Job Queue</h2>
                  <table className="w-full text-xs text-left">
                    <thead className="text-slate-400 border-b border-white/10">
                      <tr>
                        <th className="py-2">ID</th>
                        <th>Type</th>
                        <th>Status</th>
                        <th>Attempts</th>
                        <th>Worker</th>
                        <th>Error</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/5">
                      {jobs.map((j) => (
                        <tr key={j.id}>
                          <td className="py-2.5">#{j.id}</td>
                          <td className="font-mono text-violet-300">{j.job_type}</td>
                          <td><span className="px-2 py-0.5 rounded bg-white/10">{j.status}</span></td>
                          <td>{j.attempts}/{j.max_attempts}</td>
                          <td className="text-slate-400">{j.worker_id || "—"}</td>
                          <td className="text-rose-300 max-w-xs truncate">{j.last_error || "—"}</td>
                          <td>
                            {(j.status === "dead_letter" || j.status === "failed") && (
                              <button
                                onClick={async () => { await api.retryJob(j.id); await loadAll(); }}
                                className="px-2 py-1 rounded bg-violet-600/30 text-violet-200"
                              >
                                Retry
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {tab === "streaming" && streaming && (
              <div className="grid md:grid-cols-2 gap-4">
                {/* Live Broadcast Status Matrix: Twitch + YouTube 16:9 + YouTube 9:16 + Restream */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:col-span-2">
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Twitch (hlbk_24k • 16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.twitch?.is_live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.twitch?.is_live ? "LIVE" : "Offline"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Horizontal (16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.horizontal?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.horizontal?.live ? "LIVE" : (streaming.youtube_live?.horizontal?.status || "Offline")}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Vertical (9:16 Shorts)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.vertical?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.vertical?.live
                        ? "LIVE (Paired)"
                        : streaming.youtube_live?.vertical?.encoder_configured
                        ? `Encoder Ready (${streaming.youtube_live?.vertical?.status || "paired"})`
                        : "Key Needed / Auto"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Restream Cloud Relay</div>
                    <div className={`text-sm font-semibold ${streaming.restream?.configured ? "text-emerald-300" : "text-amber-300"}`}>
                      {streaming.restream?.configured ? "Configured" : "Key Needed"}
                    </div>
                  </div>
                </div>

                {/* Cloud Restream.io Multistreaming (Zero Local FFmpeg Relay) */}
                <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                  <div className="flex justify-between items-center">
                    <div>
                      <h2 className="text-sm font-semibold">Cloud Multistream (Restream.io — Zero Local Relay)</h2>
                      <p className="text-xs text-slate-400">
                        OBS sends one stream to <code className="text-violet-300">rtmp://live.restream.io/live</code>; Restream distributes to Twitch (hlbk_24k) + YouTube Live in the cloud.
                      </p>
                    </div>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full ${streaming.restream?.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>
                      {streaming.restream?.configured ? `Configured (${streaming.restream.key_masked})` : "Key Needed"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="password"
                      autoComplete="off"
                      placeholder={streaming.restream?.configured ? "Paste new Restream key to update & apply to OBS" : "Paste your Restream.io Stream Key"}
                      value={restreamDraft}
                      onChange={(e) => setRestreamDraft(e.target.value)}
                      className="flex-1 min-w-[240px] bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                    />
                    <button
                      onClick={async () => {
                        const k = restreamDraft.trim();
                        if (!k) return;
                        setBusyMsg("Saving Restream key and updating OBS...");
                        try {
                          const res = await api.configureRestream(k, true);
                          setRestreamDraft("");
                          setBusyMsg(res.obs_applied ? "Restream key saved and applied to OBS Studio!" : "Restream key saved. Paste it in OBS Settings -> Stream -> Restream.io.");
                          await loadAll();
                        } finally {
                          setTimeout(() => setBusyMsg(null), 4000);
                        }
                      }}
                      disabled={!restreamDraft.trim()}
                      className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                    >
                      Save & Apply to OBS
                    </button>
                  </div>
                </div>

                <div className="glass-panel rounded-xl p-5 space-y-3">
                  <div className="flex justify-between items-center">
                    <h2 className="text-sm font-semibold">OBS Studio Controller</h2>
                    <span
                      className={`text-[11px] px-2 py-0.5 rounded-full ${
                        streaming.obs.connected
                          ? "bg-emerald-500/20 text-emerald-300"
                          : "bg-slate-700/60 text-slate-300"
                      }`}
                    >
                      {streaming.obs.connected
                        ? `READY (${streaming.obs.mode === "bridge" ? "Cloud Bridge" : "Direct"})`
                        : streaming.obs.bridge_connected
                        ? "Bridge Online • OBS Closed"
                        : "Offline"}
                    </span>
                  </div>
                  <div className="text-xs text-slate-400 space-y-1">
                    <div>Single RTMP Ingest: <code className="text-violet-300">{streaming.rtmp_ingest_url}</code></div>
                    <div>
                      FPS: {streaming.obs.fps} • Bitrate: {streaming.obs.bitrate_kbps} kbps • Dropped: {streaming.obs.dropped_pct}%
                    </div>
                    {streaming.obs.error && (
                      <div className="text-amber-300/90 text-[11px] truncate">Status: {streaming.obs.error}</div>
                    )}
                  </div>
                  <div className="flex gap-2 pt-2">
                    <button onClick={api.obsStart} className="px-3 py-1.5 rounded-lg bg-emerald-600/20 text-emerald-300 text-xs">
                      Start Stream
                    </button>
                    <button onClick={api.obsStop} className="px-3 py-1.5 rounded-lg bg-rose-600/20 text-rose-300 text-xs">
                      Stop Stream
                    </button>
                  </div>
                </div>

                {/* Live Broadcast Status Matrix: Twitch + YouTube 16:9 + YouTube 9:16 + Restream */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:col-span-2">
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Twitch (hlbk_24k • 16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.twitch?.is_live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.twitch?.is_live ? "LIVE" : "Offline"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Horizontal (16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.horizontal?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.horizontal?.live ? "LIVE" : (streaming.youtube_live?.horizontal?.status || "Offline")}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Vertical (9:16 Shorts)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.vertical?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.vertical?.live
                        ? "LIVE (Paired)"
                        : streaming.youtube_live?.vertical?.encoder_configured
                        ? `Encoder Ready (${streaming.youtube_live?.vertical?.status || "paired"})`
                        : "Key Needed / Auto"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Restream Cloud Relay</div>
                    <div className={`text-sm font-semibold ${streaming.restream?.configured ? "text-emerald-300" : "text-amber-300"}`}>
                      {streaming.restream?.configured ? "Configured" : "Key Needed"}
                    </div>
                  </div>
                </div>

                {/* Cloud Restream.io Multistreaming (Zero Local FFmpeg Relay) */}
                <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                  <div className="flex justify-between items-center">
                    <div>
                      <h2 className="text-sm font-semibold">Cloud Multistream (Restream.io — Zero Local Relay)</h2>
                      <p className="text-xs text-slate-400">
                        OBS sends one stream to <code className="text-violet-300">rtmp://live.restream.io/live</code>; Restream distributes to Twitch (hlbk_24k) + YouTube Live in the cloud.
                      </p>
                    </div>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full ${streaming.restream?.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>
                      {streaming.restream?.configured ? `Configured (${streaming.restream.key_masked})` : "Key Needed"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="password"
                      autoComplete="off"
                      placeholder={streaming.restream?.configured ? "Paste new Restream key to update & apply to OBS" : "Paste your Restream.io Stream Key"}
                      value={restreamDraft}
                      onChange={(e) => setRestreamDraft(e.target.value)}
                      className="flex-1 min-w-[240px] bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                    />
                    <button
                      onClick={async () => {
                        const k = restreamDraft.trim();
                        if (!k) return;
                        setBusyMsg("Saving Restream key and updating OBS...");
                        try {
                          const res = await api.configureRestream(k, true);
                          setRestreamDraft("");
                          setBusyMsg(res.obs_applied ? "Restream key saved and applied to OBS Studio!" : "Restream key saved. Paste it in OBS Settings -> Stream -> Restream.io.");
                          await loadAll();
                        } finally {
                          setTimeout(() => setBusyMsg(null), 4000);
                        }
                      }}
                      disabled={!restreamDraft.trim()}
                      className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                    >
                      Save & Apply to OBS
                    </button>
                  </div>
                </div>

                <div className="glass-panel rounded-xl p-5 space-y-3">
                  <h2 className="text-sm font-semibold">Multistream Destinations</h2>
                  <div className="space-y-3">
                    {streaming.destinations.map((d: any) => (
                      <div key={d.id} className="p-3 rounded-lg bg-black/30 border border-white/10 space-y-2.5 text-xs">
                        <div className="flex justify-between items-center">
                          <div>
                            <div className="font-medium text-white">{d.name}</div>
                            <div className="text-slate-400">
                              {d.rtmp_url} • {d.target_resolution} @ {d.target_fps}fps
                            </div>
                          </div>
                          <div className="flex items-center gap-2">
                            <button
                              onClick={async () => {
                                await api.configureDestination(d.id, { enabled: !d.enabled });
                                await loadAll();
                              }}
                              disabled={!d.configured}
                              className={`px-2 py-0.5 rounded transition disabled:opacity-40 ${
                                d.enabled
                                  ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
                                  : "bg-slate-700/60 text-slate-300"
                              }`}
                            >
                              {d.enabled ? "Enabled" : d.configured ? "Disabled" : "Key Needed"}
                            </button>
                          </div>
                        </div>
                        <div className="flex gap-2">
                          <input
                            type="password"
                            autoComplete="off"
                            placeholder={
                              d.configured
                                ? `Stream key saved (${d.stream_key_masked}) — enter new key to replace`
                                : `Paste ${d.id} stream key`
                            }
                            value={streamKeyDrafts[d.id] || ""}
                            onChange={(e) =>
                              setStreamKeyDrafts((prev) => ({ ...prev, [d.id]: e.target.value }))
                            }
                            className="flex-1 bg-black/40 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-white"
                          />
                          <button
                            onClick={async () => {
                              const key = (streamKeyDrafts[d.id] || "").trim();
                              if (!key) return;
                              setError(null);
                              try {
                                await api.configureDestination(d.id, { stream_key: key, enabled: true });
                                setStreamKeyDrafts((prev) => ({ ...prev, [d.id]: "" }));
                                await loadAll();
                              } catch (err: any) {
                                setError(err.message || "Failed to save stream key");
                              }
                            }}
                            disabled={!(streamKeyDrafts[d.id] || "").trim()}
                            className="px-3 py-1.5 rounded-lg bg-violet-600/80 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                          >
                            Save Key
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {tab === "system" && health && (
              <div className="space-y-6">
                <div className="grid md:grid-cols-2 gap-4">
                  {/* Live Broadcast Status Matrix: Twitch + YouTube 16:9 + YouTube 9:16 + Restream */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:col-span-2">
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Twitch (hlbk_24k • 16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.twitch?.is_live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.twitch?.is_live ? "LIVE" : "Offline"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Horizontal (16:9)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.horizontal?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.horizontal?.live ? "LIVE" : (streaming.youtube_live?.horizontal?.status || "Offline")}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">YouTube Vertical (9:16 Shorts)</div>
                    <div className={`text-sm font-semibold ${streaming.youtube_live?.vertical?.live ? "text-emerald-300" : "text-slate-200"}`}>
                      {streaming.youtube_live?.vertical?.live
                        ? "LIVE (Paired)"
                        : streaming.youtube_live?.vertical?.encoder_configured
                        ? `Encoder Ready (${streaming.youtube_live?.vertical?.status || "paired"})`
                        : "Key Needed / Auto"}
                    </div>
                  </div>
                  <div className="glass-panel rounded-xl p-4 space-y-1">
                    <div className="text-[11px] text-slate-400">Restream Cloud Relay</div>
                    <div className={`text-sm font-semibold ${streaming.restream?.configured ? "text-emerald-300" : "text-amber-300"}`}>
                      {streaming.restream?.configured ? "Configured" : "Key Needed"}
                    </div>
                  </div>
                </div>

                {/* Cloud Restream.io Multistreaming (Zero Local FFmpeg Relay) */}
                <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                  <div className="flex justify-between items-center">
                    <div>
                      <h2 className="text-sm font-semibold">Cloud Multistream (Restream.io — Zero Local Relay)</h2>
                      <p className="text-xs text-slate-400">
                        OBS sends one stream to <code className="text-violet-300">rtmp://live.restream.io/live</code>; Restream distributes to Twitch (hlbk_24k) + YouTube Live in the cloud.
                      </p>
                    </div>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full ${streaming.restream?.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>
                      {streaming.restream?.configured ? `Configured (${streaming.restream.key_masked})` : "Key Needed"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="password"
                      autoComplete="off"
                      placeholder={streaming.restream?.configured ? "Paste new Restream key to update & apply to OBS" : "Paste your Restream.io Stream Key"}
                      value={restreamDraft}
                      onChange={(e) => setRestreamDraft(e.target.value)}
                      className="flex-1 min-w-[240px] bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                    />
                    <button
                      onClick={async () => {
                        const k = restreamDraft.trim();
                        if (!k) return;
                        setBusyMsg("Saving Restream key and updating OBS...");
                        try {
                          const res = await api.configureRestream(k, true);
                          setRestreamDraft("");
                          setBusyMsg(res.obs_applied ? "Restream key saved and applied to OBS Studio!" : "Restream key saved. Paste it in OBS Settings -> Stream -> Restream.io.");
                          await loadAll();
                        } finally {
                          setTimeout(() => setBusyMsg(null), 4000);
                        }
                      }}
                      disabled={!restreamDraft.trim()}
                      className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white text-xs font-medium transition"
                    >
                      Save & Apply to OBS
                    </button>
                  </div>
                </div>

                  <div className="glass-panel rounded-xl p-5 space-y-3 md:col-span-2">
                    <div className="flex items-center justify-between">
                      <div>
                        <h2 className="text-sm font-semibold">Live Stream Auto-Titling</h2>
                        <p className="text-xs text-slate-400">
                          On Twitch <code className="text-violet-300">stream.online</code>, detects the game from Helix and updates your active Restream YouTube broadcast (and Twitch title if permitted). Use <code className="text-violet-300">{"{game}"}</code> as placeholder.
                        </p>
                      </div>
                      <button
                        onClick={async () => {
                          await api.updateSettings({ auto_title_enabled: !overview?.runtime?.auto_title_enabled });
                          await loadAll();
                        }}
                        className={`px-3 py-1 rounded-lg text-xs font-medium border ${
                          overview?.runtime?.auto_title_enabled
                            ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/30"
                            : "bg-slate-700/60 text-slate-300 border-white/10"
                        }`}
                      >
                        {overview?.runtime?.auto_title_enabled ? "Auto-Title: ON" : "Auto-Title: OFF"}
                      </button>
                    </div>
                    <div className="space-y-2">
                      <div>
                        <label className="block text-[11px] text-slate-400 mb-1">Title Template</label>
                        <input
                          type="text"
                          value={liveTitleDraft ?? overview?.runtime?.live_title_template ?? "{game} Live Gameplay | hlbk_24k"}
                          onChange={(e) => setLiveTitleDraft(e.target.value)}
                          className="w-full bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                        />
                      </div>
                      <div>
                        <label className="block text-[11px] text-slate-400 mb-1">Description Template</label>
                        <textarea
                          rows={3}
                          value={
                            liveDescDraft ??
                            overview?.runtime?.live_description_template ??
                            "Playing {game} live!\nWatch live on Twitch: https://twitch.tv/hlbk_24k\n\n#gaming #livestream"
                          }
                          onChange={(e) => setLiveDescDraft(e.target.value)}
                          className="w-full bg-black/40 border border-white/10 rounded-lg px-3 py-1.5 text-xs text-white"
                        />
                      </div>
                      <button
                        onClick={async () => {
                          setBusyMsg("Saving live stream templates...");
                          try {
                            await api.updateSettings({
                              live_title_template:
                                liveTitleDraft ?? overview?.runtime?.live_title_template ?? "{game} Live Gameplay | hlbk_24k",
                              live_description_template:
                                liveDescDraft ??
                                overview?.runtime?.live_description_template ??
                                "Playing {game} live!\nWatch live on Twitch: https://twitch.tv/hlbk_24k\n\n#gaming #livestream",
                            });
                            setLiveTitleDraft(null);
                            setLiveDescDraft(null);
                            await loadAll();
                            setBusyMsg("Live stream templates saved.");
                          } finally {
                            setTimeout(() => setBusyMsg(null), 3000);
                          }
                        }}
                        className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-xs font-medium transition"
                      >
                        Save Templates
                      </button>
                    </div>
                  </div>

                  <div className="glass-panel rounded-xl p-5 space-y-3">
                      <div className="flex justify-between items-center">
                        <h2 className="text-sm font-semibold">Storage & Cleanup</h2>
                      <button
                        onClick={async () => { await api.cleanupStorage(); await loadAll(); }}
                        className="px-2.5 py-1 rounded bg-white/10 hover:bg-white/15 text-xs"
                      >
                        Clean Temp Files
                      </button>
                    </div>
                    <div className="text-xs text-slate-300 space-y-1">
                      <div>Total: {health.storage.total_mb} MB / {health.storage.max_gb} GB ({health.storage.usage_pct}%)</div>
                      <div className="text-slate-400">
                        Streams: {health.storage.breakdown_mb.streams} MB • Clips: {health.storage.breakdown_mb.clips} MB • Temp: {health.storage.breakdown_mb.temp} MB
                      </div>
                    </div>
                  </div>

                  <div className="glass-panel rounded-xl p-5 space-y-2">
                    <h2 className="text-sm font-semibold">Cloud & Local Workers</h2>
                    {health.workers.map((w: any) => (
                      <div key={w.worker_id} className="text-xs flex justify-between text-slate-300">
                        <span>{w.worker_id}</span>
                        <span className="text-emerald-400">{w.status}</span>
                      </div>
                    ))}
                    {health.workers.length === 0 && (
                      <div className="text-xs text-slate-500">No active background worker heartbeats yet.</div>
                    )}
                  </div>
                </div>

                <div className="glass-panel rounded-xl p-5">
                  <h2 className="text-sm font-semibold mb-3">System & Error Logs</h2>
                  <div className="space-y-1.5 max-h-96 overflow-y-auto font-mono text-[11px]">
                    {logs.map((l) => (
                      <div key={l.id} className="p-2 rounded bg-black/40 border border-white/5 flex gap-3">
                        <span className={l.level === "ERROR" ? "text-rose-400" : l.level === "WARNING" ? "text-amber-400" : "text-emerald-400"}>
                          [{l.level}]
                        </span>
                        <span className="text-violet-300">[{l.component}]</span>
                        <span className="text-slate-200 flex-1">{l.message}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </main>
      <footer className="max-w-7xl mx-auto px-6 py-4 border-t border-white/10 text-xs text-slate-400 flex flex-wrap items-center justify-between gap-3">
        <span>Uploads via YouTube API Services</span>
        <div className="flex items-center gap-4">
          <a href="/privacy" className="hover:text-slate-200 underline underline-offset-2">
            Privacy Policy
          </a>
          <a href="/terms" className="hover:text-slate-200 underline underline-offset-2">
            Terms of Service
          </a>
          <a
            href="https://www.youtube.com/t/terms"
            target="_blank"
            rel="noreferrer"
            className="hover:text-slate-200 underline underline-offset-2"
          >
            YouTube Terms of Service
          </a>
        </div>
      </footer>
    </div>
  );
}
