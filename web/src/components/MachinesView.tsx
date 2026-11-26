import React, { useEffect, useMemo, useState } from "react";
import { Check, Copy, Download, Monitor, Pencil, Plus, Server, Trash2, X } from "lucide-react";
import { api } from "../api";
import { T, shortTime } from "../i18n";
import type { BoardPayload, MachineInfo, OrcaEnvironment } from "../types";
import { ProjectIcon } from "./ProjectIcon";
import { Sheet, SheetCloseButton } from "./Sheet";

const DEFAULT_DESTINATION = "D:/Work/Project";

interface MachinesViewProps {
  board: BoardPayload;
  onRefresh: () => Promise<void>;
  onOpenTask: (id: string) => void;
  notify: (msg: string) => void;
}

function slotText(used: number, max: number | null | undefined): string {
  return max === null || max === undefined ? `${used}` : `${used}/${max}`;
}

function agentOptions(board: BoardPayload): string[] {
  const set = new Set<string>();
  for (const p of Object.values(board.providers)) if (p.orca_agent) set.add(p.orca_agent);
  return Array.from(set).sort();
}

const CopyLine: React.FC<{ text: string }> = ({ text }) => {
  const [done, setDone] = useState(false);
  return (
    <div className="copy-line">
      <code className="mono">{text}</code>
      <button
        type="button"
        className="icon-btn-xs"
        aria-label={T.copy}
        onClick={() => {
          void navigator.clipboard?.writeText(text).then(() => {
            setDone(true);
            window.setTimeout(() => setDone(false), 1500);
          });
        }}
      >
        {done ? <Check size={13} /> : <Copy size={13} />}
      </button>
    </div>
  );
};

interface MachineForm {
  name: string;
  display_name: string;
  pairing_code: string;
  agents: string[];
  max_running: string;
  max_worktrees: string;
}

const AddMachineSheet: React.FC<{
  board: BoardPayload;
  preset?: OrcaEnvironment | null;
  onClose: () => void;
  onAdded: (name: string) => Promise<void>;
}> = ({ board, preset, onClose, onAdded }) => {
  const options = agentOptions(board);
  const [form, setForm] = useState<MachineForm>({
    name: preset?.name || "",
    display_name: "",
    pairing_code: "",
    agents: options.filter((a) => a === "claude"),
    max_running: "3",
    max_worktrees: "30",
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (patch: Partial<MachineForm>) => setForm((prev) => ({ ...prev, ...patch }));
  const paired = Boolean(preset);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      await api.addMachine({
        name: form.name.trim().toLowerCase(),
        display_name: form.display_name.trim() || undefined,
        pairing_code: paired ? undefined : form.pairing_code.trim(),
        agents: form.agents,
        max_running: form.max_running ? Number(form.max_running) : null,
        max_worktrees: form.max_worktrees ? Number(form.max_worktrees) : null,
      });
      await onAdded(form.name.trim().toLowerCase());
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet onClose={onClose} label={T.machineAddTitle} dirty={form.pairing_code !== "" || form.name !== (preset?.name || "")}>
      <div className="row-inline" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>{paired ? T.machineUseTitle(preset!.name) : T.machineAddTitle}</h3>
        <SheetCloseButton />
      </div>
      {!paired && (
        <ol className="steps">
          <li>
            {T.machineStepCheck}
            <CopyLine text="powershell -ExecutionPolicy Bypass -File setup-worker.ps1" />
          </li>
          <li>
            {T.machineStepServe}
            <CopyLine text="orca serve" />
          </li>
          <li>
            {T.machineStepPair}
            <CopyLine text="orca pair" />
          </li>
        </ol>
      )}
      <form className="form-grid" onSubmit={submit}>
        <div className="form-grid form-grid-2">
          <label className="field">
            <span>{T.machineNameField}</span>
            <input
              className="input mono"
              value={form.name}
              placeholder="may-tho-c"
              disabled={paired}
              onChange={(e) => set({ name: e.target.value })}
              required
            />
          </label>
          <label className="field">
            <span>{T.machineDisplayField}</span>
            <input
              className="input"
              value={form.display_name}
              placeholder="Máy C (tên người dùng)"
              onChange={(e) => set({ display_name: e.target.value })}
            />
          </label>
        </div>
        {!paired && (
          <label className="field">
            <span>{T.machinePairField}</span>
            <input
              className="input mono"
              value={form.pairing_code}
              placeholder="orca://pair?code=..."
              onChange={(e) => set({ pairing_code: e.target.value })}
              autoComplete="off"
              required
            />
            <small className="muted-text">{T.machinePairHint}</small>
          </label>
        )}
        <div className="field">
          <span>{T.machineAgentsField}</span>
          <div className="pill-group">
            {options.map((a) => {
              const on = form.agents.includes(a);
              return (
                <button
                  key={a}
                  type="button"
                  className={`pill-opt ${on ? "active" : ""}`}
                  aria-pressed={on}
                  onClick={() => set({ agents: on ? form.agents.filter((x) => x !== a) : [...form.agents, a] })}
                >
                  {a}
                </button>
              );
            })}
          </div>
        </div>
        <div className="form-grid form-grid-2">
          <label className="field">
            <span>{T.machineMaxRunningField}</span>
            <input
              className="input"
              type="number"
              min={0}
              value={form.max_running}
              onChange={(e) => set({ max_running: e.target.value })}
            />
            <small className="muted-text">{T.machineMaxRunningHint}</small>
          </label>
          <label className="field">
            <span>{T.machineMaxWorktreesField}</span>
            <input
              className="input"
              type="number"
              min={0}
              value={form.max_worktrees}
              onChange={(e) => set({ max_worktrees: e.target.value })}
            />
            <small className="muted-text">{T.machineMaxWorktreesHint}</small>
          </label>
        </div>
        {err && <div className="inline-error">{err}</div>}
        <div className="row-inline" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            {T.cancel}
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy || !form.name.trim()}>
            {busy ? T.machinePairing : paired ? T.machineUse : T.machineAdd}
          </button>
        </div>
      </form>
    </Sheet>
  );
};

const MachineCard: React.FC<{
  m: MachineInfo;
  board: BoardPayload;
  onRefresh: () => Promise<void>;
  onOpenTask: (id: string) => void;
  notify: (msg: string) => void;
}> = ({ m, board, onRefresh, onOpenTask, notify }) => {
  const isLocal = !m.environment;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({
    display_name: m.display_name,
    max_running: m.max_running?.toString() ?? "",
    max_worktrees: m.max_worktrees?.toString() ?? "",
    agents: m.agents || [],
  });
  const [projects, setProjects] = useState<Record<string, boolean | null> | null>(null);
  const [checking, setChecking] = useState(false);
  const [destination, setDestination] = useState(m.clone?.destination || DEFAULT_DESTINATION);
  const [busy, setBusy] = useState(false);
  const clone = m.clone;
  const missing = projects ? Object.entries(projects).filter(([, v]) => v === false).map(([k]) => k) : [];

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setBusy(true);
    try {
      await fn();
      if (ok) notify(ok);
      await onRefresh();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const check = async () => {
    setChecking(true);
    try {
      const res = await api.getMachineProjects(m.name);
      setProjects(res.projects);
      if (!res.online) notify(T.machineOfflineNow(m.display_name));
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setChecking(false);
    }
  };

  // Re-check the projects once a clone finishes.
  useEffect(() => {
    if (clone?.status === "done" && projects) void check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clone?.status]);

  const tone = !m.enabled ? "neutral" : m.online ? "emerald" : "rose";
  const state = !m.enabled
    ? T.machineDisabled
    : m.online
      ? T.machineOnline
      : T.machineOfflineSince(shortTime(m.offline_since));
  const options = agentOptions(board);

  return (
    <article className="machine-card">
      <header className="machine-head">
        <span className="machine-icon">{isLocal ? <Monitor size={18} /> : <Server size={18} />}</span>
        <div className="machine-titles">
          <strong>{m.display_name}</strong>
          <span className="muted-text mono">{isLocal ? T.machineLocalNote : m.environment}</span>
        </div>
        <span className={`badge tone-${tone} badge-xs`}>{state}</span>
      </header>

      {!editing ? (
        <div className="machine-stats">
          <span>
            {T.machineRunning} <strong>{slotText(m.running, m.max_running)}</strong>
          </span>
          <span>
            {T.machineWorktrees} <strong>{slotText(m.worktrees, m.max_worktrees)}</strong>
          </span>
          {m.agents && m.agents.length > 0 && (
            <span>
              {T.machineAgents} <strong>{m.agents.join(", ")}</strong>
            </span>
          )}
          {m.max_worktrees === 0 && <span className="muted-text">{T.machineNoWorktrees}</span>}
        </div>
      ) : (
        <div className="form-grid">
          <label className="field">
            <span>{T.machineDisplayField}</span>
            <input
              className="input"
              value={draft.display_name}
              onChange={(e) => setDraft({ ...draft, display_name: e.target.value })}
            />
          </label>
          <div className="form-grid form-grid-2">
            <label className="field">
              <span>{T.machineMaxRunningField}</span>
              <input
                className="input"
                type="number"
                min={0}
                placeholder={T.machineNoLimit}
                value={draft.max_running}
                onChange={(e) => setDraft({ ...draft, max_running: e.target.value })}
              />
            </label>
            <label className="field">
              <span>{T.machineMaxWorktreesField}</span>
              <input
                className="input"
                type="number"
                min={0}
                placeholder={T.machineNoLimit}
                value={draft.max_worktrees}
                onChange={(e) => setDraft({ ...draft, max_worktrees: e.target.value })}
              />
            </label>
          </div>
          {!isLocal && (
            <div className="field">
              <span>{T.machineAgentsField}</span>
              <div className="pill-group">
                {options.map((a) => {
                  const on = draft.agents.includes(a);
                  return (
                    <button
                      key={a}
                      type="button"
                      className={`pill-opt ${on ? "active" : ""}`}
                      aria-pressed={on}
                      onClick={() =>
                        setDraft({ ...draft, agents: on ? draft.agents.filter((x) => x !== a) : [...draft.agents, a] })
                      }
                    >
                      {a}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          <div className="row-inline" style={{ justifyContent: "flex-end" }}>
            <button type="button" className="btn btn-sm" onClick={() => setEditing(false)} disabled={busy}>
              {T.cancel}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy}
              onClick={() =>
                void run(
                  () =>
                    api.updateMachine(m.name, {
                      display_name: draft.display_name,
                      max_running: draft.max_running === "" ? null : Number(draft.max_running),
                      max_worktrees: draft.max_worktrees === "" ? null : Number(draft.max_worktrees),
                      ...(isLocal ? {} : { agents: draft.agents }),
                    }),
                  T.machineSaved
                ).then(() => setEditing(false))
              }
            >
              {T.projectSave}
            </button>
          </div>
        </div>
      )}

      {m.running_tasks.length > 0 && (
        <div className="row-inline" style={{ flexWrap: "wrap" }}>
          {m.running_tasks.map((id) => (
            <button key={id} type="button" className="badge tone-indigo badge-xs mono badge-btn" onClick={() => onOpenTask(id)}>
              {id}
            </button>
          ))}
        </div>
      )}

      {!isLocal && projects && (
        <ul className="machine-projects">
          {Object.entries(projects).map(([slug, ok]) => (
            <li key={slug}>
              <ProjectIcon slug={slug} board={board} size={18} />
              <span>{board.projects[slug]?.name || slug}</span>
              {ok === true ? (
                <Check size={14} className="text-emerald" aria-label={T.machineHasProject} />
              ) : ok === false ? (
                <X size={14} className="text-rose" aria-label={T.machineLacksProject} />
              ) : (
                <span className="muted-text">—</span>
              )}
            </li>
          ))}
        </ul>
      )}

      {!isLocal && clone && (
        <div className={`callout ${clone.status === "failed" ? "callout-rose" : clone.status === "done" ? "callout-emerald" : ""}`}>
          <strong>{T.cloneStatus[clone.status]}</strong>
          {clone.error && <span>{clone.error}</span>}
          {clone.log.length > 0 && <pre className="clone-log mono">{clone.log.slice(-6).join("\n")}</pre>}
        </div>
      )}

      {!isLocal && missing.length > 0 && clone?.status !== "running" && (
        <div className="row-inline" style={{ flexWrap: "wrap" }}>
          <input
            className="input mono"
            style={{ flex: 1, minWidth: 180 }}
            value={destination}
            onChange={(e) => setDestination(e.target.value)}
            aria-label={T.cloneDestination}
          />
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={busy || !destination.trim()}
            onClick={() => void run(() => api.cloneToMachine(m.name, destination.trim()), T.cloneStarted)}
          >
            <Download size={13} aria-hidden /> {T.cloneMissing(missing.length)}
          </button>
        </div>
      )}

      <div className="machine-actions">
        {!isLocal && (
          <button type="button" className="btn btn-sm" disabled={checking || !m.online} onClick={() => void check()}>
            {checking ? T.machineChecking : T.machineCheckProjects}
          </button>
        )}
        {!editing && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setEditing(true)}>
            <Pencil size={13} aria-hidden /> {T.edit}
          </button>
        )}
        {!isLocal && (
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            disabled={busy}
            onClick={() => void run(() => api.updateMachine(m.name, { enabled: !m.enabled }))}
          >
            {m.enabled ? T.machinePause : T.machineResume}
          </button>
        )}
        {!isLocal && (
          <button
            type="button"
            className="btn btn-sm btn-ghost-danger"
            disabled={busy}
            onClick={() => {
              if (!window.confirm(T.machineRemoveConfirm(m.display_name))) return;
              void run(() => api.removeMachine(m.name, true), T.machineRemoved);
            }}
          >
            <Trash2 size={13} aria-hidden /> {T.remove}
          </button>
        )}
      </div>
    </article>
  );
};

/** Machines that run agents: pair a new worker, set its slots, clone projects onto it. */
export const MachinesView: React.FC<MachinesViewProps> = ({ board, onRefresh, onOpenTask, notify }) => {
  const machines = board.machines || [];
  const [adding, setAdding] = useState(false);
  const [preset, setPreset] = useState<OrcaEnvironment | null>(null);
  const [envs, setEnvs] = useState<OrcaEnvironment[]>([]);

  useEffect(() => {
    api
      .getOrcaEnvironments()
      .then((res) => setEnvs(res.environments))
      .catch(() => setEnvs([]));
  }, [machines.length]);

  const unused = useMemo(
    () => envs.filter((e) => !machines.some((m) => m.environment === e.name || m.name === e.name)),
    [envs, machines]
  );

  return (
    <div className="view-stack">
      <div className="row-inline" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <span className="muted-text">{T.machinesHint}</span>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          onClick={() => {
            setPreset(null);
            setAdding(true);
          }}
        >
          <Plus size={14} aria-hidden /> {T.machineAdd}
        </button>
      </div>

      {unused.length > 0 && (
        <div className="callout">
          <strong>{T.machineUnusedTitle}</strong>
          <div className="row-inline" style={{ flexWrap: "wrap" }}>
            {unused.map((e) => (
              <button
                key={e.id}
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setPreset(e);
                  setAdding(true);
                }}
              >
                <Server size={13} aria-hidden /> {e.name}
                {e.endpoint && <span className="muted-text mono"> {e.endpoint.replace(/^ws:\/\//, "")}</span>}
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="machine-grid">
        {machines.map((m) => (
          <MachineCard key={m.name} m={m} board={board} onRefresh={onRefresh} onOpenTask={onOpenTask} notify={notify} />
        ))}
      </div>

      {adding && (
        <AddMachineSheet
          board={board}
          preset={preset}
          onClose={() => setAdding(false)}
          onAdded={async (name) => {
            setAdding(false);
            notify(T.machineAdded(name));
            await onRefresh();
          }}
        />
      )}
    </div>
  );
};
