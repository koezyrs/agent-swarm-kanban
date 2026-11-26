import React, { useCallback, useEffect, useRef, useState } from "react";
import { ExternalLink, GitBranch, Hourglass, Lock, Server, Square } from "lucide-react";
import { api } from "../api";
import {
  PROGRESS_STEPS,
  STATUS_META,
  T,
  buildLabel,
  ciStatusLabel,
  isMerged,
  isTesting,
  laneLabel,
  laneOf,
  progressStepIndex,
  providerLabel,
  stageLabel,
  waitReasonInfo,
  workflowLabel,
} from "../i18n";
import type { AttentionAction, BoardPayload, Task, TaskDetailPayload } from "../types";
import { AgentBubble, useAgentMessage } from "./AgentBubble";
import { AttentionCard, attentionWantsImages } from "./AttentionCard";
import { ProjectIcon } from "./ProjectIcon";
import { MarkdownLite } from "./MarkdownLite";
import { ReviewBrief } from "./ReviewBrief";
import { Sheet, SheetCloseButton } from "./Sheet";
import { TaskHistoryTab } from "./TaskHistoryTab";
import { TaskSettingsTab } from "./TaskSettingsTab";

interface TaskDrawerProps {
  taskId: string;
  board: BoardPayload;
  onClose: () => void;
  onRefresh: () => void;
  notify: (msg: string) => void;
  onResolved: (task: Task, action: AttentionAction) => void;
}

type DrawerTab = "overview" | "result" | "plan" | "history" | "settings";

/** Everything about one task. Re-fetches whenever the board shows the task changed. */
export const TaskDrawer: React.FC<TaskDrawerProps> = ({
  taskId,
  board,
  onClose,
  onRefresh,
  notify,
  onResolved,
}) => {
  const boardTask = board.tasks.find((t) => t.id === taskId);
  const [detail, setDetail] = useState<TaskDetailPayload | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [tab, setTab] = useState<DrawerTab>("overview");
  const [headerErr, setHeaderErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [answerDirty, setAnswerDirty] = useState(false);
  const seq = useRef(0);
  // Keep the settings form mounted after the first visit so switching tabs keeps edits.
  const settingsVisited = useRef(false);
  if (tab === "settings") settingsVisited.current = true;

  useEffect(() => {
    const mine = ++seq.current;
    api
      .getTaskDetail(taskId)
      .then((d) => {
        if (mine !== seq.current) return;
        setDetail(d);
        setLoadErr(null);
      })
      .catch((ex) => {
        if (mine === seq.current) setLoadErr((ex as Error).message);
      });
  }, [taskId, boardTask?.updated_at, boardTask?.status, reloadKey]);

  const changed = useCallback(() => {
    setReloadKey((n) => n + 1);
    onRefresh();
  }, [onRefresh]);

  const handleResolved = useCallback(
    (task: Task, action: AttentionAction) => {
      setReloadKey((n) => n + 1);
      onResolved(task, action);
    },
    [onResolved]
  );

  const task: Task | undefined = detail?.task || boardTask;
  const attention = board.attention?.[taskId];
  // While an agent works and nothing waits on the person: what it last said.
  const working = !attention && Boolean(task?.active_run_id);
  const agent = useAgentMessage(taskId, `${task?.active_run_id || ""}:${task?.updated_at || ""}`, working);

  const stopAgent = async () => {
    if (!task || !window.confirm(T.confirmStop(task.id))) return;
    setBusy(true);
    setHeaderErr(null);
    try {
      await api.resolveTask(task.id, { action: "stop" });
      notify(T.stopped(task.id));
      changed();
    } catch (ex) {
      setHeaderErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!task) {
    return (
      <Sheet kind="drawer" onClose={onClose} label={taskId}>
        <div className="drawer-header">
          <span className="mono">{taskId}</span>
          <SheetCloseButton />
        </div>
        <div className="drawer-body">
          {loadErr ? <div className="inline-error">{loadErr}</div> : <span className="muted-text">{T.loadingDetail}</span>}
        </div>
      </Sheet>
    );
  }

  const projectName = board.projects[task.project_slug]?.name || task.project_slug;
  const depIds = task.depends_on || [];
  // A dependency that is merged, or archived (no longer on the board), is met.
  const unmet = depIds.filter((id) => {
    const dep = board.tasks.find((x) => x.id === id);
    return dep !== undefined && !isMerged(dep.status);
  });
  const testBuild = task.build_id ? (board.builds || []).find((b) => b.id === task.build_id) : undefined;
  const lane = laneOf(task, attention);
  const stage = stageLabel(task, attention, board.wait_reasons, unmet, board.providers);
  const waitInfo = waitReasonInfo(task, board.wait_reasons, board.providers);
  const stepIdx = progressStepIndex(task.status);
  const brief = detail?.brief;
  const machine =
    (task.machine &&
      task.machine !== "local" &&
      (board.machines || []).find((m) => m.name === task.machine)?.display_name) ||
    null;
  const hasResult = Boolean(brief && (brief.reviewer || brief.implementer || (brief.images || []).length > 0));

  return (
    <Sheet kind="drawer" onClose={onClose} dirty={settingsDirty || answerDirty} label={task.title}>
      <div className="drawer-header">
        <div className="drawer-head-main">
          <div className="drawer-head-meta">
            <ProjectIcon slug={task.project_slug} board={board} size={20} />
            <span className="muted-text">{projectName}</span>
            <span className="mono drawer-id">{task.id}</span>
            <span
              className={`badge badge-xs tone-${
                lane === "attention" ? "amber" : lane === "done" ? "emerald" : lane === "testing" ? "sky" : "indigo"
              }`}
            >
              {laneLabel(lane)}
            </span>
          </div>
          <h3 className="drawer-title">{task.title}</h3>
          {!attention && (
            <div className="drawer-stage">
              {task.active_run_id && <span className="status-dot pulse" />}
              <span>{stage}</span>
            </div>
          )}
          <div className="drawer-chips">
            {task.mr_url && (
              <a href={task.mr_url} target="_blank" rel="noreferrer" className="chip-link">
                {T.openMr(task.mr_iid)} <ExternalLink size={12} aria-hidden />
              </a>
            )}
            {machine && (
              <span className="chip-plain">
                <Server size={12} aria-hidden /> {machine}
              </span>
            )}
            {task.branch_name && (
              <span className="chip-plain mono" title={`${task.branch_name} → ${task.base_branch}`}>
                <GitBranch size={12} aria-hidden /> {task.branch_name}
              </span>
            )}
            {task.active_run_id && (
              <button type="button" className="chip-link chip-danger" disabled={busy} onClick={() => void stopAgent()}>
                <Square size={11} aria-hidden /> {T.stopAgent}
              </button>
            )}
          </div>
        </div>
        <SheetCloseButton />
      </div>

      <div className="drawer-body">
        {headerErr && (
          <div className="inline-error" role="alert">
            {headerErr}
          </div>
        )}
        {loadErr && (
          <div className="inline-error" role="alert">
            {loadErr}
          </div>
        )}

        {attention && (
          <AttentionCard
            key={`${task.id}-${attention.kind}`}
            task={task}
            attention={attention}
            projectName={projectName}
            detail={detail}
            onResolved={handleResolved}
            onDirtyChange={setAnswerDirty}
            compact
            board={board}
          />
        )}
        {working && (agent.message?.text || agent.loading) && (
          <AgentBubble board={board} message={agent.message} loading={agent.loading} onReload={agent.reload} />
        )}

        <div className="segmented drawer-tabs" role="tablist">
          {(
            [
              ["overview", T.tabOverview],
              ...(hasResult ? [["result", T.tabResult]] : []),
              ["plan", T.tabPlan],
              ["history", T.tabHistory],
              ["settings", T.tabSettings],
            ] as [DrawerTab, string][]
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              role="tab"
              aria-selected={tab === k}
              className={`seg-btn ${tab === k ? "active" : ""}`}
              onClick={() => setTab(k)}
            >
              {label}
            </button>
          ))}
        </div>

        {tab === "overview" && (
          <div className="form-grid">
            {isTesting(task.status) && (
              <div className="callout callout-emerald small-text">
                <strong>
                  {STATUS_META[task.status].label}
                  {task.status === "in_build" && task.build_id
                    ? ` · ${T.testBuildTitle(testBuild ? buildLabel(testBuild) : task.build_id)}`
                    : ""}
                </strong>
                <span>{T.testingDrawerHint}</span>
                {task.pull_note && <span className="att-note">{task.pull_note}</span>}
              </div>
            )}
            {task.status === "done" && task.build_id && testBuild && (
              <div className="att-note">{T.buildVersion(buildLabel(testBuild))}</div>
            )}
            <div className="stepper">
              {PROGRESS_STEPS.map((label, i) => (
                <div
                  key={label}
                  className={`step-item ${i + 1 < stepIdx ? "done" : i + 1 === stepIdx ? "current" : ""}`}
                >
                  <div className="step-bar" />
                  <span className="step-text">{label}</span>
                </div>
              ))}
            </div>

            <dl className="kv-list">
              <dt>{T.setWorkflow}</dt>
              <dd>{workflowLabel(task.workflow_id)}</dd>
              <dt>{T.propPair}</dt>
              <dd>
                {providerLabel(task.implementer_provider, board.providers)} ↔{" "}
                {providerLabel(task.reviewer_provider, board.providers)}
              </dd>
              <dt>{T.propBranch}</dt>
              <dd className="mono">
                {task.branch_name || "—"} → {task.base_branch}
              </dd>
              {task.last_pipeline_status && (
                <>
                  <dt>{T.propCi}</dt>
                  <dd>{ciStatusLabel(task.last_pipeline_status)}</dd>
                </>
              )}
              {machine && (
                <>
                  <dt>{T.propMachine}</dt>
                  <dd>{machine}</dd>
                </>
              )}
            </dl>

            {task.description && (
              <details className="drawer-desc" open={!attention}>
                <summary>{T.description}</summary>
                <MarkdownLite content={task.description} />
              </details>
            )}

            {depIds.length > 0 && (
              <div className={`callout ${unmet.length > 0 ? "callout-amber" : "callout-emerald"}`}>
                <strong className="row-inline">
                  <Lock size={13} aria-hidden /> {unmet.length > 0 ? T.depsWaiting(unmet.length) : T.depsDone}
                </strong>
                {depIds.map((id) => {
                  const dep = board.tasks.find((x) => x.id === id);
                  return (
                    <div key={id} className="row-between small-text">
                      <span>
                        <strong className="mono">{id}</strong>
                        {dep ? ` · ${dep.title}` : ""}
                      </span>
                      {dep && (
                        <span className={`badge tone-${STATUS_META[dep.status].tone}`}>
                          {STATUS_META[dep.status].shortLabel}
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {waitInfo && (
              <div className="callout callout-amber">
                <span className="row-inline small-text">
                  <Hourglass size={13} aria-hidden />
                  <span>
                    <strong>{waitInfo.short}:</strong> {waitInfo.long}
                  </span>
                </span>
              </div>
            )}
          </div>
        )}

        {tab === "result" && brief && (
          <ReviewBrief
            brief={attention && attentionWantsImages(task, attention) ? { ...brief, images: [] } : brief}
            taskId={task.id}
            hidePlaytest={attention?.kind === "approve" && (attention.checklist || []).length > 0}
          />
        )}

        {tab === "plan" && (
          <div className="form-grid">
            <div className="surface surface-tight">
              <div className="prop-label">{T.spec}</div>
              {detail?.spec_markdown ? (
                <MarkdownLite content={detail.spec_markdown} />
              ) : (
                <span className="muted-text">{T.noSpec}</span>
              )}
            </div>
            <div className="surface surface-tight">
              <div className="prop-label">{T.plan}</div>
              {detail?.plan_markdown ? (
                <MarkdownLite content={detail.plan_markdown} />
              ) : (
                <span className="muted-text">{T.noPlan}</span>
              )}
            </div>
          </div>
        )}

        {tab === "history" && (
          <TaskHistoryTab runs={detail?.runs || []} comments={detail?.comments || []} providers={board.providers} />
        )}

        {settingsVisited.current && (
          <div hidden={tab !== "settings"}>
          <TaskSettingsTab
            task={task}
            board={board}
            notify={notify}
            onChanged={changed}
            onDeleted={() => {
              onRefresh();
              onClose();
            }}
            onDirtyChange={setSettingsDirty}
          />
          </div>
        )}
      </div>
    </Sheet>
  );
};
