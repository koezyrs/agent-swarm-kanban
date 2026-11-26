import React, { useCallback, useMemo, useState } from "react";
import { Inbox } from "lucide-react";
import { T } from "../i18n";
import type { AttentionAction, BoardPayload, Task } from "../types";
import { InboxCard } from "./InboxCard";
import { QuickAdd, type QuickDraft } from "./QuickAdd";

interface InboxViewProps {
  board: BoardPayload;
  draft: QuickDraft;
  onDraftChange: (next: QuickDraft) => void;
  notify: (msg: string) => void;
  onRefresh: () => void;
  onOpenTask: (taskId: string) => void;
  onResolved: (task: Task, action: AttentionAction) => void;
}

/** The main screen: only the tasks that wait on the person, oldest first. */
export const InboxView: React.FC<InboxViewProps> = ({
  board,
  draft,
  onDraftChange,
  notify,
  onRefresh,
  onOpenTask,
  onResolved,
}) => {
  // Cards resolved here are hidden at once, until the server reports a new attention.
  const [hidden, setHidden] = useState<Record<string, string>>({});

  const items = useMemo(() => {
    const list: Task[] = [];
    for (const t of board.tasks) {
      const att = board.attention?.[t.id];
      if (att && hidden[t.id] !== att.since) list.push(t);
    }
    return list.sort((a, b) =>
      (board.attention[a.id].since || "").localeCompare(board.attention[b.id].since || "")
    );
  }, [board.tasks, board.attention, hidden]);

  const handleResolved = useCallback(
    (task: Task, action: AttentionAction) => {
      const since = board.attention?.[task.id]?.since;
      if (since) setHidden((prev) => ({ ...prev, [task.id]: since }));
      onResolved(task, action);
    },
    [board.attention, onResolved]
  );

  return (
    <div className="view-stack">
      <div className="page-header">
        <div className="page-title-block">
          <h1>{T.inboxTitle}</h1>
          <p className="page-subtitle">{T.inboxSubtitle(items.length)}</p>
        </div>
      </div>

      <QuickAdd board={board} draft={draft} onDraftChange={onDraftChange} notify={notify} onCreated={onRefresh} />

      {items.length === 0 ? (
        <div className="empty-state">
          <Inbox size={28} aria-hidden />
          <strong>{T.inboxEmpty}</strong>
          <span>{T.inboxEmptyHint}</span>
        </div>
      ) : (
        <div className="inbox-list">
          {items.map((t) => {
            const att = board.attention[t.id];
            return (
              <InboxCard
                key={`${t.id}-${att.kind}`}
                task={t}
                attention={att}
                board={board}
                onResolved={handleResolved}
                onOpen={() => onOpenTask(t.id)}
              />
            );
          })}
        </div>
      )}
    </div>
  );
};
