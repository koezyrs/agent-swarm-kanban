import React, { useState } from "react";
import { api } from "../api";
import { T } from "../i18n";
import type { Task } from "../types";
import { Sheet, SheetCloseButton } from "./Sheet";

interface BuildConfirmSheetProps {
  buildId: string;
  /** Version or id shown in the title. */
  label: string;
  projectName: string;
  /** Tasks still waiting in this build; updates with every board refresh. */
  tasks: Task[];
  onClose: () => void;
  onConfirmed: (done: string[], reopened: string[]) => void;
}

/**
 * Confirm a whole build at once: every task is "Ổn" by default; an unticked task
 * needs one line that says what is wrong, and goes back to the AI.
 */
export const BuildConfirmSheet: React.FC<BuildConfirmSheetProps> = ({
  buildId,
  label,
  projectName,
  tasks,
  onClose,
  onConfirmed,
}) => {
  // Unticked tasks and their problem text. Kept here so board refreshes do not reset it.
  const [failed, setFailed] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const ids = new Set(tasks.map((t) => t.id));
  const failedIds = Object.keys(failed).filter((id) => ids.has(id));
  const okIds = tasks.filter((t) => failed[t.id] === undefined).map((t) => t.id);
  const missingText = failedIds.filter((id) => failed[id].trim() === "").length;
  const dirty = failedIds.length > 0;

  const toggle = (taskId: string, ok: boolean) => {
    setFailed((prev) => {
      const next = { ...prev };
      if (ok) delete next[taskId];
      else next[taskId] = next[taskId] ?? "";
      return next;
    });
  };

  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await api.confirmBuild(buildId, {
        ok: okIds,
        failed: Object.fromEntries(failedIds.map((id) => [id, failed[id].trim()])),
      });
      onConfirmed(res.done || [], res.reopened || []);
      onClose();
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet onClose={onClose} dirty={dirty} label={T.confirmSheetTitle(label)}>
      <div className="row-between">
        <div className="sheet-title-block">
          <h3 className="sheet-title">{T.confirmSheetTitle(label)}</h3>
          <span className="muted-text">{projectName}</span>
        </div>
        <SheetCloseButton />
      </div>

      {tasks.length === 0 ? (
        <p className="att-note">{T.confirmSheetEmpty}</p>
      ) : (
        <>
          <p className="att-note">{T.confirmSheetHint}</p>
          <ul className="confirm-list">
            {tasks.map((t) => {
              const isFailed = failed[t.id] !== undefined;
              return (
                <li key={t.id} className={`confirm-row ${isFailed ? "is-failed" : ""}`}>
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={!isFailed}
                      disabled={busy}
                      onChange={(e) => toggle(t.id, e.target.checked)}
                    />
                    <span className="confirm-row-text">
                      <span className="mono card-id">{t.id}</span> {t.title}
                    </span>
                    <span className={`badge badge-xs ${isFailed ? "tone-rose" : "tone-emerald"}`}>
                      {isFailed ? T.testFailed : T.testOk}
                    </span>
                  </label>
                  {isFailed && (
                    <input
                      className="input"
                      placeholder={T.confirmFailedPlaceholder}
                      aria-label={`${t.id}: ${T.confirmFailedPlaceholder}`}
                      value={failed[t.id]}
                      disabled={busy}
                      autoFocus
                      onChange={(e) => setFailed((prev) => ({ ...prev, [t.id]: e.target.value }))}
                    />
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}

      {err && (
        <div className="inline-error" role="alert">
          {err}
        </div>
      )}
      {missingText > 0 && <div className="att-note">{T.confirmNeedText(missingText)}</div>}

      <div className="row-end">
        <button type="button" className="btn" disabled={busy} onClick={onClose}>
          {T.cancel}
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy || missingText > 0}
          onClick={() => void submit()}
        >
          {busy
            ? T.confirmSubmitting
            : tasks.length === 0
              ? T.confirmSubmitEmpty
              : T.confirmSubmit(okIds.length, failedIds.length)}
        </button>
      </div>
    </Sheet>
  );
};
