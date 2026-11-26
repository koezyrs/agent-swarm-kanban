import React, { useEffect, useState } from "react";
import { RefreshCw, Save, Shield } from "lucide-react";
import { api } from "../api";
import { useDirtySnapshot } from "../hooks";
import { T, inferProjectType } from "../i18n";
import type { ProjectConfig, ProjectMetadata, ProjectType } from "../types";
import { BranchSelect, SegmentedPills, UnityRootSelect } from "./Selectors";

const STANDARD_PREFIXES = ["agent/", "ai/", "feat/"];

interface ProjectSettingsPanelProps {
  slug: string;
  project: ProjectConfig;
  onSaved: () => Promise<void>;
  notify: (msg: string) => void;
}

interface GuardSummary {
  passed: boolean;
  scanned: number;
  errors: Array<{ code: string; path: string; message: string }>;
}

/** A project's settings (projects.yaml) and its repository checks. */
export const ProjectSettingsPanel: React.FC<ProjectSettingsPanelProps> = ({ slug, project, onSaved, notify }) => {
  const fresh = (): ProjectConfig => {
    const copy: ProjectConfig = JSON.parse(JSON.stringify(project));
    copy.project_type = inferProjectType(copy);
    return copy;
  };
  const [data, setData] = useState<ProjectConfig>(fresh);
  const [meta, setMeta] = useState<ProjectMetadata | null>(null);
  const [metaLoading, setMetaLoading] = useState(true);
  const [customPrefix, setCustomPrefix] = useState(
    Boolean(project.branch_prefix && !STANDARD_PREFIXES.includes(project.branch_prefix))
  );
  const [busy, setBusy] = useState(false);
  const [guard, setGuard] = useState<GuardSummary | null>(null);
  const [showGuard, setShowGuard] = useState(false);
  const dirty = useDirtySnapshot(data);

  useEffect(() => {
    let cancelled = false;
    setMetaLoading(true);
    api
      .getProjectMetadata(slug)
      .then((res) => !cancelled && setMeta(res.metadata))
      .catch((ex) => !cancelled && notify(T.error((ex as Error).message)))
      .finally(() => !cancelled && setMetaLoading(false));
    return () => {
      cancelled = true;
    };
  }, [slug, notify]);

  const ptype = inferProjectType(data);
  const isUnity = ptype === "unity";
  const ciMode = data.ci_mode || (isUnity ? "branch_only" : "mr_pipeline");
  const set = (patch: Partial<ProjectConfig>) => setData((prev) => ({ ...prev, ...patch }));

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await api.upsertProject(slug, data);
      notify(T.projectSaved(data.name));
      await onSaved();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const runGuard = async () => {
    setBusy(true);
    try {
      const res = await api.runGuardMeta(slug, false);
      const stats = (res.stats || {}) as Record<string, unknown>;
      const scanned = Number(isUnity ? stats.assets_scanned || 0 : stats.files_checked || stats.assets_scanned || 0);
      setGuard({ passed: res.passed, scanned, errors: res.errors });
      setShowGuard(!res.passed);
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const rescan = async () => {
    if (!meta?.exists) return;
    const next: ProjectConfig = { ...data };
    if (meta.project_type) next.project_type = meta.project_type;
    if (meta.unity_roots.length > 0) {
      const matched = meta.unity_roots.find((r) => r.path === (data.unity_root || "")) || meta.unity_roots[0];
      next.unity_root = matched.path;
      if (matched.unity_version) next.unity_version = matched.unity_version;
    }
    setData(next);
    notify(T.projectRescanned);
  };

  return (
    <div className="view-stack">
      <form onSubmit={save} className="surface form-grid">
        <div className="field">
          <span>{T.projectTypeField}</span>
          <SegmentedPills<ProjectType>
            options={[
              { value: "unity", label: "Unity Game" },
              { value: "web", label: "Web" },
              { value: "app", label: "App" },
              { value: "general", label: "Phần mềm" },
            ]}
            value={ptype}
            onChange={(val) => {
              const next: ProjectConfig = { ...data, project_type: val };
              if (val !== "unity") {
                next.unity_root = "";
                next.unity_version = "";
              } else if (!next.unity_root && meta?.unity_roots?.length) {
                next.unity_root = meta.unity_roots[0].path;
                if (meta.unity_roots[0].unity_version) next.unity_version = meta.unity_roots[0].unity_version;
              }
              setData(next);
            }}
          />
        </div>

        <div className="form-grid form-grid-2">
          <label className="field">
            <span>{T.projectNameField}</span>
            <input className="input" value={data.name} onChange={(e) => set({ name: e.target.value })} />
          </label>

          <label className="field">
            <span>{T.projectBaseBranchField}</span>
            <BranchSelect
              value={data.default_base_branch}
              branches={meta?.branches || []}
              loading={metaLoading}
              onChange={(val) => set({ default_base_branch: val })}
            />
          </label>

          {isUnity && (
            <label className="field">
              <span>{T.projectUnityRootField}</span>
              <UnityRootSelect
                value={data.unity_root || ""}
                roots={meta?.unity_roots || []}
                loading={metaLoading}
                onChange={(rootPath, ver) =>
                  set({ unity_root: rootPath, unity_version: ver ?? data.unity_version })
                }
              />
            </label>
          )}

          <div className="field">
            <span>{T.projectPrefixField}</span>
            {customPrefix ? (
              <div className="row-inline">
                <input
                  className="input mono"
                  style={{ flex: 1, minWidth: 0 }}
                  value={data.branch_prefix || ""}
                  onChange={(e) => set({ branch_prefix: e.target.value })}
                  autoFocus
                />
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setCustomPrefix(false);
                    if (!STANDARD_PREFIXES.includes(data.branch_prefix || "")) set({ branch_prefix: "agent/" });
                  }}
                >
                  {T.projectPrefixQuick}
                </button>
              </div>
            ) : (
              <SegmentedPills<string>
                options={[
                  ...STANDARD_PREFIXES.map((p) => ({ value: p, label: p })),
                  { value: "__custom__", label: "Khác..." },
                ]}
                value={data.branch_prefix || "agent/"}
                onChange={(val) => (val === "__custom__" ? setCustomPrefix(true) : set({ branch_prefix: val }))}
              />
            )}
          </div>
        </div>

        <div className="field">
          <span>{T.projectCiField}</span>
          <SegmentedPills<string>
            options={[
              { value: "branch_only", label: "CI theo nhánh" },
              { value: "mr_pipeline", label: "CI theo MR" },
              { value: "none", label: "Không dùng CI" },
            ]}
            value={ciMode}
            onChange={(val) => set({ ci_mode: val })}
          />
        </div>

        {ciMode === "branch_only" && (
          <label className="field">
            <span>{T.projectCiBranchField}</span>
            <BranchSelect
              allowEmpty
              emptyLabel="Không chỉ định"
              value={data.ci_test_branch || ""}
              branches={meta?.branches || []}
              loading={metaLoading}
              onChange={(val) => set({ ci_test_branch: val || undefined })}
            />
          </label>
        )}

        <div className="field">
          <span>{T.projectPathField}</span>
          <code className="mono muted-text" style={{ wordBreak: "break-all" }}>
            {data.local_path}
          </code>
        </div>

        <div className="row-inline" style={{ justifyContent: "flex-end", flexWrap: "wrap" }}>
          {dirty && (
            <button type="button" className="btn" disabled={busy} onClick={() => setData(fresh())}>
              {T.cancel}
            </button>
          )}
          <button type="submit" className="btn btn-primary" disabled={busy || !dirty}>
            <Save size={14} aria-hidden /> {T.projectSave}
          </button>
        </div>
      </form>

      <div className="surface">
        <div className="surface-head">
          <h3 className="surface-title">{T.projectChecksTitle}</h3>
        </div>
        <div className="row-inline" style={{ flexWrap: "wrap" }}>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void runGuard()}>
            <Shield size={13} aria-hidden /> {isUnity ? T.projectCheckMeta : T.projectCheckSecurity}
          </button>
          {isUnity && (
            <button type="button" className="btn btn-sm" disabled={busy || metaLoading} onClick={() => void rescan()}>
              <RefreshCw size={13} aria-hidden /> {T.projectRescan}
            </button>
          )}
        </div>
        {guard && (
          <div className={`callout ${guard.passed ? "callout-emerald" : "callout-rose"}`} style={{ marginTop: 12 }}>
            <div className="row-inline" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
              <strong>
                {guard.passed ? T.projectGuardOk(guard.scanned, isUnity) : T.projectGuardBad(guard.errors.length, isUnity)}
              </strong>
              {guard.errors.length > 0 && (
                <button type="button" className="btn btn-sm" onClick={() => setShowGuard((v) => !v)}>
                  {showGuard ? T.showLess : T.showMore}
                </button>
              )}
            </div>
            {showGuard && (
              <div style={{ display: "grid", gap: 4, maxHeight: 220, overflowY: "auto" }}>
                {guard.errors.map((e, i) => (
                  <div key={i} className="mono" style={{ fontSize: 11.5 }}>
                    [{e.code}] {e.path}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
