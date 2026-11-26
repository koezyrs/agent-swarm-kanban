import type {
  AgentMessage,
  ArchivedTask,
  CloneJob,
  MachineInfo,
  OrcaEnvironment,
  ProjectIcon,
  ProjectOverview,
  BoardPayload,
  Build,
  ProjectConfig,
  ProjectMetadata,
  ProjectType,
  ProviderConfig,
  ProviderModelsPayload,
  ResolvedRole,
  RoleConfig,
  ResolveBody,
  Settings,
  SetupStatus,
  UpdateStatus,
  Task,
  TaskDetailPayload,
  TelemetryPayload,
  TickStatus,
  Workspace,
} from "./types";
import { T } from "./i18n";

const REQUEST_TIMEOUT_MS = 20000;

/** Fetch JSON with a timeout. Returns the parsed body and the raw text. */
async function requestRaw<R>(url: string, init?: RequestInit): Promise<{ data: R; text: string }> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  let resp: Response;
  let text = "";
  try {
    resp = await fetch(url, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers || {}),
      },
      signal: controller.signal,
    });
    text = await resp.text();
  } catch (ex) {
    if (controller.signal.aborted) throw new Error(T.errTimeout);
    throw new Error(`${T.errNetwork}: ${(ex as Error).message}`);
  } finally {
    window.clearTimeout(timer);
  }
  let data: any = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = {};
  }
  if (!resp.ok || data?.ok === false) {
    const msg = data?.error?.message || `HTTP ${resp.status}`;
    throw new Error(msg);
  }
  return { data: data as R, text };
}

async function request<R>(url: string, init?: RequestInit): Promise<R> {
  return (await requestRaw<R>(url, init)).data;
}

export const api = {
  /** Board plus its raw JSON text, so callers can skip unchanged payloads. */
  getBoardRaw: () => requestRaw<BoardPayload>("/api/board"),

  createTask: (body: {
    project_slugs: string[];
    title: string;
    description?: string;
    workflow_id?: string;
    status: "todo" | "backlog";
    base_branch?: string;
    priority?: number;
    role_overrides?: Record<string, string>;
    depends_on?: string[];
  }) =>
    request<{ ok: boolean; task: Task; tasks?: Task[] }>("/api/tasks", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  resolveTask: (taskId: string, body: ResolveBody) =>
    request<{ ok: boolean; task: Task }>(`/api/tasks/${encodeURIComponent(taskId)}/resolve`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** Bring the task's running agent (its Orca chat) to the front on the computer running Orca. */
  openSession: (taskId: string) =>
    request<{ ok: boolean; session_kind?: string }>(`/api/tasks/${encodeURIComponent(taskId)}/open-session`, {
      method: "POST",
    }),

  getTaskDetail: (taskId: string) =>
    request<TaskDetailPayload>(`/api/tasks/${encodeURIComponent(taskId)}`),

  patchTask: (taskId: string, body: Partial<Task>) =>
    request<{ ok: boolean; task: Task }>(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  deleteTask: (taskId: string) =>
    request<{ ok: boolean; deleted: boolean }>(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: "DELETE",
    }),

  moveTask: (taskId: string, status: "backlog" | "todo" | "done") =>
    request<{ ok: boolean; task: Task }>(`/api/tasks/${encodeURIComponent(taskId)}/move`, {
      method: "POST",
      body: JSON.stringify({ status }),
    }),

  upsertRole: (roleId: string, body: RoleConfig) =>
    request<{ ok: boolean; roles: Record<string, RoleConfig> }>(
      `/api/roles/${encodeURIComponent(roleId)}`,
      { method: "PUT", body: JSON.stringify(body) }
    ),

  createRole: (body: RoleConfig & { role_id: string }) =>
    request<{ ok: boolean; roles: Record<string, RoleConfig> }>("/api/roles", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  deleteRole: (roleId: string) =>
    request<{ ok: boolean; roles: Record<string, RoleConfig> }>(
      `/api/roles/${encodeURIComponent(roleId)}`,
      { method: "DELETE" }
    ),

  getRolePrompt: (roleId: string) =>
    request<{ ok: boolean; role_id: string; path: string; content: string }>(
      `/api/roles/${encodeURIComponent(roleId)}/prompt`
    ),

  saveRolePrompt: (roleId: string, content: string) =>
    request<{ ok: boolean; role_id: string; path: string; content: string }>(
      `/api/roles/${encodeURIComponent(roleId)}/prompt`,
      { method: "PUT", body: JSON.stringify({ content }) }
    ),

  resolveRole: (body: {
    role_id: string;
    workflow_id?: string;
    implementer_provider?: string;
    card_overrides?: Record<string, string>;
  }) =>
    request<{ ok: boolean; resolved: ResolvedRole }>("/api/roles/resolve", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  checkUpdate: () => request<UpdateStatus & { ok: boolean }>("/api/update/check", { method: "POST", body: "{}" }),

  installUpdate: () => request<UpdateStatus & { ok: boolean }>("/api/update/install", { method: "POST", body: "{}" }),

  getSetup: (refresh = false) => request<SetupStatus>(`/api/setup${refresh ? "?refresh=1" : ""}`),

  uploadStudioPreset: (content: string) =>
    request<SetupStatus>("/api/setup/studio", { method: "POST", body: JSON.stringify({ content }) }),

  getOrcaAgents: () =>
    request<{ ok: boolean; agents: Array<{ id: string; name: string; default?: boolean }> }>(
      "/api/providers/orca-agents"
    ),

  addProvider: (body: {
    provider_id: string;
    display_name: string;
    orca_agent?: string;
    vendor?: string;
    max_concurrent?: number;
  }) =>
    request<{ ok: boolean; providers: Record<string, ProviderConfig> }>("/api/providers", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateProvider: (providerId: string, body: Partial<ProviderConfig>) =>
    request<{ ok: boolean; providers: Record<string, ProviderConfig> }>(
      `/api/providers/${encodeURIComponent(providerId)}`,
      { method: "PUT", body: JSON.stringify(body) }
    ),

  getProviderModels: (providerId: string, refresh = false) =>
    request<ProviderModelsPayload>(
      `/api/providers/${encodeURIComponent(providerId)}/models${refresh ? "?refresh=1" : ""}`
    ),

  deleteProvider: (providerId: string) =>
    request<{ ok: boolean; providers: Record<string, ProviderConfig> }>(
      `/api/providers/${encodeURIComponent(providerId)}`,
      { method: "DELETE" }
    ),

  upsertProject: (slug: string, body: Partial<ProjectConfig>) =>
    request<{ ok: boolean; projects: Record<string, ProjectConfig> }>(
      `/api/projects/${encodeURIComponent(slug)}`,
      { method: "PUT", body: JSON.stringify(body) }
    ),

  createProject: (body: Partial<ProjectConfig> & { slug: string }) =>
    request<{ ok: boolean; projects: Record<string, ProjectConfig> }>("/api/projects", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getOrcaRepos: () =>
    request<{
      ok: boolean;
      repos: Array<{
        id: string;
        path: string;
        displayName: string;
        gitRemoteIdentity?: { canonicalKey?: string; remoteUrl?: string };
      }>;
    }>("/api/projects/orca-repos"),

  getProjectMetadata: (slug: string) =>
    request<{ ok: boolean; slug: string; metadata: ProjectMetadata }>(
      `/api/projects/${encodeURIComponent(slug)}/metadata`
    ),

  inspectProjectPath: (local_path: string) =>
    request<{ ok: boolean; metadata: ProjectMetadata }>("/api/projects/inspect", {
      method: "POST",
      body: JSON.stringify({ local_path }),
    }),

  runGuardMeta: (slug: string, diff_only = false) =>
    request<{
      ok: boolean;
      project_type?: ProjectType;
      passed: boolean;
      stats: Record<string, unknown>;
      errors: Array<{ code: string; path: string; message: string }>;
      warnings: Array<{ code: string; path: string; message: string }>;
      high_risk_files: string[];
    }>(`/api/projects/${encodeURIComponent(slug)}/guard-meta`, {
      method: "POST",
      body: JSON.stringify({ diff_only }),
    }),

  updateSettings: (body: Partial<Settings>) =>
    request<{ ok: boolean; settings: Settings }>("/api/settings", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  runTick: (dry_run: boolean, async_mode = false) =>
    request<{
      ok: boolean;
      started?: boolean;
      already_running?: boolean;
      tick_status?: TickStatus;
      result?: Record<string, unknown>;
    }>("/api/tick", {
      method: "POST",
      body: JSON.stringify({ dry_run, async: async_mode }),
    }),

  getTelemetry: () => request<{ ok: boolean; telemetry: TelemetryPayload }>("/api/telemetry"),

  /** Build the project's own folder as it is now (Unity batch mode). */
  startBuild: (slug: string) =>
    request<{ ok: boolean; build: Build }>(`/api/projects/${encodeURIComponent(slug)}/build`, {
      method: "POST",
      body: JSON.stringify({}),
    }),

  /** Pull the base branch into the project's own folder; runs in the background. */
  pullProject: (slug: string) =>
    request<{ ok: boolean }>(`/api/projects/${encodeURIComponent(slug)}/pull`, {
      method: "POST",
      body: JSON.stringify({}),
    }),

  getBuildLog: (buildId: string) =>
    request<{ ok: boolean; log: string }>(`/api/builds/${encodeURIComponent(buildId)}/log`),

  confirmBuild: (buildId: string, body: { ok: string[]; failed: Record<string, string> }) =>
    request<{ ok: boolean; done: string[]; reopened: string[] }>(
      `/api/builds/${encodeURIComponent(buildId)}/confirm`,
      { method: "POST", body: JSON.stringify(body) }
    ),

  listArchive: (q: string, workspace: Workspace | "") => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (workspace) params.set("workspace", workspace);
    const qs = params.toString();
    return request<{ ok: boolean; tasks: ArchivedTask[] }>(`/api/archive${qs ? `?${qs}` : ""}`);
  },

  /** Archive done tasks: by id, or every done task of a workspace (optionally one project). */
  archive: (body: { task_ids: string[] } | { workspace: Workspace; project_slug?: string }) =>
    request<{ ok: boolean; archived: string[] }>("/api/archive", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getAgentMessage: (taskId: string, refresh = false) =>
    request<AgentMessage & { ok: boolean }>(
      `/api/tasks/${encodeURIComponent(taskId)}/agent-message${refresh ? "?refresh=1" : ""}`
    ),

  getProjectOverview: (slug: string) =>
    request<ProjectOverview & { ok: boolean }>(`/api/projects/${encodeURIComponent(slug)}/overview`),

  /** image: a data: URL; emoji: one emoji; reset: back to the game's own icon. */
  setProjectIcon: (slug: string, body: { image?: string; emoji?: string; color?: string | null; reset?: boolean }) =>
    request<{ ok: boolean; icon: ProjectIcon }>(`/api/projects/${encodeURIComponent(slug)}/icon`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getOrcaEnvironments: () =>
    request<{ ok: boolean; environments: OrcaEnvironment[] }>("/api/machines/environments"),

  addMachine: (body: {
    name: string;
    display_name?: string;
    pairing_code?: string;
    agents?: string[];
    max_running?: number | null;
    max_worktrees?: number | null;
  }) =>
    request<{ ok: boolean; machines: MachineInfo[] }>("/api/machines", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateMachine: (
    name: string,
    body: Partial<Pick<MachineInfo, "display_name" | "enabled" | "max_running" | "max_worktrees" | "agents">>
  ) =>
    request<{ ok: boolean; machines: MachineInfo[] }>(`/api/machines/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  removeMachine: (name: string, unpair: boolean) =>
    request<{ ok: boolean; machines: MachineInfo[] }>(
      `/api/machines/${encodeURIComponent(name)}${unpair ? "?unpair=1" : ""}`,
      { method: "DELETE" }
    ),

  getMachineProjects: (name: string) =>
    request<{ ok: boolean; online: boolean; projects: Record<string, boolean | null> }>(
      `/api/machines/${encodeURIComponent(name)}/projects`
    ),

  cloneToMachine: (name: string, destination: string) =>
    request<{ ok: boolean; clone: CloneJob }>(`/api/machines/${encodeURIComponent(name)}/clone`, {
      method: "POST",
      body: JSON.stringify({ destination }),
    }),

  restoreArchived: (taskId: string) =>
    request<{ ok: boolean; task: Task }>(`/api/archive/${encodeURIComponent(taskId)}/restore`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
};
