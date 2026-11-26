import React, { useEffect, useRef, useState } from "react";
import { ChevronRight, MessageSquareText, MoreHorizontal } from "lucide-react";
import { api } from "../api";
import { openAgentChat } from "../openChat";
import { T, shortTime } from "../i18n";
import type { Attention, AttentionAction, BoardPayload, ResolveAction, Task } from "../types";
import { AgentBubble, useAgentMessage } from "./AgentBubble";
import { ProjectIcon } from "./ProjectIcon";

interface InboxCardProps {
  task: Task;
  attention: Attention;
  board: BoardPayload;
  onResolved: (task: Task, action: AttentionAction) => void;
  onOpen: () => void;
}


/** Tone of the status dot: what kind of answer the task waits for. */
export function kindTone(att: Attention): string {
  if (att.kind === "chat" || att.kind === "agent_needs_you" || att.kind === "choose" || att.kind === "answer")
    return "indigo";
  if (att.kind === "approve") return "emerald";
  if (att.kind === "stuck" || att.kind === "stopped") return "rose";
  return "amber";
}

/**
 * One task waiting on the person, kept short: what the agent last said in its Orca
 * chat, and the buttons. Agent Swarm's longer explanation lives in the task drawer.
 */
export const InboxCard: React.FC<InboxCardProps> = ({ task, attention, board, onResolved, onOpen }) => {
  const rootRef = useRef<HTMLElement>(null);
  const [visible, setVisible] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [pending, setPending] = useState<AttentionAction | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const actions = attention.actions || [];
  const openAction = actions.find((a) => a.id === "open_session");
  const decisions = actions.filter((a) => a.id !== "open_session");
  const primary = decisions.find((a) => a.primary) || (attention.kind === "chat" ? null : decisions[0]) || null;
  const others = decisions.filter((a) => a !== primary);

  // Load the agent's message only when the card is on screen.
  useEffect(() => {
    const el = rootRef.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const obs = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setVisible(true);
        obs.disconnect();
      }
    });
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  // A new attention (another question, another stop) means a new message.
  const { message, loading, reload } = useAgentMessage(task.id, `${attention.since}:${attention.kind}`, visible);
  const chatText = attention.kind === "chat" ? attention.detail : "";
  const canOpenChat = Boolean(openAction || message?.session_open);

  const openChat = async () => {
    setBusy(true);
    setErr(null);
    setInfo(null);
    try {
      setInfo(await openAgentChat(task));
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const send = async (action: AttentionAction, note: string) => {
    if (action.confirm && !window.confirm(action.confirm)) return;
    setBusy(true);
    setErr(null);
    try {
      await api.resolveTask(task.id, {
        action: action.id as ResolveAction,
        ...(note.trim() ? { text: note.trim() } : {}),
      });
      setPending(null);
      setText("");
      onResolved(task, action);
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const choose = (action: AttentionAction) => {
    setMoreOpen(false);
    if (attention.questions?.length) {
      onOpen();
      return;
    }
    if (action.needs_text) {
      setPending(action);
      return;
    }
    void send(action, "");
  };

  const project = board.projects[task.project_slug];
  const machine =
    task.machine && task.machine !== "local"
      ? board.machines?.find((m) => m.name === task.machine)?.display_name || task.machine
      : null;

  return (
    <article ref={rootRef} className="inbox-card" aria-label={`${task.id} ${task.title}`}>
      <header className="inbox-card-head">
        <ProjectIcon slug={task.project_slug} board={board} size={32} />
        <div className="inbox-card-titles">
          <button type="button" className="inbox-card-title" onClick={onOpen}>
            {task.title}
          </button>
          <div className="inbox-card-sub">
            <span className={`dot tone-dot-${kindTone(attention)}`} aria-hidden />
            <span className="inbox-card-status">{attention.title}</span>
            <span aria-hidden>·</span>
            <span>{project?.name || task.project_slug}</span>
            <span aria-hidden>·</span>
            <span className="mono">{task.id}</span>
            {machine && (
              <>
                <span aria-hidden>·</span>
                <span>{machine}</span>
              </>
            )}
            {attention.since && (
              <>
                <span aria-hidden>·</span>
                <span>{shortTime(attention.since)}</span>
              </>
            )}
          </div>
        </div>
      </header>

      <AgentBubble
        board={board}
        message={message}
        loading={loading}
        onReload={reload}
        fallback={chatText || attention.plain || attention.detail || ""}
        fallbackFromAgent={Boolean(chatText)}
      />

      {pending && (
        <div className="inbox-reply">
          <textarea
            className="textarea"
            rows={3}
            autoFocus
            placeholder={pending.needs_text ? T.textRequired : T.textOptional}
            value={text}
            disabled={busy}
            onChange={(e) => setText(e.target.value)}
          />
          <div className="inbox-actions">
            <button
              type="button"
              className={`btn btn-sm ${pending.danger ? "btn-rose" : "btn-primary"}`}
              disabled={busy || (pending.needs_text && !text.trim())}
              onClick={() => void send(pending, text)}
            >
              {pending.label}
            </button>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setPending(null)}>
              {T.cancel}
            </button>
          </div>
        </div>
      )}

      {err && (
        <div className="inline-error" role="alert">
          {err}
        </div>
      )}
      {info && (
        <div className="att-note" role="status">
          {info}
        </div>
      )}

      {!pending && (
        <div className="inbox-actions">
          {canOpenChat && (
            <button
              type="button"
              className={`btn btn-sm ${primary ? "" : "btn-primary"}`}
              disabled={busy}
              onClick={() => void openChat()}
            >
              <MessageSquareText size={14} aria-hidden /> {T.inboxOpenChat}
            </button>
          )}
          {primary && (
            <button
              type="button"
              className={`btn btn-sm ${primary.danger ? "btn-rose" : "btn-primary"}`}
              disabled={busy}
              title={primary.hint}
              onClick={() => choose(primary)}
            >
              {primary.label}
            </button>
          )}
          {others.length > 0 && (
            <div className="inbox-more">
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                aria-expanded={moreOpen}
                aria-label={T.moreActions}
                title={T.moreActions}
                onClick={() => setMoreOpen((v) => !v)}
              >
                <MoreHorizontal size={15} />
              </button>
              {moreOpen && (
                <div className="inbox-menu" role="menu">
                  {others.map((a) => (
                    <button
                      key={a.id}
                      type="button"
                      role="menuitem"
                      className={a.danger ? "danger" : ""}
                      title={a.hint}
                      disabled={busy}
                      onClick={() => choose(a)}
                    >
                      {a.label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
          <button type="button" className="link-btn inbox-detail" onClick={onOpen}>
            {T.inboxDetail} <ChevronRight size={14} aria-hidden />
          </button>
        </div>
      )}
    </article>
  );
};
