import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { MessageSquareText, RefreshCw } from "lucide-react";
import { api } from "../api";
import { T, providerLabel, roleLabel } from "../i18n";
import type { AgentMessage, BoardPayload } from "../types";
import { MarkdownLite } from "./MarkdownLite";

/** The agent's latest message for a task; reloads when `key` changes and `enabled` is true. */
export function useAgentMessage(taskId: string, key: string, enabled: boolean) {
  const [message, setMessage] = useState<AgentMessage | null>(null);
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  const load = useCallback(
    (refresh = false) => {
      const mine = ++seq.current;
      setLoading(true);
      api
        .getAgentMessage(taskId, refresh)
        .then((m) => mine === seq.current && setMessage(m))
        .catch(() => mine === seq.current && setMessage(null))
        .finally(() => mine === seq.current && setLoading(false));
    },
    [taskId]
  );

  useEffect(() => {
    if (enabled) load();
  }, [enabled, key, load]);

  return { message, loading, reload: () => load(true) };
}

interface AgentBubbleProps {
  board: BoardPayload;
  message: AgentMessage | null;
  loading: boolean;
  onReload: () => void;
  /** Shown while the agent has no message (the chat question, or HQ's short note). */
  fallback?: string;
  fallbackFromAgent?: boolean;
  /** Lines shown before "Xem thêm"; 0 = never clamp. */
  clamp?: boolean;
}

/** What the agent last said in its Orca session, shown like a chat bubble. */
export const AgentBubble: React.FC<AgentBubbleProps> = ({
  board,
  message,
  loading,
  onReload,
  fallback = "",
  fallbackFromAgent = false,
  clamp = true,
}) => {
  const bodyRef = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(!clamp);
  const [overflowing, setOverflowing] = useState(false);
  const body = message?.text || fallback;
  const fromAgent = Boolean(message?.text) || fallbackFromAgent;
  const who = message?.role
    ? `${roleLabel(message.role)}${message.provider ? ` · ${providerLabel(message.provider, board.providers)}` : ""}`
    : T.inboxAgent;

  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el || expanded) return;
    const measure = () => setOverflowing(el.scrollHeight > el.clientHeight + 4);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [body, expanded]);

  if (!body) {
    return <div className="inbox-msg from-hq muted-text">{loading ? T.loading : T.inboxNoMessage}</div>;
  }
  return (
    <div className={`inbox-msg ${fromAgent ? "from-agent" : "from-hq"}`}>
      <div className="inbox-msg-who">
        <MessageSquareText size={13} aria-hidden />
        <span>{fromAgent ? who : T.inboxHqNote}</span>
        {message?.source === "result" && <span className="inbox-msg-tag">{T.inboxFinalReport}</span>}
        <button
          type="button"
          className="icon-btn-xs"
          title={T.inboxReload}
          aria-label={T.inboxReload}
          disabled={loading}
          onClick={onReload}
        >
          <RefreshCw size={12} className={loading ? "spin" : ""} />
        </button>
      </div>
      <div ref={bodyRef} className={`inbox-msg-body ${expanded ? "expanded" : ""}`}>
        <MarkdownLite content={body} />
      </div>
      {clamp && (overflowing || expanded) && (
        <button type="button" className="link-btn" onClick={() => setExpanded((v) => !v)}>
          {expanded ? T.showLess : T.showMore}
        </button>
      )}
    </div>
  );
};
