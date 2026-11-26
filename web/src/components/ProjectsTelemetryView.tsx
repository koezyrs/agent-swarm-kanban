import React, { useEffect, useMemo, useState } from "react";
import { Check, ChevronRight, Copy, Download, Smartphone } from "lucide-react";
import { api } from "../api";
import { T, inferProjectType, laneOf, projectTypeLabel, providerLabel, roleLabel, runStatusLabel } from "../i18n";
import type { BoardPayload, TelemetryPayload } from "../types";
import { MachinesView } from "./MachinesView";
import { ProjectIcon } from "./ProjectIcon";
import { ProjectPage } from "./ProjectPage";
import { SegmentedPills } from "./Selectors";
import { Sheet, SheetCloseButton } from "./Sheet";

type Section = "projects" | "machines" | "system";

interface ProjectsTelemetryViewProps {
  board: BoardPayload;
  onRefresh: () => Promise<void>;
  onOpenTask: (taskId: string) => void;
  notify: (msg: string) => void;
  initialProject?: string | null;
  initialSection?: string | null;
}

interface OrcaRepo {
  id: string;
  path: string;
  displayName: string;
  gitRemoteIdentity?: { canonicalKey?: string };
}

function normalizePath(p?: string): string {
  return (p || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
}

/** Projects (each with its own page), worker machines and system information. */
export const ProjectsTelemetryView: React.FC<ProjectsTelemetryViewProps> = ({
  board,
  onRefresh,
  onOpenTask,
  notify,
  initialProject,
  initialSection,
}) => {
  const [section, setSection] = useState<Section>(
    initialSection === "machines" || initialSection === "system" ? initialSection : "projects"
  );
  const [openSlug, setOpenSlug] = useState<string | null>(
    initialProject && board.projects[initialProject] ? initialProject : null
  );
  const [orcaRepos, setOrcaRepos] = useState<OrcaRepo[] | null>(null);
  const [busy, setBusy] = useState(false);

  const counts = useMemo(() => {
    const out: Record<string, { attention: number; working: number; testing: number }> = {};
    for (const t of board.tasks) {
      const c = (out[t.project_slug] ||= { attention: 0, working: 0, testing: 0 });
      const lane = laneOf(t, board.attention?.[t.id]);
      if (lane === "attention") c.attention += 1;
      else if (lane === "working") c.working += 1;
      else if (lane === "testing") c.testing += 1;
    }
    return out;
  }, [board.tasks, board.attention]);

  const connected = useMemo(() => {
    const ids = new Set<string>();
    const paths = new Set<string>();
    for (const p of Object.values(board.projects)) {
      if (p.orca_repo_id) ids.add(p.orca_repo_id);
      if (p.local_path) paths.add(normalizePath(p.local_path));
    }
    return { ids, paths };
  }, [board.projects]);

  const openImport = async () => {
    setBusy(true);
    try {
      const res = await api.getOrcaRepos();
      setOrcaRepos(res.repos);
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const importRepo = async (repo: OrcaRepo) => {
    const slug = repo.displayName.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    const parts = (repo.gitRemoteIdentity?.canonicalKey || "").split("/");
    // An empty host is filled from the studio preset on the server.
    const host = parts[0] || "";
    const gitlabPath = parts.slice(1).join("/");
    setBusy(true);
    try {
      await api.createProject({
        slug,
        name: repo.displayName,
        local_path: repo.path,
        orca_repo_id: repo.id,
        vcs: host.includes("github") ? "github" : "gitlab",
        gitlab_host: host,
        gitlab_path: gitlabPath,
        gitlab_project_id: gitlabPath || repo.displayName,
        default_base_branch: "",
        branch_prefix: "agent/",
        ci_mode: "",
        unity_root: "",
      });
      notify(T.projectAdded(repo.displayName));
      setOrcaRepos(null);
      await onRefresh();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  if (openSlug) {
    return (
      <ProjectPage
        slug={openSlug}
        board={board}
        onBack={() => setOpenSlug(null)}
        onOpenTask={onOpenTask}
        onRefresh={onRefresh}
        notify={notify}
      />
    );
  }

  return (
    <div className="view-stack">
      <div className="page-header">
        <div className="page-title-block">
          <h1>{T.navProjects}</h1>
        </div>
        {section === "projects" && (
          <button className="btn btn-primary btn-sm" onClick={() => void openImport()} disabled={busy}>
            <Download size={14} aria-hidden /> {T.projectImport}
          </button>
        )}
      </div>

      <SegmentedPills<Section>
        options={[
          { value: "projects", label: T.sectionProjects(Object.keys(board.projects).length) },
          { value: "machines", label: T.sectionMachines((board.machines || []).length) },
          { value: "system", label: T.sectionSystem },
        ]}
        value={section}
        onChange={setSection}
      />

      {section === "projects" && (
        <div className="project-grid">
          {Object.entries(board.projects).map(([slug, proj]) => {
            const ptype = inferProjectType(proj);
            const c = counts[slug];
            return (
              <button key={slug} type="button" className="project-tile" onClick={() => setOpenSlug(slug)}>
                <ProjectIcon slug={slug} board={board} size={44} />
                <div className="project-tile-text">
                  <strong>{proj.name}</strong>
                  <span className="muted-text">
                    {ptype === "unity" ? `Unity ${proj.unity_version || "—"}` : projectTypeLabel(ptype)}
                  </span>
                  <span className="project-tile-counts">
                    {c?.attention ? <span className="badge tone-amber badge-xs">{T.countWaiting(c.attention)}</span> : null}
                    {c?.working ? <span className="badge tone-indigo badge-xs">{T.countWorking(c.working)}</span> : null}
                    {c?.testing ? <span className="badge tone-sky badge-xs">{T.countTesting(c.testing)}</span> : null}
                    {!c?.attention && !c?.working && !c?.testing && <span className="muted-text">{T.countIdle}</span>}
                  </span>
                </div>
                <ChevronRight size={16} className="project-tile-chevron" aria-hidden />
              </button>
            );
          })}
        </div>
      )}

      {section === "machines" && (
        <MachinesView board={board} onRefresh={onRefresh} onOpenTask={onOpenTask} notify={notify} />
      )}

      {section === "system" && <SystemSection board={board} notify={notify} />}

      {orcaRepos && (
        <Sheet onClose={() => setOrcaRepos(null)} label={T.projectImport}>
          <div className="row-inline" style={{ justifyContent: "space-between" }}>
            <h3 style={{ margin: 0 }}>
              {T.projectImport} ({orcaRepos.length})
            </h3>
            <SheetCloseButton />
          </div>
          <div style={{ display: "grid", gap: 8, maxHeight: "65dvh", overflowY: "auto" }}>
            {orcaRepos.map((repo) => {
              const added = connected.ids.has(repo.id) || connected.paths.has(normalizePath(repo.path));
              return (
                <div key={repo.id} className="role-row">
                  <div style={{ minWidth: 0 }}>
                    <strong style={{ fontSize: 13.5 }}>{repo.displayName}</strong>
                    <div className="mono muted-text" style={{ fontSize: 11, wordBreak: "break-all" }}>
                      {repo.path}
                    </div>
                  </div>
                  {added ? (
                    <span className="badge tone-emerald">{T.projectConnected}</span>
                  ) : (
                    <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => void importRepo(repo)}>
                      {T.add}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </Sheet>
      )}
    </div>
  );
};

/** Phone access over Tailscale and the agent loop numbers. */
const SystemSection: React.FC<{ board: BoardPayload; notify: (msg: string) => void }> = ({ board, notify }) => {
  const [telemetry, setTelemetry] = useState<TelemetryPayload | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const phoneUrl = board.tailscale.urls.find((u) => u.startsWith("https://")) || board.tailscale.urls[0] || null;

  useEffect(() => {
    api
      .getTelemetry()
      .then((res) => setTelemetry(res.telemetry))
      .catch((ex) => setErr((ex as Error).message));
  }, []);

  return (
    <>
      <div className="surface row-inline" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <div className="row-inline">
          <Smartphone size={18} style={{ color: "var(--brand)" }} aria-hidden />
          <div>
            <div style={{ fontWeight: 600, fontSize: 13.5 }}>{T.phoneTitle}</div>
            <div className="muted-text" style={{ fontSize: 12 }}>
              {T.phoneHint}
            </div>
          </div>
        </div>
        {phoneUrl ? (
          <div className="row-inline">
            <a href={phoneUrl} target="_blank" rel="noreferrer" className="badge tone-indigo mono">
              {phoneUrl}
            </a>
            <button
              className="btn btn-sm"
              aria-label={T.copy}
              onClick={() => {
                void navigator.clipboard?.writeText(phoneUrl).then(() => {
                  setCopied(true);
                  notify(T.phoneCopied);
                  window.setTimeout(() => setCopied(false), 2000);
                });
              }}
            >
              {copied ? <Check size={13} /> : <Copy size={13} />}
            </button>
          </div>
        ) : (
          <span className="badge tone-amber">{T.phoneMissing}</span>
        )}
      </div>

      <div className="surface">
        <div className="surface-head">
          <h3 className="surface-title">{T.loopTitle}</h3>
        </div>
        {telemetry ? (
          <div style={{ display: "grid", gap: 12 }}>
            <div className="stat-grid">
              <div className="stat-tile">
                <div className="stat-num">{telemetry.totals.implement_iterations}</div>
                <div className="stat-lbl">{T.loopImplement}</div>
              </div>
              <div className="stat-tile">
                <div className="stat-num">{telemetry.totals.ci_fix_attempts}</div>
                <div className="stat-lbl">{T.loopCiFix}</div>
              </div>
              <div className="stat-tile">
                <div className="stat-num">{telemetry.totals.review_rounds}</div>
                <div className="stat-lbl">{T.loopReview}</div>
              </div>
            </div>
            {telemetry.recent_runs.slice(0, 8).map((r) => (
              <div key={r.run_id} className="role-row" style={{ padding: "8px 10px" }}>
                <span style={{ fontSize: 12.5 }}>
                  <strong className="mono">{r.task_id}</strong> · {roleLabel(r.role)} (
                  {providerLabel(r.provider, board.providers)})
                </span>
                <span className="badge tone-neutral">
                  {runStatusLabel(r.status)}
                  {r.duration_seconds != null ? ` · ${Math.round(r.duration_seconds / 60)} phút` : ""}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <div className="muted-text">{err ? T.error(err) : T.loading}</div>
        )}
      </div>
    </>
  );
};
