import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowLeft, Copy, ExternalLink, Hammer, Pencil, RefreshCw } from "lucide-react";
import { api } from "../api";
import {
  T,
  formatTime,
  inferProjectType,
  laneLabel,
  laneOf,
  projectTypeLabel,
  stageLabel,
} from "../i18n";
import type { LaneId } from "../i18n";
import type { BoardPayload, ChangeEntry, OverviewBuild, ProjectOverview, Task } from "../types";
import { ProjectIcon } from "./ProjectIcon";
import { ProjectIconEditor } from "./ProjectIconEditor";
import { ProjectSettingsPanel } from "./ProjectSettingsPanel";
import { SegmentedPills } from "./Selectors";

type PageTab = "overview" | "builds" | "settings";

interface ProjectPageProps {
  slug: string;
  board: BoardPayload;
  onBack: () => void;
  onOpenTask: (taskId: string) => void;
  onRefresh: () => Promise<void>;
  notify: (msg: string) => void;
}

const KIND_TONE: Record<string, string> = { feature: "indigo", fix: "amber", sdk: "sky" };

function changelogText(title: string, entries: ChangeEntry[]): string {
  const lines = [title];
  for (const kind of ["feature", "fix", "sdk"] as const) {
    const items = entries.filter((e) => e.kind === kind);
    if (!items.length) continue;
    lines.push("", `${T.changeKindPlural[kind]}:`);
    for (const e of items) lines.push(`- ${e.title}`);
  }
  return lines.join("\n");
}

const ChangeList: React.FC<{ entries: ChangeEntry[]; onOpenTask: (id: string) => void }> = ({ entries, onOpenTask }) => (
  <ul className="change-list">
    {entries.map((e) => (
      <li key={e.id}>
        <span className={`badge badge-xs tone-${KIND_TONE[e.kind] || "neutral"}`}>{T.changeKind[e.kind]}</span>
        <div className="change-text">
          <button type="button" className="change-title" onClick={() => onOpenTask(e.id)} disabled={e.archived}>
            {e.title}
          </button>
          {e.summary && <div className="change-summary">{e.summary}</div>}
        </div>
        <span className="change-meta mono">{e.id}</span>
      </li>
    ))}
  </ul>
);

export const ProjectPage: React.FC<ProjectPageProps> = ({ slug, board, onBack, onOpenTask, onRefresh, notify }) => {
  const project = board.projects[slug];
  const [tab, setTab] = useState<PageTab>("overview");
  const [overview, setOverview] = useState<ProjectOverview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [editIcon, setEditIcon] = useState(false);
  const [busy, setBusy] = useState(false);

  const ptype = inferProjectType(project);
  const isUnity = ptype === "unity";
  const tasks = useMemo(() => board.tasks.filter((t) => t.project_slug === slug), [board.tasks, slug]);
  const runningBuild = (board.builds || []).find((b) => b.project_slug === slug && b.status === "running");

  const load = useCallback(() => {
    setLoading(true);
    api
      .getProjectOverview(slug)
      .then((o) => {
        setOverview(o);
        setErr(null);
      })
      .catch((ex) => setErr((ex as Error).message))
      .finally(() => setLoading(false));
  }, [slug]);

  // Reload when tasks of this project change state (merged, built, confirmed).
  const taskKey = tasks.map((t) => `${t.id}:${t.status}:${t.build_id || ""}`).join(",");
  useEffect(() => {
    load();
  }, [load, taskKey, runningBuild?.id]);

  if (!project) {
    return (
      <div className="view-stack">
        <button type="button" className="link-btn" onClick={onBack}>
          <ArrowLeft size={14} aria-hidden /> {T.projectsBack}
        </button>
        <div className="surface muted-text">{T.projectMissing}</div>
      </div>
    );
  }

  const groups: Array<{ id: LaneId; label: string; items: Task[] }> = (
    ["attention", "working", "testing", "queued"] as LaneId[]
  )
    .filter((id) => isUnity || id !== "testing")
    .map((id) => ({ id, label: laneLabel(id), items: tasks.filter((t) => laneOf(t, board.attention?.[t.id]) === id) }));

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      notify(T.changelogCopied);
    } catch {
      notify(T.error(T.copyFailed));
    }
  };

  const startBuild = async () => {
    setBusy(true);
    try {
      await api.startBuild(slug);
      notify(T.buildStarted(project.name));
      await onRefresh();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  // Live counts follow the board's lanes (a waiting chat counts as "Cần bạn").
  const laneCount = (id: LaneId) => groups.find((g) => g.id === id)?.items.length ?? 0;
  const stats = overview?.stats;
  const latestBuild = overview?.builds.find((b) => b.status === "succeeded");

  const renderBuild = (b: OverviewBuild) => (
    <article key={b.id} className="build-card">
      <header className="build-card-head">
        <div>
          <div className="build-version">{b.version || b.id}</div>
          <div className="muted-text build-sub">
            {formatTime(b.started_at)}
            {b.branch && (
              <>
                {" · "}
                <code className="mono">{b.branch}</code>
              </>
            )}
            {b.commit_sha && <span className="mono"> @ {b.commit_sha.slice(0, 9)}</span>}
          </div>
        </div>
        <span className={`badge ${T.buildTone[b.status] || "tone-neutral"}`}>
          {b.status === "succeeded" && b.confirmed_at ? T.buildConfirmed : T.buildStatus[b.status] || b.status}
        </span>
      </header>
      {b.error && <div className="inline-error">{b.error}</div>}
      {b.tasks.length > 0 ? (
        <>
          <ChangeList entries={b.tasks} onOpenTask={onOpenTask} />
          <button
            type="button"
            className="link-btn"
            onClick={() => void copy(changelogText(`${project.name} ${b.version || b.id}`, b.tasks))}
          >
            <Copy size={13} aria-hidden /> {T.copyChangelog}
          </button>
        </>
      ) : (
        <div className="muted-text">{T.buildNoTasks}</div>
      )}
    </article>
  );

  return (
    <div className="view-stack">
      <button type="button" className="link-btn" onClick={onBack}>
        <ArrowLeft size={14} aria-hidden /> {T.projectsBack}
      </button>

      <header className="project-hero">
        <button type="button" className="project-hero-icon" onClick={() => setEditIcon(true)} title={T.iconTitle}>
          <ProjectIcon slug={slug} board={board} size={64} />
          <span className="project-hero-icon-edit" aria-hidden>
            <Pencil size={12} />
          </span>
        </button>
        <div className="project-hero-text">
          <h1>{project.name}</h1>
          <div className="muted-text">
            {isUnity ? `Unity ${project.unity_version || "—"}` : projectTypeLabel(ptype)}
            {" · "}
            {T.projectBaseBranchShort} <code className="mono">{project.default_base_branch}</code>
            {latestBuild && (
              <>
                {" · "}
                {T.projectLatestBuild} {latestBuild.version || latestBuild.id}
              </>
            )}
          </div>
        </div>
      </header>

      <SegmentedPills<PageTab>
        options={[
          { value: "overview", label: T.projectTabOverview },
          { value: "builds", label: isUnity ? T.projectTabBuilds : T.projectTabChangelog },
          { value: "settings", label: T.projectTabSettings },
        ]}
        value={tab}
        onChange={setTab}
      />

      {err && tab !== "settings" && <div className="inline-error">{T.error(err)}</div>}

      {tab === "overview" && (
        <>
          <div className="stat-grid">
            <div className="stat-tile">
              <div className="stat-num">{laneCount("attention")}</div>
              <div className="stat-lbl">{T.statWaiting}</div>
            </div>
            <div className="stat-tile">
              <div className="stat-num">{laneCount("working")}</div>
              <div className="stat-lbl">{T.statActive}</div>
            </div>
            {isUnity && (
              <div className="stat-tile">
                <div className="stat-num">{laneCount("testing")}</div>
                <div className="stat-lbl">{T.statTesting}</div>
              </div>
            )}
            <div className="stat-tile">
              <div className="stat-num">{stats?.merged_week ?? "—"}</div>
              <div className="stat-lbl">{T.statMergedWeek}</div>
            </div>
          </div>

          {groups.every((g) => g.items.length === 0) ? (
            <div className="surface muted-text">{T.projectNoLiveTasks}</div>
          ) : (
            groups
              .filter((g) => g.items.length > 0)
              .map((g) => (
                <section key={g.id} className="surface">
                  <div className="surface-head">
                    <h3 className="surface-title">
                      {g.label} ({g.items.length})
                    </h3>
                  </div>
                  <ul className="task-mini-list">
                    {g.items.map((t) => (
                      <li key={t.id}>
                        <button type="button" onClick={() => onOpenTask(t.id)}>
                          <span className="mono task-mini-id">{t.id}</span>
                          <span className="task-mini-title">{t.title}</span>
                          <span className="task-mini-stage">
                            {stageLabel(t, board.attention?.[t.id], board.wait_reasons, [], board.providers)}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              ))
          )}

          {overview && (overview.unbuilt.length > 0 || overview.builds.length > 0 || overview.merged_by_day.length > 0) && (
            <section className="surface">
              <div className="surface-head">
                <h3 className="surface-title">{T.recentChanges}</h3>
                <button type="button" className="link-btn" onClick={() => setTab("builds")}>
                  {T.seeAll}
                </button>
              </div>
              <ChangeList
                entries={[
                  ...overview.unbuilt,
                  ...overview.builds.flatMap((b) => b.tasks),
                  ...overview.merged_by_day.flatMap((d) => d.tasks),
                ]
                  .sort((a, b) => (b.merged_at || "").localeCompare(a.merged_at || ""))
                  .slice(0, 6)}
                onOpenTask={onOpenTask}
              />
            </section>
          )}
        </>
      )}

      {tab === "builds" && (
        <>
          <div className="row-inline" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
            <span className="muted-text">{isUnity ? T.buildsHint : T.changelogHint}</span>
            <span className="row-inline">
              <button type="button" className="btn btn-sm btn-ghost" disabled={loading} onClick={load}>
                <RefreshCw size={13} className={loading ? "spin" : ""} aria-hidden /> {T.reload}
              </button>
              {isUnity && (
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={busy || Boolean(runningBuild)}
                  onClick={() => void startBuild()}
                >
                  <Hammer size={13} aria-hidden /> {runningBuild ? T.buildBusy : T.buildNew}
                </button>
              )}
            </span>
          </div>

          {isUnity && overview && overview.unbuilt.length > 0 && (
            <article className="build-card build-card-pending">
              <header className="build-card-head">
                <div>
                  <div className="build-version">{T.unbuiltTitle}</div>
                  <div className="muted-text build-sub">{T.unbuiltHint}</div>
                </div>
                <span className="badge tone-amber">{overview.unbuilt.length}</span>
              </header>
              <ChangeList entries={overview.unbuilt} onOpenTask={onOpenTask} />
              <button
                type="button"
                className="link-btn"
                onClick={() => void copy(changelogText(`${project.name} (${T.unbuiltTitle})`, overview.unbuilt))}
              >
                <Copy size={13} aria-hidden /> {T.copyChangelog}
              </button>
            </article>
          )}

          {overview?.builds.map(renderBuild)}

          {overview?.merged_by_day.map((d) => (
            <article key={d.day} className="build-card">
              <header className="build-card-head">
                <div className="build-version">{d.day ? formatDay(d.day) : T.unknownDay}</div>
                <span className="badge tone-neutral">{d.tasks.length}</span>
              </header>
              <ChangeList entries={d.tasks} onOpenTask={onOpenTask} />
            </article>
          ))}

          {overview &&
            overview.builds.length === 0 &&
            overview.unbuilt.length === 0 &&
            overview.merged_by_day.length === 0 && <div className="surface muted-text">{T.noChangesYet}</div>}
          {!overview && !err && <div className="surface muted-text">{T.loading}</div>}
        </>
      )}

      {tab === "settings" && (
        <ProjectSettingsPanel key={slug} slug={slug} project={project} onSaved={onRefresh} notify={notify} />
      )}

      {editIcon && (
        <ProjectIconEditor
          slug={slug}
          board={board}
          onClose={() => setEditIcon(false)}
          onChanged={onRefresh}
          notify={notify}
        />
      )}
      {project.gitlab_host && project.gitlab_path && (
        <a
          className="link-btn"
          href={`https://${project.gitlab_host}/${project.gitlab_path}`}
          target="_blank"
          rel="noreferrer"
        >
          <ExternalLink size={13} aria-hidden /> {T.openGitlab}
        </a>
      )}
    </div>
  );
};

function formatDay(day: string): string {
  const d = new Date(`${day}T00:00:00`);
  if (Number.isNaN(d.getTime())) return day;
  return d.toLocaleDateString("vi-VN", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" });
}

