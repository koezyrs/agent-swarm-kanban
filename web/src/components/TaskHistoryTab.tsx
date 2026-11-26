import React, { useMemo } from "react";
import { T, formatTime, providerLabel, roleLabel, runStatusLabel } from "../i18n";
import type { Comment, ProviderConfig, RunRecord } from "../types";
import { MarkdownLite } from "./MarkdownLite";

interface TaskHistoryTabProps {
  runs: RunRecord[];
  comments: Comment[];
  providers: Record<string, ProviderConfig>;
}

type Entry =
  | { kind: "run"; at: string; run: RunRecord }
  | { kind: "comment"; at: string; comment: Comment };

/** Comments and agent runs in one timeline, newest first. */
export const TaskHistoryTab: React.FC<TaskHistoryTabProps> = ({ runs, comments, providers }) => {
  const entries = useMemo(() => {
    const list: Entry[] = [
      ...runs.map((run) => ({ kind: "run" as const, at: run.started_at, run })),
      ...comments.map((comment) => ({ kind: "comment" as const, at: comment.created_at, comment })),
    ];
    return list.sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
  }, [runs, comments]);

  if (entries.length === 0) return <div className="muted-text">{T.historyEmpty}</div>;

  return (
    <ol className="timeline">
      {entries.map((e) => {
        if (e.kind === "run") {
          const r = e.run;
          return (
            <li key={`run-${r.run_id}`} className="timeline-item">
              <div className="timeline-head">
                <strong>
                  {roleLabel(r.role)} · {providerLabel(r.provider, providers)}
                </strong>
                <span className="badge tone-neutral">
                  {runStatusLabel(r.status)}
                  {r.duration_seconds != null ? ` · ${Math.round(r.duration_seconds / 60)} phút` : ""}
                </span>
                <span className="timeline-time">{formatTime(r.started_at)}</span>
              </div>
              {r.summary && <div className="timeline-body muted-text">{r.summary}</div>}
              {r.raw_error && <div className="timeline-body inline-error">{r.raw_error}</div>}
            </li>
          );
        }
        const c = e.comment;
        const human = c.author === "human";
        return (
          <li key={`c-${c.id}`} className={`timeline-item ${human ? "human" : ""}`}>
            <div className="timeline-head">
              <strong>{human ? T.you : c.author}</strong>
              <span className="timeline-time">{formatTime(c.created_at)}</span>
            </div>
            <div className="timeline-body">
              <MarkdownLite content={c.body} />
            </div>
          </li>
        );
      })}
    </ol>
  );
};
