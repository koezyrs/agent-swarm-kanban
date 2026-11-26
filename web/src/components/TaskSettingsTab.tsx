import React, { useEffect, useRef, useState } from "react";
import { RotateCcw, Trash2 } from "lucide-react";
import { api } from "../api";
import { T, roleLabel, workflowLabel } from "../i18n";
import type { BoardPayload, ProjectMetadata, Task } from "../types";
import { BranchSelect, PriorityPicker, RoleOverrideSelect, TaskDependencyPicker } from "./Selectors";

interface SettingsDraft {
  title: string;
  description: string;
  workflow_id: string;
  base_branch: string;
  priority: number;
  depends_on: string[];
  allowed: string;
  overrides: Record<string, string>;
}

function fromTask(t: Task): SettingsDraft {
  return {
    title: t.title,
    description: t.description || "",
    workflow_id: t.workflow_id,
    base_branch: t.base_branch,
    priority: t.priority || 0,
    depends_on: t.depends_on || [],
    allowed: (t.allowed_protected_paths || []).join("\n"),
    overrides: t.role_overrides || {},
  };
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

interface TaskSettingsTabProps {
  task: Task;
  board: BoardPayload;
  notify: (msg: string) => void;
  onChanged: () => void;
  onDeleted: () => void;
  onDirtyChange: (dirty: boolean) => void;
}

/** Edit a task's fields with one Save, plus restart and delete. */
export const TaskSettingsTab: React.FC<TaskSettingsTabProps> = ({
  task,
  board,
  notify,
  onChanged,
  onDeleted,
  onDirtyChange,
}) => {
  const [base, setBase] = useState(() => fromTask(task));
  const [draft, setDraft] = useState(base);
  const [meta, setMeta] = useState<ProjectMetadata | null>(null);
  const [metaLoading, setMetaLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [saveErr, setSaveErr] = useState<string | null>(null);
  const [dangerErr, setDangerErr] = useState<string | null>(null);

  const dirty = !same(draft, base);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  // A newer server copy replaces the form only when the person has not typed anything.
  useEffect(() => {
    const next = fromTask(task);
    setBase(next);
    if (!dirtyRef.current) setDraft(next);
  }, [task.id, task.updated_at]);

  useEffect(() => {
    let cancelled = false;
    setMetaLoading(true);
    api
      .getProjectMetadata(task.project_slug)
      .then((res) => !cancelled && setMeta(res.metadata))
      .catch((ex) => !cancelled && setSaveErr((ex as Error).message))
      .finally(() => !cancelled && setMetaLoading(false));
    return () => {
      cancelled = true;
    };
  }, [task.project_slug]);

  const update = (patch: Partial<SettingsDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const save = async () => {
    const body: Partial<Task> = {};
    if (draft.title.trim() !== base.title) body.title = draft.title.trim();
    if (draft.description !== base.description) body.description = draft.description;
    if (draft.workflow_id !== base.workflow_id) body.workflow_id = draft.workflow_id;
    if (draft.base_branch !== base.base_branch && !task.branch_name) body.base_branch = draft.base_branch;
    if (draft.priority !== base.priority) body.priority = draft.priority;
    if (!same(draft.depends_on, base.depends_on)) body.depends_on = draft.depends_on;
    if (draft.allowed !== base.allowed) {
      body.allowed_protected_paths = draft.allowed
        .split("\n")
        .map((p) => p.trim())
        .filter(Boolean);
    }
    if (!same(draft.overrides, base.overrides)) {
      const clean: Record<string, string> = {};
      for (const [k, v] of Object.entries(draft.overrides)) if (v.trim()) clean[k] = v.trim();
      body.role_overrides = clean;
    }
    if (Object.keys(body).length === 0) return;
    setBusy(true);
    setSaveErr(null);
    try {
      const res = await api.patchTask(task.id, body);
      const next = fromTask(res.task);
      setBase(next);
      setDraft(next);
      notify(T.setSaved(task.id));
      onChanged();
    } catch (ex) {
      setSaveErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const restart = async () => {
    if (!window.confirm(T.confirmRestart(task.id))) return;
    setBusy(true);
    setDangerErr(null);
    try {
      await api.resolveTask(task.id, { action: "restart" });
      notify(T.restarted(task.id));
      onChanged();
    } catch (ex) {
      setDangerErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(T.confirmDelete(task.id))) return;
    setBusy(true);
    setDangerErr(null);
    try {
      await api.deleteTask(task.id);
      notify(T.deleted(task.id));
      onDeleted();
    } catch (ex) {
      setDangerErr((ex as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="form-grid">
      <label className="field">
        <span>{T.setTitle}</span>
        <input className="input" value={draft.title} onChange={(e) => update({ title: e.target.value })} />
      </label>
      <label className="field">
        <span>{T.setDescription}</span>
        <textarea
          className="textarea"
          rows={4}
          value={draft.description}
          onChange={(e) => update({ description: e.target.value })}
        />
      </label>
      <div className="form-grid form-grid-2">
        <label className="field">
          <span>{T.setWorkflow}</span>
          <select className="select" value={draft.workflow_id} onChange={(e) => update({ workflow_id: e.target.value })}>
            {!board.workflows[draft.workflow_id] && <option value={draft.workflow_id}>{draft.workflow_id}</option>}
            {Object.keys(board.workflows).map((wf) => (
              <option key={wf} value={wf}>
                {workflowLabel(wf)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{T.setBaseBranch}</span>
          <BranchSelect
            value={draft.base_branch}
            branches={meta?.branches || []}
            loading={metaLoading}
            disabled={Boolean(task.branch_name)}
            onChange={(val) => update({ base_branch: val })}
          />
          {task.branch_name && <span className="field-hint">{T.setBaseBranchLocked(task.branch_name)}</span>}
        </label>
      </div>
      <div className="field">
        <span>{T.setPriority}</span>
        <PriorityPicker value={draft.priority} onChange={(val) => update({ priority: val })} />
      </div>
      <div className="field">
        <span>{T.setDepends}</span>
        <TaskDependencyPicker
          value={draft.depends_on}
          tasks={board.tasks}
          projectSlug={task.project_slug}
          currentTaskId={task.id}
          onChange={(ids) => update({ depends_on: ids })}
        />
      </div>
      <label className="field">
        <span>{T.setAllowedPaths}</span>
        <textarea
          className="textarea mono"
          rows={3}
          placeholder={T.setAllowedPathsPlaceholder}
          value={draft.allowed}
          onChange={(e) => update({ allowed: e.target.value })}
        />
        <span className="field-hint">{T.setAllowedPathsHint}</span>
      </label>
      <details className="brief-details">
        <summary>{T.setOverrides}</summary>
        <div className="form-grid form-grid-2">
          {Object.keys(board.roles).map((rid) => (
            <label key={rid} className="field">
              <span>{roleLabel(rid)}</span>
              <RoleOverrideSelect
                providers={board.providers}
                value={draft.overrides[rid] || ""}
                onChange={(val) => update({ overrides: { ...draft.overrides, [rid]: val } })}
              />
            </label>
          ))}
        </div>
      </details>

      {saveErr && (
        <div className="inline-error" role="alert">
          {saveErr}
        </div>
      )}
      <div className="row-end">
        <button type="button" className="btn btn-primary" disabled={busy || !dirty} onClick={() => void save()}>
          {busy ? T.setSaving : dirty ? T.setSave : T.setNoChanges}
        </button>
      </div>

      <div className="danger-zone">
        <div className="prop-label">{T.dangerZone}</div>
        {dangerErr && (
          <div className="inline-error" role="alert">
            {dangerErr}
          </div>
        )}
        <div className="row-wrap">
          <button type="button" className="btn btn-amber" disabled={busy} title={T.restartHint} onClick={() => void restart()}>
            <RotateCcw size={14} aria-hidden /> {T.restart}
          </button>
          <button type="button" className="btn btn-rose" disabled={busy} onClick={() => void remove()}>
            <Trash2 size={14} aria-hidden /> {T.deleteTask}
          </button>
        </div>
        <span className="field-hint">{T.restartHint}</span>
      </div>
    </div>
  );
};
