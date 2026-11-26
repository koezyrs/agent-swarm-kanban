import React, { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Plus } from "lucide-react";
import { api } from "../api";
import { useEscape, writeStorage } from "../hooks";
import { T, workflowLabel } from "../i18n";
import { ProjectIcon } from "./ProjectIcon";
import type { BoardPayload, ProjectMetadata } from "../types";
import { BranchSelect, PriorityPicker, TaskDependencyPicker } from "./Selectors";

export interface QuickDraft {
  title: string;
  description: string;
  projects: string[];
  workflow: string;
  baseBranch: string;
  priority: number;
  dependsOn: string[];
  backlog: boolean;
}

export const LAST_PROJECTS_KEY = "agent-hq-last-projects";

export function emptyDraft(projects: string[] = []): QuickDraft {
  return {
    title: "",
    description: "",
    projects,
    workflow: "auto",
    baseBranch: "",
    priority: 0,
    dependsOn: [],
    backlog: false,
  };
}

interface QuickAddProps {
  board: BoardPayload;
  draft: QuickDraft;
  onDraftChange: (next: QuickDraft) => void;
  notify: (msg: string) => void;
  onCreated: () => void;
}

/** One-line "assign new work" box that expands into the full form on focus. */
export const QuickAdd: React.FC<QuickAddProps> = ({ board, draft, onDraftChange, notify, onCreated }) => {
  const [expanded, setExpanded] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [meta, setMeta] = useState<Record<string, ProjectMetadata>>({});
  const [metaLoading, setMetaLoading] = useState<string | null>(null);
  const metaRequested = useRef(new Set<string>());

  const slugs = Object.keys(board.projects);
  let selected = draft.projects.filter((s) => board.projects[s]);
  if (selected.length === 0 && slugs.length === 1) selected = [slugs[0]];
  const single = selected.length === 1 ? selected[0] : null;
  const singleProject = single ? board.projects[single] : null;

  const update = (patch: Partial<QuickDraft>) => onDraftChange({ ...draft, ...patch });

  useEscape(expanded, () => setExpanded(false));

  // Load branch names once per project. Keyed on the slug only, so board polling
  // never resets what the person picked.
  useEffect(() => {
    if (!expanded || !single || metaRequested.current.has(single)) return;
    metaRequested.current.add(single);
    setMetaLoading(single);
    api
      .getProjectMetadata(single)
      .then((res) => setMeta((prev) => ({ ...prev, [single]: res.metadata })))
      .catch((ex) => {
        metaRequested.current.delete(single);
        setErr((ex as Error).message);
      })
      .finally(() => setMetaLoading((cur) => (cur === single ? null : cur)));
  }, [expanded, single]);

  const toggleProject = (slug: string) => {
    const next = selected.includes(slug) ? selected.filter((s) => s !== slug) : [...selected, slug];
    writeStorage(LAST_PROJECTS_KEY, next);
    // Branch and dependencies belong to one project, so a new selection clears them.
    onDraftChange({ ...draft, projects: next, baseBranch: "", dependsOn: [] });
  };

  const canSubmit = draft.title.trim() !== "" && selected.length > 0 && !submitting;

  const submit = async () => {
    if (!draft.title.trim()) return;
    if (selected.length === 0) {
      setErr(T.quickNeedProject);
      return;
    }
    setSubmitting(true);
    setErr(null);
    try {
      const res = await api.createTask({
        project_slugs: selected,
        title: draft.title.trim(),
        description: draft.description.trim() || undefined,
        workflow_id: draft.workflow || "auto",
        status: draft.backlog ? "backlog" : "todo",
        base_branch: single && draft.baseBranch ? draft.baseBranch : undefined,
        priority: draft.priority,
        depends_on: single ? draft.dependsOn : [],
      });
      writeStorage(LAST_PROJECTS_KEY, selected);
      notify(T.quickCreated(res.tasks?.length || 1));
      onDraftChange(emptyDraft(selected));
      setExpanded(false);
      setAdvanced(false);
      onCreated();
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  const defaultBranch =
    singleProject?.default_base_branch || (single ? meta[single]?.recommended_base_branch : null) || "";

  return (
    <div className={`quick-add ${expanded ? "expanded" : ""}`}>
      <div className="quick-add-row">
        <Plus size={16} className="quick-add-icon" aria-hidden />
        <input
          className="input quick-add-input"
          placeholder={T.quickPlaceholder}
          aria-label={T.quickPlaceholder}
          value={draft.title}
          onFocus={() => setExpanded(true)}
          onChange={(e) => {
            update({ title: e.target.value });
            if (!expanded) setExpanded(true);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (canSubmit) void submit();
            }
          }}
        />
      </div>

      {expanded && (
        <div className="quick-add-body">
          <div className="field">
            <span>{T.quickProjects}</span>
            {slugs.length === 0 ? (
              <span className="muted-text">{T.quickNoProjects}</span>
            ) : (
              <div className="pill-group">
                {slugs.map((slug) => {
                  const on = selected.includes(slug);
                  return (
                    <button
                      key={slug}
                      type="button"
                      className={`pill-opt ${on ? "active" : ""}`}
                      aria-pressed={on}
                      onClick={() => toggleProject(slug)}
                    >
                      <ProjectIcon slug={slug} board={board} size={16} />
                      {board.projects[slug].name}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <textarea
            className="textarea"
            rows={3}
            placeholder={T.quickDescription}
            value={draft.description}
            onChange={(e) => update({ description: e.target.value })}
          />

          <button type="button" className="link-btn" onClick={() => setAdvanced((v) => !v)}>
            {advanced ? <ChevronDown size={14} /> : <ChevronRight size={14} />} {T.quickAdvanced}
          </button>

          {advanced && (
            <div className="quick-advanced form-grid">
              <div className="form-grid form-grid-2">
                <label className="field">
                  <span>{T.quickWorkflow}</span>
                  <select
                    className="select"
                    value={draft.workflow}
                    onChange={(e) => update({ workflow: e.target.value })}
                  >
                    <option value="auto">{T.quickWorkflowAuto}</option>
                    {Object.keys(board.workflows).map((wf) => (
                      <option key={wf} value={wf}>
                        {workflowLabel(wf)}
                      </option>
                    ))}
                  </select>
                </label>
                {single && (
                  <label className="field">
                    <span>{T.quickBaseBranch}</span>
                    <BranchSelect
                      value={draft.baseBranch || defaultBranch}
                      branches={meta[single]?.branches || []}
                      loading={metaLoading === single}
                      onChange={(val) => update({ baseBranch: val })}
                    />
                  </label>
                )}
              </div>
              <div className="field">
                <span>{T.quickPriority}</span>
                <PriorityPicker value={draft.priority} onChange={(val) => update({ priority: val })} />
              </div>
              {single && (
                <div className="field">
                  <span>{T.quickDepends}</span>
                  <TaskDependencyPicker
                    value={draft.dependsOn}
                    tasks={board.tasks}
                    projectSlug={single}
                    onChange={(ids) => update({ dependsOn: ids })}
                  />
                </div>
              )}
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={draft.backlog}
                  onChange={(e) => update({ backlog: e.target.checked })}
                />
                <span>{T.quickBacklog}</span>
              </label>
            </div>
          )}

          {err && (
            <div className="inline-error" role="alert">
              {err}
            </div>
          )}

          <div className="quick-add-actions">
            <button type="button" className="btn" onClick={() => setExpanded(false)}>
              {T.quickCollapse}
            </button>
            <button type="button" className="btn btn-primary" disabled={!canSubmit} onClick={() => void submit()}>
              {submitting ? T.quickSubmitting : T.quickSubmit}
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
