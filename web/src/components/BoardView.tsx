import React, { useCallback, useMemo, useState } from "react";
import { Archive, ExternalLink, Lock, Search } from "lucide-react";
import { api } from "../api";
import { readStorage, useNow, writeStorage } from "../hooks";
import {
  STATUS_META,
  T,
  WORKSPACES,
  buildLabel,
  ciStatusLabel,
  durationSince,
  isMerged,
  isTesting,
  laneOf,
  lanesFor,
  priorityMeta,
  stageLabel,
  workspaceLabel,
  workspaceOf,
  type LaneId,
} from "../i18n";
import { ProjectIcon } from "./ProjectIcon";
import type { BoardPayload, Task, Workspace } from "../types";
import { BuildConfirmSheet } from "./BuildConfirmSheet";
import { BuildLogSheet } from "./BuildLogSheet";
import { QuickAdd, type QuickDraft } from "./QuickAdd";
import { TestingLane, type CardOptions } from "./TestingLane";

interface BoardViewProps {
  board: BoardPayload;
  draft: QuickDraft;
  onDraftChange: (next: QuickDraft) => void;
  notify: (msg: string) => void;
  onRefresh: () => void;
  onOpenTask: (taskId: string) => void;
}

type DropTarget = "todo" | "backlog" | "working" | "attention" | "done";

const DONE_PAGE = 20;
const WORKSPACE_KEY = "agent-hq-board-workspace";
const HIDDEN_FAILED_KEY = "agent-hq-hidden-failed-builds";

function storedWorkspace(): Workspace {
  const v = readStorage<string>(WORKSPACE_KEY, "unity");
  return WORKSPACES.some((w) => w.id === v) ? (v as Workspace) : "unity";
}

export const BoardView: React.FC<BoardViewProps> = ({
  board,
  draft,
  onDraftChange,
  notify,
  onRefresh,
  onOpenTask,
}) => {
  const now = useNow(30000);
  const [search, setSearch] = useState("");
  const [workspace, setWorkspace] = useState<Workspace>(storedWorkspace);
  const [projectFilterRaw, setProjectFilter] = useState("all");
  const [doneLimit, setDoneLimit] = useState(DONE_PAGE);
  const [mobileLaneRaw, setMobileLane] = useState<LaneId>(() =>
    Object.keys(board.attention || {}).length > 0 ? "attention" : "working"
  );
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState<DropTarget | null>(null);
  const [bugDrafts, setBugDrafts] = useState<Record<string, string>>({});
  const [hiddenFailed, setHiddenFailed] = useState<string[]>(() => readStorage<string[]>(HIDDEN_FAILED_KEY, []));
  const [confirmBuildId, setConfirmBuildId] = useState<string | null>(null);
  const [logBuildId, setLogBuildId] = useState<string | null>(null);
  const [archiving, setArchiving] = useState(false);

  const taskById = useMemo(() => new Map(board.tasks.map((t) => [t.id, t])), [board.tasks]);
  const wsOf = useCallback((slug: string) => workspaceOf(slug, board), [board]);

  const wsProjects = useMemo(
    () => Object.keys(board.projects).filter((slug) => wsOf(slug) === workspace),
    [board.projects, wsOf, workspace]
  );
  // A project filter from another workspace means "all" here.
  const projectFilter = wsProjects.includes(projectFilterRaw) ? projectFilterRaw : "all";
  const lanes = lanesFor(workspace);
  const mobileLane = lanes.some((l) => l.id === mobileLaneRaw) ? mobileLaneRaw : "working";

  const wsCounts = useMemo(() => {
    const counts: Record<Workspace, number> = { unity: 0, web: 0, app: 0 };
    for (const t of board.tasks) counts[wsOf(t.project_slug)] += 1;
    return counts;
  }, [board.tasks, wsOf]);

  const chooseWorkspace = (ws: Workspace) => {
    setWorkspace(ws);
    writeStorage(WORKSPACE_KEY, ws);
  };

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return board.tasks.filter((t) => {
      if (wsOf(t.project_slug) !== workspace) return false;
      if (projectFilter !== "all" && t.project_slug !== projectFilter) return false;
      if (q && !t.title.toLowerCase().includes(q) && !t.id.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [board.tasks, projectFilter, search, workspace, wsOf]);

  const byLane = useMemo(() => {
    const map: Record<LaneId, Task[]> = { queued: [], working: [], attention: [], testing: [], done: [] };
    for (const t of filtered) map[laneOf(t, board.attention?.[t.id])].push(t);
    const byPriority = (a: Task, b: Task) =>
      b.priority - a.priority || a.created_at.localeCompare(b.created_at);
    map.queued.sort(byPriority);
    map.working.sort((a, b) => Number(Boolean(b.active_run_id)) - Number(Boolean(a.active_run_id)) || byPriority(a, b));
    map.attention.sort((a, b) =>
      (board.attention[a.id]?.since || a.updated_at).localeCompare(board.attention[b.id]?.since || b.updated_at)
    );
    map.testing.sort((a, b) => (a.merged_at || a.updated_at).localeCompare(b.merged_at || b.updated_at));
    map.done.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    return map;
  }, [filtered, board.attention]);

  const buildById = useMemo(() => new Map((board.builds || []).map((b) => [b.id, b])), [board.builds]);

  // A dependency that is merged, or no longer on the board (archived), is met.
  const unmetDeps = (t: Task) =>
    (t.depends_on || []).filter((id) => {
      const dep = taskById.get(id);
      return dep !== undefined && !isMerged(dep.status);
    });

  /** Merged tasks under test can only be completed by a drag. */
  const canDrop = (task: Task | undefined, target: DropTarget) =>
    !task || !isTesting(task.status) || target === "done";

  const handleDrop = async (target: DropTarget) => {
    const task = draggingId ? taskById.get(draggingId) : undefined;
    setDraggingId(null);
    setDragOver(null);
    if (!task) return;
    const lane = laneOf(task, board.attention?.[task.id]);
    try {
      if (isTesting(task.status)) {
        if (target !== "done" || !window.confirm(T.confirmCompleteMerged(task.id))) return;
        await api.moveTask(task.id, "done");
        notify(T.moved(task.id, STATUS_META.done.label));
        onRefresh();
        return;
      }
      if ((target === "todo" || target === "backlog") && (task.status === "todo" || task.status === "backlog")) {
        if (task.status === target) return;
        await api.moveTask(task.id, target);
        notify(T.moved(task.id, STATUS_META[target].label));
        onRefresh();
        return;
      }
      if (target === "done" && task.status === "ready_for_human") {
        const merge = board.attention?.[task.id]?.actions.find((a) => a.id === "merge");
        if (!window.confirm(merge?.confirm || T.confirmMerge(task.mr_iid, task.id))) return;
        await api.resolveTask(task.id, { action: "merge" });
        notify(T.resolved(merge?.label || "Merge", task.id));
        onRefresh();
        return;
      }
      const sameLane = target === lane || (lane === "queued" && (target === "todo" || target === "backlog"));
      if (!sameLane) notify(T.dropNotAllowed);
    } catch (ex) {
      notify(T.error((ex as Error).message));
    }
  };

  const dropProps = (target: DropTarget) => ({
    onDragOver: (e: React.DragEvent) => {
      if (!draggingId || !canDrop(taskById.get(draggingId), target)) return;
      e.preventDefault();
      if (dragOver !== target) setDragOver(target);
    },
    onDragLeave: (e: React.DragEvent) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null) && dragOver === target) setDragOver(null);
    },
    onDrop: (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      void handleDrop(target);
    },
  });

  const setBugDraft = useCallback((taskId: string, text: string | null) => {
    setBugDrafts((prev) => {
      const next = { ...prev };
      if (text === null) delete next[taskId];
      else next[taskId] = text;
      return next;
    });
  }, []);

  const hideFailedBuild = useCallback((buildId: string) => {
    setHiddenFailed((prev) => {
      const next = [...prev.filter((id) => id !== buildId), buildId].slice(-50);
      writeStorage(HIDDEN_FAILED_KEY, next);
      return next;
    });
  }, []);

  const archiveOne = async (task: Task) => {
    try {
      const res = await api.archive({ task_ids: [task.id] });
      notify(T.archived(res.archived.length));
      onRefresh();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    }
  };

  const archiveAll = async () => {
    const doneCount = board.tasks.filter(
      (t) =>
        t.status === "done" &&
        wsOf(t.project_slug) === workspace &&
        (projectFilter === "all" || t.project_slug === projectFilter)
    ).length;
    if (doneCount === 0) return;
    const scope =
      projectFilter === "all" ? workspaceLabel(workspace) : board.projects[projectFilter]?.name || projectFilter;
    if (!window.confirm(T.confirmArchiveAll(doneCount, scope))) return;
    setArchiving(true);
    try {
      const res = await api.archive(
        projectFilter === "all" ? { workspace } : { workspace, project_slug: projectFilter }
      );
      notify(T.archived(res.archived.length));
      onRefresh();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setArchiving(false);
    }
  };

  // Only worker machines are named; the main machine is the default.
  const machineName = (t: Task): string | null => {
    if (!t.machine || !t.worktree_selector) return null;
    const m = (board.machines || []).find((x) => x.name === t.machine);
    return m && m.environment ? m.display_name : null;
  };

  const renderCard = (t: Task, opts: CardOptions = {}) => {
    const att = board.attention?.[t.id];
    const deps = isMerged(t.status) ? [] : unmetDeps(t);
    const stage = stageLabel(t, att, board.wait_reasons, deps, board.providers);
    const lane = laneOf(t, att);
    const tone = lane === "attention" ? "amber" : t.active_run_id ? "indigo" : "neutral";
    const pm = t.priority !== 0 ? priorityMeta(t.priority) : null;
    const draggable = opts.draggable ?? true;
    const build = t.status === "done" && t.build_id ? buildById.get(t.build_id) : undefined;
    const showFoot = Boolean(t.mr_url) || t.status === "done";
    return (
      <div
        key={t.id}
        className={`kanban-card ${draggingId === t.id ? "dragging" : ""}`}
        role="button"
        tabIndex={0}
        draggable={draggable}
        onDragStart={(e) => {
          setDraggingId(t.id);
          e.dataTransfer.setData("text/plain", t.id);
          e.dataTransfer.effectAllowed = "move";
        }}
        onDragEnd={() => {
          setDraggingId(null);
          setDragOver(null);
        }}
        onClick={() => onOpenTask(t.id)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onOpenTask(t.id);
          }
        }}
      >
        <div className="card-row-top">
          <div className="card-row-left">
            <ProjectIcon slug={t.project_slug} board={board} size={18} />
            <span className="card-id mono">{t.id}</span>
            {projectFilter === "all" && !opts.hideProject && (
              <span className="card-project">{board.projects[t.project_slug]?.name || t.project_slug}</span>
            )}
          </div>
          <span className="row-inline">
            {machineName(t) && <span className="badge tone-neutral badge-xs">{machineName(t)}</span>}
            {pm && <span className={`badge tone-${pm.tone} badge-xs`}>{pm.label}</span>}
          </span>
        </div>
        <div className="card-title">{t.title}</div>
        <div className={`card-stage text-${tone}`} title={stage}>
          {deps.length > 0 && !att ? (
            <Lock size={11} aria-hidden />
          ) : (
            <span className={`status-dot ${t.active_run_id ? "pulse" : ""}`} />
          )}
          <span className="card-stage-text">{stage}</span>
          {t.active_started_at && t.active_run_id && (
            <span className="card-time">· {T.runningFor(durationSince(t.active_started_at, now))}</span>
          )}
        </div>
        {showFoot && (
          <div className="card-row-foot">
            <span className="row-inline">
              {t.mr_url && (
                <a
                  href={t.mr_url}
                  target="_blank"
                  rel="noreferrer"
                  className="badge tone-emerald card-link"
                  onClick={(e) => e.stopPropagation()}
                  title={ciStatusLabel(t.last_pipeline_status)}
                >
                  MR !{t.mr_iid} <ExternalLink size={10} aria-hidden />
                </a>
              )}
              {t.status === "done" && t.build_id && (build || board.build_versions?.[t.build_id]) && (
                <span className="badge tone-sky badge-xs">
                  {T.buildVersion(build ? buildLabel(build) : board.build_versions![t.build_id]!)}
                </span>
              )}
            </span>
            {t.status === "done" && (
              <button
                type="button"
                className="btn btn-sm btn-ghost card-archive"
                title={T.archive}
                onClick={(e) => {
                  e.stopPropagation();
                  void archiveOne(t);
                }}
                onKeyDown={(e) => e.stopPropagation()}
              >
                <Archive size={13} aria-hidden /> {T.archive}
              </button>
            )}
          </div>
        )}
        {opts.footer}
      </div>
    );
  };

  const archiveAllButton = (
    <button
      type="button"
      className="btn btn-sm btn-ghost"
      disabled={archiving || byLane.done.length === 0}
      onClick={() => void archiveAll()}
    >
      <Archive size={13} aria-hidden /> {T.archiveAll}
    </button>
  );

  const renderLaneBody = (laneId: LaneId, desktop: boolean) => {
    const items = byLane[laneId];
    if (laneId === "queued") {
      const todo = items.filter((t) => t.status === "todo");
      const backlog = items.filter((t) => t.status === "backlog");
      return (
        <>
          {(
            [
              ["todo", T.laneTodo, todo],
              ["backlog", T.laneBacklog, backlog],
            ] as const
          ).map(([target, label, list]) => (
            <div
              key={target}
              className={`lane-zone ${desktop && dragOver === target ? "drag-over" : ""}`}
              {...(desktop ? dropProps(target) : {})}
            >
              <div className="lane-zone-head">
                {label} <span className="lane-count">{list.length}</span>
              </div>
              {list.length === 0 ? <div className="lane-empty">{T.laneEmpty}</div> : list.map((t) => renderCard(t))}
            </div>
          ))}
        </>
      );
    }
    if (laneId === "testing") {
      return (
        <TestingLane
          board={board}
          tasks={items}
          projectSlugs={
            projectFilter === "all"
              ? Array.from(new Set([...wsProjects, ...items.map((t) => t.project_slug)]))
              : [projectFilter]
          }
          now={now}
          renderCard={renderCard}
          bugDrafts={bugDrafts}
          onBugDraft={setBugDraft}
          hiddenFailedBuilds={hiddenFailed}
          onHideFailedBuild={hideFailedBuild}
          onConfirmBuild={setConfirmBuildId}
          onShowLog={setLogBuildId}
          notify={notify}
          onRefresh={onRefresh}
        />
      );
    }
    const shown = laneId === "done" ? items.slice(0, doneLimit) : items;
    return (
      <>
        {laneId === "done" && !desktop && items.length > 0 && <div className="row-end">{archiveAllButton}</div>}
        {shown.length === 0 ? <div className="lane-empty">{T.laneEmpty}</div> : shown.map((t) => renderCard(t))}
        {laneId === "done" && items.length > doneLimit && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setDoneLimit((n) => n + DONE_PAGE)}>
            {T.doneMore(items.length - doneLimit)}
          </button>
        )}
      </>
    );
  };

  const confirmBuild = confirmBuildId ? buildById.get(confirmBuildId) : undefined;
  const confirmTasks = confirmBuildId
    ? board.tasks.filter((t) => t.status === "in_build" && t.build_id === confirmBuildId)
    : [];
  const confirmSlug = confirmBuild?.project_slug || confirmTasks[0]?.project_slug || "";
  const logBuild = logBuildId ? buildById.get(logBuildId) : undefined;

  return (
    <div className="view-stack">
      <div className="page-header">
        <div className="page-title-block">
          <h1>{T.boardTitle}</h1>
        </div>
        <div className="page-controls">
          <div className="search-wrap">
            <Search size={14} className="search-icon" aria-hidden />
            <input
              className="input search-input"
              placeholder={T.searchPlaceholder}
              aria-label={T.searchPlaceholder}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <select
            className="select"
            value={projectFilter}
            onChange={(e) => setProjectFilter(e.target.value)}
            aria-label={T.allProjects}
          >
            <option value="all">{T.allProjects}</option>
            {wsProjects.map((slug) => (
              <option key={slug} value={slug}>
                {board.projects[slug]?.name || slug}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="segmented workspace-tabs" role="tablist" aria-label={T.workspaceTabs}>
        {WORKSPACES.map((w) => (
          <button
            key={w.id}
            type="button"
            role="tab"
            aria-selected={workspace === w.id}
            className={`seg-btn ${workspace === w.id ? "active" : ""}`}
            onClick={() => chooseWorkspace(w.id)}
          >
            {w.label} <span className="ws-count">{wsCounts[w.id]}</span>
          </button>
        ))}
      </div>

      <QuickAdd board={board} draft={draft} onDraftChange={onDraftChange} notify={notify} onCreated={onRefresh} />

      <div className="mobile-board">
        <div className="mobile-pills" role="tablist">
          {lanes.map((lane) => (
            <button
              key={lane.id}
              type="button"
              role="tab"
              aria-selected={mobileLane === lane.id}
              className={`mobile-pill ${mobileLane === lane.id ? "active" : ""}`}
              onClick={() => setMobileLane(lane.id)}
            >
              <span>{lane.label}</span>
              <span className={`badge tone-${lane.tone}`}>{byLane[lane.id].length}</span>
            </button>
          ))}
        </div>
        <div className="cards-stack">{renderLaneBody(mobileLane, false)}</div>
      </div>

      <div className="desktop-board">
        <div className={`lanes-grid ${lanes.length === 5 ? "lanes-5" : ""}`}>
          {lanes.map((lane) => (
            <div
              key={lane.id}
              className={`lane ${dragOver === lane.id ? "drag-over" : ""}`}
              {...(lane.id === "queued" || lane.id === "testing" ? {} : dropProps(lane.id))}
            >
              <div className="lane-head">
                <span className="lane-title">
                  <span className="status-dot" style={{ color: `var(--${lane.tone}-fg)` }} />
                  {lane.label}
                </span>
                <span className="row-inline">
                  {lane.id === "done" && byLane.done.length > 0 && archiveAllButton}
                  <span className="lane-count">{byLane[lane.id].length}</span>
                </span>
              </div>
              {renderLaneBody(lane.id, true)}
            </div>
          ))}
        </div>
      </div>

      {confirmBuildId && (
        <BuildConfirmSheet
          key={confirmBuildId}
          buildId={confirmBuildId}
          label={confirmBuild ? buildLabel(confirmBuild) : confirmBuildId}
          projectName={board.projects[confirmSlug]?.name || confirmSlug}
          tasks={confirmTasks}
          onClose={() => setConfirmBuildId(null)}
          onConfirmed={(done, reopened) => {
            notify(T.confirmDone(done.length, reopened.length));
            onRefresh();
          }}
        />
      )}
      {logBuildId && (
        <BuildLogSheet
          key={logBuildId}
          buildId={logBuildId}
          label={logBuild ? buildLabel(logBuild) : logBuildId}
          onClose={() => setLogBuildId(null)}
        />
      )}
    </div>
  );
};
