import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronRight, Lightbulb, MessageSquareText } from "lucide-react";
import { api } from "../api";
import { openAgentChat } from "../openChat";
import { T } from "../i18n";
import type { Attention, AttentionAction, BoardPayload, ResolveAction, Task, TaskDetailPayload } from "../types";
import { AgentBubble, useAgentMessage } from "./AgentBubble";
import { MarkdownLite } from "./MarkdownLite";
import { ImageGallery } from "./ReviewBrief";

interface AttentionCardProps {
  task: Task;
  attention: Attention;
  projectName: string;
  /** Inbox lists every workspace, so each card says which one it is from. */
  workspaceLabel?: string;
  /** Inbox shows the task id, project and title; the drawer already has them. */
  showTaskHeader?: boolean;
  /** Task detail from the drawer. Without it the card loads detail itself when it needs images. */
  detail?: TaskDetailPayload | null;
  onResolved: (task: Task, action: AttentionAction) => void;
  onOpen?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  /**
   * Drawer layout: the agent's latest message first, the buttons, and Agent Swarm's own
   * explanation folded away. Needs `board` for the agent's name.
   */
  compact?: boolean;
  board?: BoardPayload;
}

const takesText = (a?: AttentionAction | null) => Boolean(a && (a.needs_text || a.optional_text));

/** Review images belong to decisions about what the person sees. */
export function attentionWantsImages(task: Pick<Task, "status">, attention: Attention): boolean {
  return (
    task.status === "ready_for_human" ||
    attention.kind === "choose" ||
    attention.kind === "agent_needs_you"
  );
}

/** What a task needs from the person, with the answer form and the action buttons. */
export const AttentionCard: React.FC<AttentionCardProps> = ({
  task,
  attention,
  projectName,
  workspaceLabel,
  showTaskHeader = false,
  detail: detailProp,
  onResolved,
  onOpen,
  onDirtyChange,
  compact = false,
  board,
}) => {
  const actions = attention.actions || [];
  const questions = attention.questions || [];
  const primary = actions.find((a) => a.primary) || actions[0] || null;
  const defaultPending = takesText(primary) ? primary!.id : null;

  const [pendingId, setPendingId] = useState(defaultPending);
  const [text, setText] = useState("");
  const [answers, setAnswers] = useState<Record<string, string[]>>({});
  const [picks, setPicks] = useState<Record<string, string[]>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  // The agent's chat question is the whole point of a "chat" card: never clamp it.
  const [expanded, setExpanded] = useState(attention.kind === "chat");
  const [overflowing, setOverflowing] = useState(false);
  const [checked, setChecked] = useState<Record<number, boolean>>({});
  // Optional notes stay behind a small link so every card is not a big form.
  const [noteOpen, setNoteOpen] = useState(false);
  const rootRef = useRef<HTMLElement>(null);
  const detailRef = useRef<HTMLDivElement>(null);

  const pending = actions.find((a) => a.id === pendingId) || null;
  const mainAction = pending || primary;
  const otherActions = actions.filter((a) => a !== mainAction);

  const wantsImages = attentionWantsImages(task, attention);
  const [ownDetail, setOwnDetail] = useState<TaskDetailPayload | null>(null);
  const [visible, setVisible] = useState(false);
  const [detailErr, setDetailErr] = useState<string | null>(null);
  const detail = detailProp !== undefined ? detailProp : ownDetail;

  useEffect(() => {
    if (!wantsImages || detailProp !== undefined || visible) return;
    const el = rootRef.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const obs = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) setVisible(true);
    });
    obs.observe(el);
    return () => obs.disconnect();
  }, [wantsImages, detailProp, visible]);

  useEffect(() => {
    if (!wantsImages || detailProp !== undefined || !visible) return;
    let cancelled = false;
    api
      .getTaskDetail(task.id)
      .then((d) => {
        if (!cancelled) {
          setOwnDetail(d);
          setDetailErr(null);
        }
      })
      .catch((ex) => {
        if (!cancelled) setDetailErr((ex as Error).message);
      });
    return () => {
      cancelled = true;
    };
  }, [wantsImages, detailProp, visible, task.id, task.updated_at]);

  useLayoutEffect(() => {
    const el = detailRef.current;
    if (!el || expanded) return;
    const measure = () => setOverflowing(el.scrollHeight > el.clientHeight + 4);
    measure();
    // Re-measure when the card becomes visible (a hidden tab measures as 0) or resizes.
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [attention.detail, expanded]);

  const dirty = text.trim() !== "" || Object.values(answers).some((v) => v.length > 0);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);

  const allAnswered = questions.length > 0 && questions.every((q) => (answers[q.id] || []).length > 0);
  const canSend = (a: AttentionAction) => !a.needs_text || text.trim() !== "" || allAnswered;

  const toggleAnswer = (qid: string, option: string, multiple: boolean) => {
    setAnswers((prev) => {
      const cur = prev[qid] || [];
      const next = multiple
        ? cur.includes(option)
          ? cur.filter((o) => o !== option)
          : [...cur, option]
        : cur.includes(option)
          ? []
          : [option];
      return { ...prev, [qid]: next };
    });
  };

  const pickImage = (group: string, label: string) => {
    const cur = picks[group] || [];
    const next = cur.includes(label) ? cur.filter((l) => l !== label) : [...cur, label].sort();
    setPicks((prev) => ({ ...prev, [group]: next }));
    if (!takesText(pending)) {
      const textAction = takesText(primary) ? primary : actions.find(takesText);
      if (textAction) setPendingId(textAction.id);
    }
    setText((prev) => {
      const prefix = T.imagePickLine(group, "");
      const kept = prev
        .split("\n")
        .filter((l) => !l.startsWith(prefix))
        .join("\n")
        .trimEnd();
      const line = next.length > 0 ? T.imagePickLine(group, next.join(", ")) : "";
      return [kept, line].filter(Boolean).join("\n");
    });
  };

  const openSession = async () => {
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

  const send = async (action: AttentionAction) => {
    if (action.id === "open_session") {
      void openSession();
      return;
    }
    if (action.confirm && !window.confirm(action.confirm)) return;
    const chosen = Object.fromEntries(Object.entries(answers).filter(([, v]) => v.length > 0));
    // Chip answers go in `answers`; the server folds them into the message for the agent.
    const body = takesText(action) ? text.trim() : "";
    setBusy(true);
    setErr(null);
    try {
      await api.resolveTask(task.id, {
        action: action.id as ResolveAction,
        ...(body ? { text: body } : {}),
        ...(Object.keys(chosen).length > 0 ? { answers: chosen } : {}),
      });
      setText("");
      setAnswers({});
      setNoteOpen(false);
      onResolved(task, action);
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const choose = (action: AttentionAction) => {
    if (takesText(action)) {
      setPendingId(action.id);
      return;
    }
    void send(action);
  };

  const images = useMemo(() => detail?.brief?.images || [], [detail]);
  const agent = useAgentMessage(task.id, `${attention.since}:${attention.kind}`, compact);
  const chatText = attention.kind === "chat" ? attention.detail : "";
  const canOpenChat = compact && !actions.some((a) => a.id === "open_session") && Boolean(agent.message?.session_open);
  const hasWhy = Boolean(
    attention.plain ||
      attention.decision ||
      attention.recommend ||
      (attention.open_problems || []).length ||
      (attention.detail && !chatText) ||
      (attention.risk && attention.risk_reason)
  );

  return (
    <article ref={rootRef} className={`att-card ${compact ? "att-card-compact" : ""}`} aria-label={attention.title}>
      {showTaskHeader && (
        <div className="att-meta">
          <span className="mono">{task.id}</span>
          <span aria-hidden>·</span>
          <span className="att-project">{projectName}</span>
          {workspaceLabel && <span className="badge tone-neutral badge-xs">{workspaceLabel}</span>}
          <span aria-hidden>·</span>
          <button type="button" className="att-task-title" onClick={onOpen}>
            {task.title}
          </button>
        </div>
      )}
      <div className="att-title-row">
        <div className="att-title">{attention.title}</div>
        {attention.risk && (
          <span
            className={`badge ${
              attention.risk === "high" ? "tone-rose" : attention.risk === "medium" ? "tone-amber" : "tone-emerald"
            }`}
            title={attention.risk_reason || undefined}
          >
            {T.riskLabel[attention.risk]}
          </span>
        )}
      </div>

      {compact && board && (
        <AgentBubble
          board={board}
          message={agent.message}
          loading={agent.loading}
          onReload={agent.reload}
          fallback={chatText}
          fallbackFromAgent={Boolean(chatText)}
        />
      )}
      {compact ? (
        hasWhy && (
          <details className="att-why">
            <summary>{T.hqExplains}</summary>
            <div className="att-why-body">
      {attention.plain && <p className="att-plain">{attention.plain}</p>}
      {attention.risk && attention.risk !== "low" && attention.risk_reason && (
        <p className="att-note">{attention.risk_reason}</p>
      )}

      {(attention.open_problems || []).length > 0 && (
        <div className="att-block">
          <div className="att-block-title">{T.openProblemsLabel}</div>
          <ul className="att-list" aria-label={T.openProblemsLabel}>
            {attention.open_problems!.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </div>
      )}

      {attention.decision && (
        <div className="callout callout-amber att-decision">
          <strong>{T.decisionLabel}</strong>
          <span>{attention.decision}</span>
        </div>
      )}

      {attention.detail && attention.detail_is_technical && (
        <details className="att-tech">
          <summary>{T.technicalDetail}</summary>
          <MarkdownLite content={attention.detail} />
        </details>
      )}

      {attention.detail && !attention.detail_is_technical && !chatText && (
        <div className="att-detail-wrap">
          <div ref={detailRef} className={`att-detail ${expanded ? "expanded" : ""}`}>
            <MarkdownLite content={attention.detail} />
          </div>
          {attention.kind !== "chat" && (overflowing || expanded) && (
            <button type="button" className="link-btn" onClick={() => setExpanded((v) => !v)}>
              {expanded ? T.showLess : T.showMore}
            </button>
          )}
        </div>
      )}

              {attention.recommend && (
                <div className="att-recommend">
                  <Lightbulb size={14} aria-hidden />
                  <span>
                    <strong>{T.recommendLabel}:</strong> {attention.recommend}
                  </span>
                </div>
              )}
            </div>
          </details>
        )
      ) : (
        <>
      {attention.plain && <p className="att-plain">{attention.plain}</p>}
      {attention.risk && attention.risk !== "low" && attention.risk_reason && (
        <p className="att-note">{attention.risk_reason}</p>
      )}

      {(attention.open_problems || []).length > 0 && (
        <div className="att-block">
          <div className="att-block-title">{T.openProblemsLabel}</div>
          <ul className="att-list" aria-label={T.openProblemsLabel}>
            {attention.open_problems!.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </div>
      )}

      {attention.decision && (
        <div className="callout callout-amber att-decision">
          <strong>{T.decisionLabel}</strong>
          <span>{attention.decision}</span>
        </div>
      )}

      {attention.detail && attention.detail_is_technical && (
        <details className="att-tech">
          <summary>{T.technicalDetail}</summary>
          <MarkdownLite content={attention.detail} />
        </details>
      )}

      {attention.detail && !attention.detail_is_technical && (
        <div className="att-detail-wrap">
          <div ref={detailRef} className={`att-detail ${expanded ? "expanded" : ""}`}>
            <MarkdownLite content={attention.detail} />
          </div>
          {attention.kind !== "chat" && (overflowing || expanded) && (
            <button type="button" className="link-btn" onClick={() => setExpanded((v) => !v)}>
              {expanded ? T.showLess : T.showMore}
            </button>
          )}
        </div>
      )}

        </>
      )}

      {(attention.checklist || []).length > 0 && (
        <div className="att-block">
          <div className="att-block-title">
            {T.checklistLabel} ({Object.values(checked).filter(Boolean).length}/{attention.checklist!.length})
          </div>
          <ul className="att-checklist" aria-label={T.checklistLabel}>
            {attention.checklist!.map((step, i) => (
              <li key={i}>
                <label>
                  <input
                    type="checkbox"
                    checked={Boolean(checked[i])}
                    onChange={(e) => setChecked((prev) => ({ ...prev, [i]: e.target.checked }))}
                  />
                  <span>{step}</span>
                </label>
              </li>
            ))}
          </ul>
        </div>
      )}

      {questions.map((q) => (
        <fieldset key={q.id} className="att-question">
          <legend>
            {q.question}
            {q.multiple && <span className="att-question-hint"> · {T.questionMulti}</span>}
          </legend>
          <div className="pill-group">
            {q.options.map((opt) => {
              const on = (answers[q.id] || []).includes(opt);
              return (
                <button
                  key={opt}
                  type="button"
                  className={`pill-opt ${on ? "active" : ""}`}
                  aria-pressed={on}
                  disabled={busy}
                  onClick={() => toggleAnswer(q.id, opt, q.multiple)}
                >
                  {opt}
                </button>
              );
            })}
          </div>
        </fieldset>
      ))}

      {wantsImages && images.length > 0 && (
        <ImageGallery images={images} taskId={task.id} picks={picks} onPick={pickImage} />
      )}
      {wantsImages && !detail && visible && detailProp === undefined && (
        <div className="att-note">{detailErr ? T.error(detailErr) : T.imagesLoading}</div>
      )}

      {takesText(pending) && !pending!.needs_text && !noteOpen && text === "" && (
        <button type="button" className="link-btn att-add-note" onClick={() => setNoteOpen(true)}>
          {T.addNote}
        </button>
      )}

      {takesText(pending) && (pending!.needs_text || noteOpen || text !== "") && (
        <textarea
          className="textarea"
          rows={3}
          placeholder={pending!.needs_text ? T.textRequired : T.textOptional}
          value={text}
          disabled={busy}
          onChange={(e) => setText(e.target.value)}
        />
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

      {!compact && attention.recommend && (
        <div className="att-recommend">
          <Lightbulb size={14} aria-hidden />
          <span>
            <strong>{T.recommendLabel}:</strong> {attention.recommend}
          </span>
        </div>
      )}

      <div className="att-actions">
        {canOpenChat && (
          <button type="button" className="btn" disabled={busy} onClick={() => void openSession()}>
            <MessageSquareText size={14} aria-hidden /> {T.inboxOpenChat}
          </button>
        )}
        {mainAction && (
          <button
            type="button"
            className={`btn ${mainAction.danger ? "btn-rose" : "btn-primary"} att-main-btn`}
            disabled={busy || !canSend(mainAction)}
            title={mainAction.hint}
            onClick={() => void send(mainAction)}
          >
            {mainAction.label}
          </button>
        )}
        {pending && pending !== primary && (
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => setPendingId(defaultPending)}
          >
            {T.cancel}
          </button>
        )}
        {onOpen && (
          <button type="button" className="link-btn att-open" onClick={onOpen}>
            {T.openDetail} <ChevronRight size={14} aria-hidden />
          </button>
        )}
      </div>
      {!compact && mainAction?.hint && <div className="att-note">{mainAction.hint}</div>}

      {compact && otherActions.length > 0 && (
        <div className="att-choice-row">
          {otherActions.map((a) => (
            <button
              key={a.id}
              type="button"
              className={`btn btn-sm ${a.danger ? "btn-ghost-danger" : ""}`}
              title={a.hint}
              disabled={busy}
              onClick={() => choose(a)}
            >
              {a.label}
            </button>
          ))}
        </div>
      )}

      {!compact && otherActions.length > 0 && (
        <div className="att-choices">
          <div className="att-block-title">{T.otherChoices}</div>
          <ul className="att-choice-list" aria-label={T.otherChoices}>
            {otherActions.map((a) => (
              <li key={a.id}>
                <button
                  type="button"
                  className={`btn btn-sm ${a.danger ? "btn-ghost-danger" : ""}`}
                  disabled={busy}
                  onClick={() => choose(a)}
                >
                  {a.label}
                </button>
                {a.hint && <span className="att-note">{a.hint}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </article>
  );
};
