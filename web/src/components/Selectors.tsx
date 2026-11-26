import React, { useMemo, useState } from "react";
import { X } from "lucide-react";
import { PRIORITY_OPTIONS, STATUS_META, isMerged, providerLabel, tierLabel, type Tone } from "../i18n";
import type { ProviderConfig, Task, UnityRootInfo } from "../types";

export interface PillOption<T extends string | number> {
  value: T;
  label: string;
  tone?: Tone;
  disabled?: boolean;
}

export function SegmentedPills<T extends string | number>({
  options,
  value,
  onChange,
  disabled = false,
}: {
  options: PillOption<T>[];
  value: T;
  onChange: (val: T) => void;
  disabled?: boolean;
}) {
  return (
    <div className="pill-group">
      {options.map((opt) => {
        const isActive = opt.value === value;
        const toneCls = opt.tone && opt.tone !== "neutral" ? `tone-${opt.tone}` : "";
        return (
          <button
            key={String(opt.value)}
            type="button"
            disabled={disabled || opt.disabled}
            className={`pill-opt ${isActive ? `active ${toneCls}` : ""}`}
            onClick={() => onChange(opt.value)}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

export const PriorityPicker: React.FC<{
  value: number;
  onChange: (val: number) => void;
  disabled?: boolean;
}> = ({ value, onChange, disabled = false }) => {
  const normalized = PRIORITY_OPTIONS.some((o) => o.value === value)
    ? value
    : value <= -1
    ? -1
    : value >= 2
    ? 2
    : 0;
  return (
    <SegmentedPills
      options={PRIORITY_OPTIONS}
      value={normalized}
      onChange={onChange}
      disabled={disabled}
    />
  );
};

export const BranchSelect: React.FC<{
  value: string;
  branches: string[];
  loading?: boolean;
  allowEmpty?: boolean;
  emptyLabel?: string;
  disabled?: boolean;
  onChange: (val: string) => void;
}> = ({
  value,
  branches,
  loading = false,
  allowEmpty = false,
  emptyLabel = "(Không chỉ định)",
  disabled = false,
  onChange,
}) => {
  const [customMode, setCustomMode] = useState(false);

  const orderedBranches = useMemo(() => {
    const list = [...branches];
    if (value && !list.includes(value)) {
      list.unshift(value);
    }
    return list;
  }, [branches, value]);

  if (customMode) {
    return (
      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        <input
          className="input mono"
          style={{ flex: 1, minWidth: 0 }}
          placeholder="Nhập tên nhánh Git..."
          value={value}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value)}
          autoFocus
        />
        <button
          type="button"
          className="btn btn-sm"
          disabled={disabled}
          onClick={() => setCustomMode(false)}
        >
          Danh sách
        </button>
      </div>
    );
  }

  return (
    <select
      className="select mono"
      value={value}
      disabled={disabled}
      onChange={(e) => {
        if (e.target.value === "__custom__") {
          setCustomMode(true);
        } else {
          onChange(e.target.value);
        }
      }}
    >
      {allowEmpty && <option value="">{emptyLabel}</option>}
      {orderedBranches.map((b) => (
        <option key={b} value={b}>
          {b}
        </option>
      ))}
      {loading && branches.length === 0 && (
        <option disabled value="__loading__">
          Đang tải danh sách nhánh...
        </option>
      )}
      <option value="__custom__">✎ Nhập nhánh khác...</option>
    </select>
  );
};

export const UnityRootSelect: React.FC<{
  value: string;
  roots: UnityRootInfo[];
  loading?: boolean;
  disabled?: boolean;
  onChange: (rootPath: string, unityVersion?: string) => void;
}> = ({ value, roots, loading = false, disabled = false, onChange }) => {
  const [customMode, setCustomMode] = useState(false);

  const hasCurrentInRoots = roots.some((r) => r.path === value);

  if (customMode) {
    return (
      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        <input
          className="input mono"
          style={{ flex: 1, minWidth: 0 }}
          placeholder="Để trống nếu ở thư mục gốc..."
          value={value}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value)}
          autoFocus
        />
        <button
          type="button"
          className="btn btn-sm"
          disabled={disabled}
          onClick={() => setCustomMode(false)}
        >
          Danh sách
        </button>
      </div>
    );
  }

  return (
    <select
      className="select mono"
      value={value}
      disabled={disabled}
      onChange={(e) => {
        const chosen = e.target.value;
        if (chosen === "__custom__") {
          setCustomMode(true);
          return;
        }
        const match = roots.find((r) => r.path === chosen);
        onChange(chosen, match?.unity_version);
      }}
    >
      {!hasCurrentInRoots && (
        <option value={value}>
          {value === "" ? "(Thư mục gốc — chưa xác nhận)" : `${value} (hiện tại)`}
        </option>
      )}
      {roots.map((r) => (
        <option key={r.path || "__root__"} value={r.path}>
          {r.path === "" ? "(Thư mục gốc)" : r.path}
          {r.unity_version ? ` · Unity ${r.unity_version}` : ""}
        </option>
      ))}
      {loading && roots.length === 0 && (
        <option disabled value="__loading__">
          Đang quét thư mục Unity...
        </option>
      )}
      <option value="__custom__">✎ Nhập đường dẫn khác...</option>
    </select>
  );
};

export const RoleOverrideSelect: React.FC<{
  providers: Record<string, ProviderConfig>;
  value: string;
  onChange: (val: string) => void;
  defaultLabel?: string;
  disabled?: boolean;
}> = ({
  providers,
  value,
  onChange,
  defaultLabel = "Mặc định theo vai trò",
  disabled = false,
}) => {
  const knownValues = useMemo(() => {
    const set = new Set<string>();
    for (const [pid, prov] of Object.entries(providers)) {
      for (const t of Object.keys(prov.tiers || {})) {
        set.add(`${pid}:${t}`);
      }
    }
    return set;
  }, [providers]);

  return (
    <select
      className="select"
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">{defaultLabel}</option>
      {value && !knownValues.has(value) && <option value={value}>{value} (tùy chỉnh)</option>}
      {Object.entries(providers).map(([pid, prov]) => (
        <optgroup key={pid} label={providerLabel(pid, providers)}>
          {Object.keys(prov.tiers || {}).map((tier) => {
            const key = `${pid}:${tier}`;
            return (
              <option key={key} value={key}>
                {providerLabel(pid, providers)} — {tierLabel(tier)}
              </option>
            );
          })}
        </optgroup>
      ))}
    </select>
  );
};

export const TaskDependencyPicker: React.FC<{
  value: string[];
  tasks: Task[];
  projectSlug: string;
  currentTaskId?: string;
  disabled?: boolean;
  onChange: (ids: string[]) => void;
}> = ({ value, tasks, projectSlug, currentTaskId, disabled = false, onChange }) => {
  const taskById = useMemo(() => new Map(tasks.map((t) => [t.id, t])), [tasks]);

  const candidates = useMemo(() => {
    const selected = new Set(value);
    return tasks
      .filter(
        (t) =>
          t.project_slug === projectSlug &&
          t.id !== currentTaskId &&
          !selected.has(t.id)
      )
      .sort((a, b) => {
        const aDone = isMerged(a.status) ? 1 : 0;
        const bDone = isMerged(b.status) ? 1 : 0;
        if (aDone !== bDone) return aDone - bDone;
        return a.id.localeCompare(b.id);
      });
  }, [tasks, projectSlug, currentTaskId, value]);

  return (
    <div style={{ display: "grid", gap: 6 }}>
      {value.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {value.map((depId) => {
            const dep = taskById.get(depId);
            const isDone = dep ? isMerged(dep.status) : false;
            const statusText = dep ? STATUS_META[dep.status].shortLabel : "Không rõ";
            return (
              <span
                key={depId}
                className={`badge ${isDone ? "tone-emerald" : "tone-amber"}`}
                style={{ gap: 5, maxWidth: "100%" }}
              >
                <span className="mono">{depId}</span>
                {dep && (
                  <span
                    style={{
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                      maxWidth: 180,
                    }}
                  >
                    · {dep.title}
                  </span>
                )}
                <span style={{ opacity: 0.75 }}>({statusText})</span>
                {!disabled && (
                  <button
                    type="button"
                    onClick={() => onChange(value.filter((x) => x !== depId))}
                    aria-label={`Bỏ phụ thuộc ${depId}`}
                    style={{
                      border: "none",
                      background: "transparent",
                      color: "inherit",
                      cursor: "pointer",
                      padding: 0,
                      display: "inline-flex",
                    }}
                  >
                    <X size={11} />
                  </button>
                )}
              </span>
            );
          })}
        </div>
      )}

      {candidates.length > 0 ? (
        <select
          className="select"
          value=""
          disabled={disabled}
          aria-label="Chọn việc cần hoàn thành trước"
          onChange={(e) => {
            const id = e.target.value;
            if (id && !value.includes(id)) {
              onChange([...value, id]);
            }
          }}
        >
          <option value="">+ Chọn việc cần hoàn thành trước...</option>
          {candidates.map((t) => (
            <option key={t.id} value={t.id}>
              {t.id} · {t.title} ({STATUS_META[t.status].shortLabel})
            </option>
          ))}
        </select>
      ) : value.length === 0 ? (
        <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
          Chưa có việc nào khác trong dự án này.
        </span>
      ) : null}
    </div>
  );
};
