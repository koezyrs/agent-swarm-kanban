import React, { useMemo, useState } from "react";
import { AlertTriangle, Download, FileText, Hammer } from "lucide-react";
import { api } from "../api";
import { T, buildLabel, durationSince, shortTime } from "../i18n";
import type { BoardPayload, Build, Task } from "../types";

export interface CardOptions {
  footer?: React.ReactNode;
  draggable?: boolean;
  hideProject?: boolean;
}

interface TestingLaneProps {
  board: BoardPayload;
  /** Merged Unity tasks under test, already filtered by project and search. */
  tasks: Task[];
  /** Projects of the Unity workspace that pass the project filter. */
  projectSlugs: string[];
  now: number;
  renderCard: (task: Task, opts: CardOptions) => React.ReactNode;
  /** Open "Lỗi" forms by task id. Kept by the board so typed text survives refreshes. */
  bugDrafts: Record<string, string>;
  onBugDraft: (taskId: string, text: string | null) => void;
  hiddenFailedBuilds: string[];
  onHideFailedBuild: (buildId: string) => void;
  onConfirmBuild: (buildId: string) => void;
  onShowLog: (buildId: string) => void;
  notify: (msg: string) => void;
  onRefresh: () => void;
}

interface ProjectGroup {
  slug: string;
  name: string;
  onUnity: Task[];
  builds: Array<{ build: Build; tasks: Task[] }>;
  running: Build | null;
  failed: Build | null;
}

/** A build the board did not list (should not happen): enough to show and confirm it. */
function placeholderBuild(id: string, slug: string): Build {
  return {
    id,
    project_slug: slug,
    status: "succeeded",
    branch: null,
    commit_sha: null,
    dirty_files: [],
    version: null,
    output_path: null,
    error: null,
    started_at: "",
    finished_at: null,
    confirmed_at: null,
  };
}

/** "Đang test" lane of the Unity workspace: merged tasks grouped by project and build. */
export const TestingLane: React.FC<TestingLaneProps> = ({
  board,
  tasks,
  projectSlugs,
  now,
  renderCard,
  bugDrafts,
  onBugDraft,
  hiddenFailedBuilds,
  onHideFailedBuild,
  onConfirmBuild,
  onShowLog,
  notify,
  onRefresh,
}) => {
  const [opBusy, setOpBusy] = useState<Record<string, "build" | "pull" | undefined>>({});
  const [opErr, setOpErr] = useState<Record<string, string | undefined>>({});

  const builds = useMemo(() => board.builds || [], [board.builds]);
  const runningBuild = builds.find((b) => b.status === "running") || null;
  const projectName = (slug: string) => board.projects[slug]?.name || slug;

  const groups = useMemo(() => {
    const out: ProjectGroup[] = [];
    for (const slug of projectSlugs) {
      const own = builds.filter((b) => b.project_slug === slug);
      const mine = tasks.filter((t) => t.project_slug === slug);
      const running = own.find((b) => b.status === "running") || null;
      // Only the newest finished build can show a failure; a later build replaces it.
      const newestDone = own.find((b) => b.status !== "running");
      const failed =
        newestDone?.status === "failed" && !hiddenFailedBuilds.includes(newestDone.id) ? newestDone : null;

      const buildList: Build[] = own.filter((b) => b.status === "succeeded" && !b.confirmed_at);
      for (const t of mine) {
        if (t.status === "in_build" && t.build_id && !buildList.some((b) => b.id === t.build_id)) {
          buildList.push(placeholderBuild(t.build_id, slug));
        }
      }
      const groupBuilds = buildList.map((build) => ({
        build,
        tasks: mine.filter((t) => t.status === "in_build" && t.build_id === build.id),
      }));
      const onUnity = mine.filter((t) => t.status === "unity_test");
      if (onUnity.length === 0 && groupBuilds.length === 0 && !running && !failed) continue;
      const name = board.projects[slug]?.name || slug;
      out.push({ slug, name, onUnity, builds: groupBuilds, running, failed });
    }
    return out.sort((a, b) => a.name.localeCompare(b.name));
  }, [projectSlugs, builds, tasks, hiddenFailedBuilds, board.projects]);

  const startBuild = async (slug: string) => {
    setOpBusy((prev) => ({ ...prev, [slug]: "build" }));
    setOpErr((prev) => ({ ...prev, [slug]: undefined }));
    try {
      await api.startBuild(slug);
      notify(T.buildStarted(projectName(slug)));
      onRefresh();
    } catch (ex) {
      setOpErr((prev) => ({ ...prev, [slug]: (ex as Error).message }));
    } finally {
      setOpBusy((prev) => ({ ...prev, [slug]: undefined }));
    }
  };

  const pull = async (slug: string) => {
    setOpBusy((prev) => ({ ...prev, [slug]: "pull" }));
    setOpErr((prev) => ({ ...prev, [slug]: undefined }));
    try {
      await api.pullProject(slug);
      notify(T.pullStarted(projectName(slug)));
      onRefresh();
    } catch (ex) {
      setOpErr((prev) => ({ ...prev, [slug]: (ex as Error).message }));
    } finally {
      setOpBusy((prev) => ({ ...prev, [slug]: undefined }));
    }
  };

  const card = (t: Task) =>
    renderCard(t, {
      hideProject: true,
      draggable: bugDrafts[t.id] === undefined,
      footer: (
        <TestActions
          task={t}
          draft={bugDrafts[t.id]}
          onDraft={(text) => onBugDraft(t.id, text)}
          notify={notify}
          onRefresh={onRefresh}
        />
      ),
    });

  if (groups.length === 0) return <div className="lane-empty">{T.laneEmpty}</div>;

  return (
    <>
      {groups.map((g) => {
        const pullOp = board.project_ops?.[g.slug]?.pull;
        const pullRunning = pullOp?.status === "running";
        const busyElsewhere = runningBuild && runningBuild.project_slug !== g.slug ? runningBuild : null;
        return (
          <section key={g.slug} className="test-project" aria-label={g.name}>
            <div className="lane-zone">
              <div className="lane-zone-head">
                <span className="zone-title">
                  {g.name} · {T.testOnUnity}
                </span>
                <span className="lane-count">{g.onUnity.length}</span>
              </div>
              <div className="zone-tools">
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={Boolean(runningBuild) || Boolean(opBusy[g.slug])}
                  title={busyElsewhere ? T.buildBusyBy(projectName(busyElsewhere.project_slug)) : undefined}
                  onClick={() => void startBuild(g.slug)}
                >
                  <Hammer size={13} aria-hidden />
                  {opBusy[g.slug] === "build" ? T.makingBuild : T.makeBuild}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={pullRunning || Boolean(opBusy[g.slug])}
                  onClick={() => void pull(g.slug)}
                >
                  <Download size={13} aria-hidden />
                  {pullRunning || opBusy[g.slug] === "pull" ? T.pulling : T.pullCode}
                </button>
              </div>
              {busyElsewhere && (
                <div className="zone-note">{T.buildBusyBy(projectName(busyElsewhere.project_slug))}</div>
              )}
              {opErr[g.slug] && (
                <div className="inline-error" role="alert">
                  {opErr[g.slug]}
                </div>
              )}
              {pullOp && (pullOp.status === "running" || pullOp.status === "failed") && (
                <div className={`zone-note ${pullOp.status === "failed" ? "is-error" : ""}`} role="status">
                  {pullOp.status === "running" && <span className="status-dot pulse" />}
                  <span>{pullOp.message}</span>
                </div>
              )}
              {g.running && (
                <div className="zone-note" role="status">
                  <span className="status-dot pulse" />
                  <span>{T.buildRunning(g.name, durationSince(g.running.started_at, now))}</span>
                  <button type="button" className="link-btn" onClick={() => onShowLog(g.running!.id)}>
                    {T.viewLog}
                  </button>
                </div>
              )}
              {g.failed && (
                <div className="callout callout-rose build-failed" role="alert">
                  <strong className="row-inline small-text">
                    <AlertTriangle size={13} aria-hidden />
                    {T.buildFailed} · {T.testBuildTitle(buildLabel(g.failed))}
                    {g.failed.finished_at ? ` · ${shortTime(g.failed.finished_at)}` : ""}
                  </strong>
                  <span className="small-text">{g.failed.error || T.buildFailedNoError}</span>
                  <div className="row-wrap">
                    <button type="button" className="btn btn-sm" onClick={() => onShowLog(g.failed!.id)}>
                      <FileText size={13} aria-hidden /> {T.viewLog}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      onClick={() => onHideFailedBuild(g.failed!.id)}
                    >
                      {T.buildHide}
                    </button>
                  </div>
                </div>
              )}
              {g.onUnity.map(card)}
            </div>

            {g.builds.map(({ build, tasks: inBuild }) => {
              const when = shortTime(build.finished_at || build.started_at);
              return (
                <div key={build.id} className="lane-zone">
                  <div className="lane-zone-head">
                    <span className="zone-title">
                      {T.testBuildTitle(buildLabel(build))}
                      {when ? ` · ${when}` : ""}
                    </span>
                    <span className="lane-count">{inBuild.length}</span>
                    {build.dirty_files.length > 0 && (
                      <span className="badge tone-amber badge-xs" title={T.dirtyTitle(build.dirty_files)}>
                        {T.dirtyBadge}
                      </span>
                    )}
                  </div>
                  <div className="zone-tools">
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => onConfirmBuild(build.id)}>
                      {T.confirmBuild}
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => onShowLog(build.id)}>
                      <FileText size={13} aria-hidden /> {T.viewLog}
                    </button>
                  </div>
                  {inBuild.length === 0 ? <div className="lane-empty">{T.buildEmpty}</div> : inBuild.map(card)}
                </div>
              );
            })}
          </section>
        );
      })}
    </>
  );
};

interface TestActionsProps {
  task: Task;
  /** Text of the open "Lỗi" form; undefined when the form is closed. */
  draft: string | undefined;
  onDraft: (text: string | null) => void;
  notify: (msg: string) => void;
  onRefresh: () => void;
}

/** Buttons on a card under test: "Ổn" / "Lỗi" in a build, "Báo lỗi" on Unity. */
const TestActions: React.FC<TestActionsProps> = ({ task, draft, onDraft, notify, onRefresh }) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const send = async (ok: boolean) => {
    setBusy(true);
    setErr(null);
    try {
      if (ok) {
        await api.resolveTask(task.id, { action: "build_ok" });
        notify(T.testOkDone(task.id));
      } else {
        await api.resolveTask(task.id, { action: "build_failed", text: (draft || "").trim() });
        notify(T.bugSent(task.id));
        onDraft(null);
      }
      onRefresh();
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    // The card opens the task on click and Enter/Space; the controls here must not.
    <div
      className="card-test"
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      {task.pull_note && <div className="card-note">{task.pull_note}</div>}
      {draft === undefined ? (
        <div className="card-actions">
          {task.status === "in_build" && (
            <button
              type="button"
              className="btn btn-sm btn-emerald"
              disabled={busy}
              onClick={() => void send(true)}
            >
              {T.testOk}
            </button>
          )}
          <button type="button" className="btn btn-sm btn-ghost-danger" disabled={busy} onClick={() => onDraft("")}>
            {task.status === "in_build" ? T.testFailed : T.reportBug}
          </button>
        </div>
      ) : (
        <>
          <textarea
            className="textarea"
            rows={2}
            autoFocus
            placeholder={T.bugPlaceholder}
            value={draft}
            disabled={busy}
            onChange={(e) => onDraft(e.target.value)}
          />
          <div className="card-actions">
            <button
              type="button"
              className="btn btn-sm btn-rose"
              disabled={busy || draft.trim() === ""}
              onClick={() => void send(false)}
            >
              {T.bugSend}
            </button>
            <button type="button" className="btn btn-sm btn-ghost" disabled={busy} onClick={() => onDraft(null)}>
              {T.cancel}
            </button>
          </div>
        </>
      )}
      {err && (
        <div className="inline-error" role="alert">
          {err}
        </div>
      )}
    </div>
  );
};
