import React, { useEffect, useRef, useState } from "react";
import { Archive, Search, Undo2 } from "lucide-react";
import { api } from "../api";
import { T, WORKSPACES, formatTime, workspaceLabel, workspaceOf } from "../i18n";
import type { ArchivedTask, BoardPayload, Workspace } from "../types";

interface ArchiveViewProps {
  board: BoardPayload;
  /** True while the page is on screen; the list reloads each time it is shown. */
  active: boolean;
  notify: (msg: string) => void;
  onRefresh: () => void;
}

const SEARCH_DELAY_MS = 300;

/** Completed tasks that were put away from the board, with search and restore. */
export const ArchiveView: React.FC<ArchiveViewProps> = ({ board, active, notify, onRefresh }) => {
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [workspace, setWorkspace] = useState<Workspace | "">("");
  const [rows, setRows] = useState<ArchivedTask[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [restoring, setRestoring] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const seq = useRef(0);

  useEffect(() => {
    const id = window.setTimeout(() => setQuery(search.trim()), SEARCH_DELAY_MS);
    return () => window.clearTimeout(id);
  }, [search]);

  useEffect(() => {
    if (!active) return;
    const mine = ++seq.current;
    api
      .listArchive(query, workspace)
      .then((res) => {
        if (mine !== seq.current) return;
        setRows(res.tasks || []);
        setErr(null);
      })
      .catch((ex) => {
        if (mine === seq.current) setErr((ex as Error).message);
      });
  }, [active, query, workspace, reloadKey]);

  const restore = async (task: ArchivedTask) => {
    setRestoring(task.id);
    try {
      await api.restoreArchived(task.id);
      notify(T.restored(task.id));
      setRows((prev) => (prev ? prev.filter((r) => r.id !== task.id) : prev));
      setReloadKey((n) => n + 1);
      onRefresh();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setRestoring(null);
    }
  };

  const filtersOn = query !== "" || workspace !== "";

  return (
    <div className="view-stack">
      <div className="page-header">
        <div className="page-title-block">
          <h1>{T.archiveTitle}</h1>
          <p className="page-subtitle">{T.archiveSubtitle}</p>
        </div>
        <div className="page-controls">
          <div className="search-wrap">
            <Search size={14} className="search-icon" aria-hidden />
            <input
              className="input search-input"
              placeholder={T.archiveSearch}
              aria-label={T.archiveSearch}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
        </div>
      </div>

      <div className="segmented workspace-tabs" role="tablist">
        {[{ id: "" as const, label: T.archiveAllWorkspaces }, ...WORKSPACES].map((w) => (
          <button
            key={w.id || "all"}
            type="button"
            role="tab"
            aria-selected={workspace === w.id}
            className={`seg-btn ${workspace === w.id ? "active" : ""}`}
            onClick={() => setWorkspace(w.id)}
          >
            {w.label}
          </button>
        ))}
      </div>

      {err && (
        <div className="inline-error" role="alert">
          {err}
        </div>
      )}

      {rows === null ? (
        !err && <div className="muted-text">{T.archiveLoading}</div>
      ) : rows.length === 0 ? (
        <div className="empty-state">
          <Archive size={28} aria-hidden />
          <strong>{filtersOn ? T.archiveNoMatch : T.archiveEmpty}</strong>
        </div>
      ) : (
        <ul className="archive-list">
          {rows.map((t) => (
            <li key={t.id} className="archive-row">
              <div className="archive-main">
                <div className="archive-meta">
                  <span className="mono card-id">{t.id}</span>
                  <span className="card-project">{board.projects[t.project_slug]?.name || t.project_slug}</span>
                  <span className="badge tone-neutral badge-xs">{workspaceLabel(workspaceOf(t.project_slug, board))}</span>
                  {t.build_version && (
                    <span className="badge tone-sky badge-xs">{T.buildVersion(t.build_version)}</span>
                  )}
                </div>
                <div className="archive-title">{t.title}</div>
                {t.archived_at && <div className="att-note">{T.archivedAt(formatTime(t.archived_at))}</div>}
              </div>
              <button
                type="button"
                className="btn btn-sm"
                disabled={restoring === t.id}
                onClick={() => void restore(t)}
              >
                <Undo2 size={13} aria-hidden /> {T.restore}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};
