export type TaskStatus =
  | "backlog"
  | "todo"
  | "planning"
  | "need_input"
  | "in_progress"
  | "ci_running"
  | "ai_cross_review"
  | "ready_for_human"
  | "changes_requested"
  /** Unity only: merged, the person tests it in the Unity Editor. */
  | "unity_test"
  /** Unity only: merged and part of a personal build the person tests. */
  | "in_build"
  | "done"
  | "blocked";

export interface Task {
  id: string;
  project_slug: string;
  title: string;
  description: string;
  workflow_id: string;
  status: TaskStatus;
  base_branch: string;
  branch_name: string | null;
  worktree_path: string | null;
  worktree_selector: string | null;
  mr_iid: number | null;
  mr_url: string | null;
  last_pipeline_id: number | null;
  last_pipeline_status: string | null;
  role_overrides: Record<string, string>;
  implementer_provider: string | null;
  reviewer_provider: string | null;
  implement_iterations: number;
  ci_fix_attempts: number;
  review_rounds: number;
  error_hash_history: string[];
  active_run_id: string | null;
  active_session_id: string | null;
  active_role: string | null;
  active_started_at: string | null;
  spec_path: string | null;
  plan_path: string | null;
  review_packet_md: string | null;
  blocked_reason: string | null;
  priority: number;
  parent_task_id: string | null;
  depends_on: string[];
  allowed_protected_paths?: string[];
  created_at: string;
  updated_at: string;
  merged_at?: string | null;
  merge_commit_sha?: string | null;
  build_id?: string | null;
  /** Whether the merged code is in the project folder yet, in words for the person. */
  pull_note?: string | null;
  archived_at?: string | null;
  /** Machine holding the task's worktree (null = the main machine). */
  machine?: string | null;
}

/** Board tab: Unity games, web (also "general") or non-Unity apps. */
export type Workspace = "unity" | "web" | "app";

export interface Build {
  id: string;
  project_slug: string;
  status: "running" | "succeeded" | "failed";
  branch: string | null;
  commit_sha: string | null;
  /** Tracked files with uncommitted edits when the build started. */
  dirty_files: string[];
  version: string | null;
  output_path: string | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
  confirmed_at: string | null;
}

export interface ProjectOp {
  status: "running" | "ok" | "failed";
  message: string;
  at: string;
}

export interface ProjectOps {
  pull?: ProjectOp;
}

export interface ArchivedTask extends Task {
  build_version: string | null;
}

export interface RunRecord {
  run_id: string;
  task_id: string;
  role: string;
  provider: string;
  orca_agent: string | null;
  model: string | null;
  effort: string | null;
  status: string;
  session_id: string | null;
  prompt_path: string | null;
  result_path: string | null;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  verdict: string | null;
  summary: string | null;
  mast_failure_tag: string | null;
  raw_error: string | null;
}

export interface Comment {
  id: number;
  task_id: string;
  author: string;
  kind: string;
  body: string;
  created_at: string;
}

export interface Settings {
  paused: boolean;
  max_concurrent_workers: number;
  auto_poll_enabled: boolean;
  poll_interval_seconds: number;
  /** The getting-started page was opened once; it no longer opens by itself. */
  setup_seen: boolean;
}

export interface ProviderTier {
  model: string | null;
  effort: string | null;
}

export interface ProviderConfig {
  display_name: string;
  vendor: string;
  launch_mode: string;
  orca_agent?: string;
  cli_binary?: string;
  max_concurrent: number;
  tiers: Record<string, ProviderTier>;
}

export interface RoleRef {
  provider: string;
  tier?: string;
  model?: string | null;
  effort?: string | null;
}

export interface RoleConfig {
  title: string;
  permissions: "read_only" | "workspace_write";
  prompt: string;
  purpose?: string;
  primary?: RoleRef;
  fallback?: RoleRef[];
  cross_vendor_with?: string;
  candidates?: RoleRef[];
}

export interface WorkflowConfig {
  description?: string;
  stages: string[];
  skip_planning?: boolean;
  auto_proceed_plan?: boolean;
  max_implement_iterations?: number;
  max_ci_fix_attempts?: number;
  max_review_rounds?: number;
  wall_clock_timeout_minutes?: number;
  max_run_minutes?: number;
}

export type ProjectType = "unity" | "web" | "app" | "general";

export interface ProjectConfig {
  name: string;
  project_type?: ProjectType;
  local_path: string;
  orca_repo_id?: string;
  vcs?: string;
  gitlab_host?: string;
  gitlab_project_id?: number | string;
  gitlab_path?: string;
  default_base_branch: string;
  protected_branches?: string[];
  branch_prefix?: string;
  ci_mode?: string;
  ci_test_branch?: string;
  unity_root?: string;
  unity_version?: string;
  context_files?: string[];
  sensitive_paths?: string[];
  protected_paths?: string[];
  high_risk_patterns?: string[];
  git_lfs?: boolean;
  has_submodules?: boolean;
}

export interface UnityRootInfo {
  path: string;
  unity_version: string;
}

export interface ProjectMetadata {
  exists: boolean;
  branches: string[];
  current_branch: string | null;
  recommended_base_branch: string | null;
  unity_roots: UnityRootInfo[];
  project_type?: ProjectType;
  tech_stack?: string[];
  recommended_ci_mode?: string;
}

export interface AgentModelOption {
  value: string;
  label: string;
  efforts?: string[];
}

export interface ProviderModelsPayload {
  ok: boolean;
  provider_id: string;
  agent_id: string;
  source: string;
  models: AgentModelOption[];
}

export interface TickStatus {
  running: boolean;
  started_at: string | null;
  finished_at: string | null;
  phase: string | null;
  last_error: string | null;
  last_summary?: Record<string, number> | null;
  source?: "auto" | "manual" | null;
}

export interface WaitReason {
  reason: string;
  role?: string;
  detail?: string;
  providers?: string[];
  waiting_on?: string[];
  elapsed_seconds?: number;
  machine?: string;
  at: string;
}

/** A newer release on GitHub and the progress of installing it. */
export interface UpdateStatus {
  current: string;
  latest: string | null;
  available: boolean;
  /** Only an installed desktop copy updates itself; others link to the release page. */
  can_install: boolean;
  notes_url: string;
  state: "idle" | "checking" | "downloading" | "installing" | "error";
  progress: number;
  error: string;
  checked_at: number | null;
}

export interface BoardPayload {
  ok: boolean;
  settings: Settings;
  update?: UpdateStatus;
  projects: Record<string, ProjectConfig>;
  workflows: Record<string, WorkflowConfig>;
  providers: Record<string, ProviderConfig>;
  roles: Record<string, RoleConfig>;
  tasks: Task[];
  active_runs: RunRecord[];
  counts: Record<string, number>;
  tick_status?: TickStatus;
  wait_reasons?: Record<string, WaitReason>;
  attention: Record<string, Attention>;
  system_alerts: SystemAlert[];
  workspaces?: Record<string, Workspace>;
  /** Running, failed, or succeeded builds that still have tasks to confirm; newest first. */
  builds?: Build[];
  project_ops?: Record<string, ProjectOps>;
  /** Machines that run agents; only `local` without worker machines. */
  machines?: MachineInfo[];
  project_icons?: Record<string, ProjectIcon>;
  /** Version label of every build a task on the board belongs to (confirmed builds too). */
  build_versions?: Record<string, string | null>;
  tailscale: {
    installed: boolean;
    dns_name: string | null;
    urls: string[];
  };
}

export interface TaskDetailPayload {
  ok: boolean;
  task: Task;
  runs: RunRecord[];
  comments: Comment[];
  spec_markdown: string | null;
  plan_markdown: string | null;
  brief?: ReviewBrief;
}

export type StopKind =
  | "agent_needs_you"
  | "review_rounds"
  | "fix_not_reviewed"
  | "guard_limit"
  | "timeout"
  | "human_stopped"
  | "missing_result"
  | "repeated_error"
  | "other";

export interface SpecCheck {
  criterion: string;
  passed: boolean;
  evidence: string;
}

export interface ReviewImage {
  index: number;
  label: string;
  group: string;
  source: "implementer" | "reviewer";
}

export interface ReviewBrief {
  stop_kind: StopKind | null;
  images?: ReviewImage[];
  implementer: {
    run_id: string;
    finished_at: string | null;
    status: string;
    summary: string;
    local_checks: string[];
    notes_for_reviewer: string[];
    commit_sha: string;
    changed_files_count: number;
  } | null;
  reviewer: {
    run_id: string;
    finished_at: string | null;
    verdict: string;
    summary: string;
    spec_checks: SpecCheck[];
    blocking_issues: string[];
    non_blocking_notes: string[];
    manual_playtest_checklist: string[];
  } | null;
}

export interface ResolvedRole {
  role_id: string;
  title: string;
  permissions: string;
  prompt_path: string;
  provider_id: string;
  vendor: string;
  launch_mode: string;
  orca_agent: string | null;
  cli_binary: string | null;
  tier: string | null;
  model: string | null;
  effort: string | null;
  max_concurrent: number;
}

export interface TelemetryPayload {
  tasks_by_status: Record<string, number>;
  tasks_by_project: Record<string, number>;
  totals: {
    implement_iterations: number;
    ci_fix_attempts: number;
    review_rounds: number;
  };
  runs_by_provider: Record<string, Record<string, number>>;
  runs_by_role: {
    role: string;
    count: number;
    avg_duration_seconds: number | null;
  }[];
  mast_failure_tags: Record<string, number>;
  recent_runs: RunRecord[];
}

export type ResolveAction =
  | "answer"
  | "reply"
  | "continue_fix"
  | "review_again"
  | "approve_without_review"
  | "merge"
  | "request_changes"
  | "rerun"
  | "restart"
  | "start"
  | "stop"
  | "build_ok"
  | "build_failed";

export interface AttentionAction {
  /** `open_session` is not a resolve action: it brings the agent's Orca chat to the front. */
  id: ResolveAction | "open_session";
  label: string;
  primary?: boolean;
  needs_text?: boolean;
  optional_text?: boolean;
  danger?: boolean;
  confirm?: string;
  hint?: string;
}

export interface AttentionQuestion {
  id: string;
  question: string;
  options: string[];
  multiple: boolean;
}

export type AttentionKind =
  | "answer"
  | "choose"
  | "approve"
  | "review_limit"
  | "fix_not_reviewed"
  | "agent_needs_you"
  | "stuck"
  | "stopped"
  /** The agent asks the person in its Orca chat; the answer is given there. */
  | "chat";

export interface Attention {
  kind: AttentionKind;
  title: string;
  detail: string;
  questions: AttentionQuestion[];
  actions: AttentionAction[];
  since: string;
  /** What happened, in words for a person who does not read code. */
  plain?: string;
  /** A decision the agent needs, with the result of each choice. */
  decision?: string;
  /** Which button to press and why. */
  recommend?: string;
  risk?: "low" | "medium" | "high" | null;
  risk_reason?: string;
  open_problems?: string[];
  /** Things to try in the game before merging. */
  checklist?: string[];
  /** `detail` is the agent's technical report; the card folds it away. */
  detail_is_technical?: boolean;
  /** For kind "chat": the role that asks, and whether it runs as a chat or a terminal. */
  role?: string;
  session_kind?: "chat" | "terminal";
}

export interface MachineInfo {
  name: string;
  display_name: string;
  environment: string | null;
  enabled: boolean;
  max_running: number | null;
  max_worktrees: number | null;
  agents: string[] | null;
  online: boolean;
  offline_since: string | null;
  running: number;
  running_tasks: string[];
  worktrees: number;
  worktree_tasks: string[];
  /** Background clone of every project onto the worker, started from the Machines page. */
  clone?: CloneJob | null;
}

export interface CloneJob {
  status: "running" | "done" | "failed";
  destination: string;
  started_at: string;
  finished_at: string | null;
  log: string[];
  outcomes: Record<string, string>;
  error: string | null;
}

export interface OrcaEnvironment {
  id: string;
  name: string;
  endpoint: string | null;
}

export interface ProjectIcon {
  kind: "image" | "emoji" | "letter";
  source: "custom" | "emoji" | "auto" | "none";
  url?: string;
  emoji?: string;
  color?: string | null;
}

/** The agent's latest message in its Orca session (what the person reads in the chat). */
export interface AgentMessage {
  run_id: string | null;
  role?: string;
  provider?: string;
  machine?: string | null;
  status?: string;
  at?: string;
  text: string | null;
  source: "chat" | "result" | "error" | null;
  session_open: boolean;
}

export type ChangeKind = "feature" | "fix" | "sdk";

export interface ChangeEntry {
  id: string;
  title: string;
  status: TaskStatus;
  kind: ChangeKind;
  summary: string;
  merged_at: string | null;
  mr_url: string | null;
  archived: boolean;
}

export interface OverviewBuild {
  id: string;
  status: "running" | "succeeded" | "failed";
  version: string | null;
  branch: string | null;
  commit_sha: string | null;
  started_at: string;
  finished_at: string | null;
  confirmed_at: string | null;
  error: string | null;
  has_output: boolean;
  tasks: ChangeEntry[];
}

export interface ProjectOverview {
  slug: string;
  stats: {
    active: number;
    waiting: number;
    queued: number;
    testing: number;
    merged_week: number;
    merged_total: number;
    builds: number;
  };
  builds: OverviewBuild[];
  unbuilt: ChangeEntry[];
  merged_by_day: Array<{ day: string; tasks: ChangeEntry[] }>;
}

export interface SystemAlert {
  level: "info" | "warning" | "error";
  code: string;
  message: string;
}

export interface ResolveBody {
  action: ResolveAction;
  text?: string;
  answers?: Record<string, string[]>;
}

/** GET /api/setup: first-run checks for the getting-started screen. */
export interface SetupTool {
  id: string;
  label: string;
  ok: boolean;
  detail: string;
  url: string;
}

export interface SetupAgent {
  id: string;
  label: string;
  vendor: string;
  url: string;
  installed: boolean;
  /** Provider that already launches this agent, or null when not added yet. */
  provider_id: string | null;
}

export interface SetupStatus {
  ok: boolean;
  tools: SetupTool[];
  tools_ok: boolean;
  agents: SetupAgent[];
  provider_count: number;
  vendor_count: number;
  cross_vendor_ready: boolean;
  project_count: number;
  studio_name: string | null;
  complete: boolean;
}
