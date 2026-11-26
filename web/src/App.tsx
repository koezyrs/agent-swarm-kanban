import React, { useCallback, useEffect, useRef, useState } from "react";
import { Archive, FolderGit2, Inbox, Kanban, Rocket, Users } from "lucide-react";
import { api } from "./api";
import { readStorage } from "./hooks";
import { T } from "./i18n";
import {
  loadNotifyPref,
  notificationsSupported,
  requestNotifyPermission,
  saveNotifyPref,
  showAttentionNotification,
} from "./notifications";
import { ArchiveView } from "./components/ArchiveView";
import { BoardView } from "./components/BoardView";
import { InboxView } from "./components/InboxView";
import { ProjectsTelemetryView } from "./components/ProjectsTelemetryView";
import { SetupView } from "./components/SetupView";
import { LAST_PROJECTS_KEY, emptyDraft, type QuickDraft } from "./components/QuickAdd";
import { StatusStrip, type ConnectionError } from "./components/StatusStrip";
import { TaskDrawer } from "./components/TaskDrawer";
import { TeamMatrixView } from "./components/TeamMatrixView";
import type { AttentionAction, BoardPayload, Task } from "./types";

type ViewTab = "inbox" | "board" | "team" | "projects" | "archive" | "setup";
type ThemeMode = "light" | "dark";

interface Toast {
  id: number;
  text: string;
}

const THEME_KEY = "agent-hq-theme";
const FAST_POLL_MS = 4000;
const NORMAL_POLL_MS = 10000;
const RECENT_RUN_MS = 60000;

function nextPollDelay(board: BoardPayload | null): number {
  if (!board) return NORMAL_POLL_MS;
  if (board.tick_status?.running) return FAST_POLL_MS;
  // A pull into the project folder takes seconds; show its result soon.
  if (Object.values(board.project_ops || {}).some((op) => op.pull?.status === "running")) return FAST_POLL_MS;
  const now = Date.now();
  const recentRun = board.active_runs.some((r) => now - Date.parse(r.started_at) < RECENT_RUN_MS);
  return recentRun ? FAST_POLL_MS : NORMAL_POLL_MS;
}

export const App: React.FC = () => {
  const [board, setBoard] = useState<BoardPayload | null>(null);
  const [connErr, setConnErr] = useState<ConnectionError | null>(null);
  // ?view=projects&project=<slug> opens a page directly (links, bookmarks, the phone home screen).
  const [startParams] = useState(() => new URLSearchParams(window.location.search));
  const startView = ((): ViewTab => {
    const v = startParams.get("view");
    if (startParams.get("project")) return "projects";
    return v === "board" || v === "team" || v === "projects" || v === "archive" || v === "setup" ? v : "inbox";
  })();
  const [view, setView] = useState<ViewTab>(startView);
  const [visited, setVisited] = useState<Set<ViewTab>>(() => new Set(["inbox", startView]));
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [notifyOn, setNotifyOn] = useState(loadNotifyPref);
  const [draft, setDraft] = useState<QuickDraft>(() => emptyDraft(readStorage<string[]>(LAST_PROJECTS_KEY, [])));
  const [theme, setTheme] = useState<ThemeMode>(() => {
    try {
      return localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light";
    } catch {
      return "light";
    }
  });

  // ---- Toasts ----
  const toastSeq = useRef(0);
  const notify = useCallback((text: string) => {
    const id = ++toastSeq.current;
    setToasts((prev) => [...prev.slice(-2), { id, text }]);
    window.setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), 3800);
  }, []);

  // ---- Theme ----
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      // The theme is just not remembered.
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#101319" : "#ffffff");
  }, [theme]);

  // ---- Board polling: one request at a time, stale answers dropped, unchanged payloads skipped ----
  const boardRef = useRef<BoardPayload | null>(null);
  const lastRaw = useRef("");
  const inFlight = useRef(false);
  const pendingFetch = useRef(false);
  const reqSeq = useRef(0);
  const appliedSeq = useRef(0);
  const failCount = useRef(0);
  const pollTimer = useRef<number | undefined>(undefined);
  const pollGen = useRef(0);

  const fetchBoard = useCallback(async (): Promise<string | null> => {
    if (inFlight.current) {
      pendingFetch.current = true;
      return null;
    }
    inFlight.current = true;
    const mine = ++reqSeq.current;
    try {
      const { data, text } = await api.getBoardRaw();
      if (mine > appliedSeq.current) {
        appliedSeq.current = mine;
        if (text !== lastRaw.current) {
          lastRaw.current = text;
          boardRef.current = data;
          setBoard(data);
        }
      }
      failCount.current = 0;
      setConnErr(null);
      return null;
    } catch (ex) {
      failCount.current += 1;
      return (ex as Error).message;
    } finally {
      inFlight.current = false;
      if (pendingFetch.current) {
        pendingFetch.current = false;
        void fetchBoard();
      }
    }
  }, []);

  /** Fetch now and restart the poll timer from here. */
  const refreshBoard = useCallback(async (): Promise<void> => {
    const gen = ++pollGen.current;
    window.clearTimeout(pollTimer.current);
    const err = await fetchBoard();
    if (gen !== pollGen.current) return;
    let delay = nextPollDelay(boardRef.current);
    if (err) {
      delay = Math.min(30000, 5000 * 2 ** Math.min(failCount.current - 1, 3));
      setConnErr({ message: err, retryAt: Date.now() + delay });
    }
    pollTimer.current = window.setTimeout(() => void refreshBoard(), delay);
  }, [fetchBoard]);

  useEffect(() => {
    void refreshBoard();
    let lastWake = 0;
    const onVisible = () => {
      // "visibilitychange" and "focus" often fire together; one refresh is enough.
      if (document.visibilityState !== "visible" || Date.now() - lastWake < 1500) return;
      lastWake = Date.now();
      void refreshBoard();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      pollGen.current += 1;
      window.clearTimeout(pollTimer.current);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [refreshBoard]);

  // ---- Attention: badge, page title, notifications ----
  const attentionCount = board ? Object.keys(board.attention || {}).length : 0;

  useEffect(() => {
    document.title = attentionCount > 0 ? `(${attentionCount}) ${T.appName}` : T.appName;
  }, [attentionCount]);

  const notifyOnRef = useRef(notifyOn);
  notifyOnRef.current = notifyOn;
  const seenAttention = useRef<Set<string> | null>(null);

  const openTask = useCallback((taskId: string) => setSelectedTaskId(taskId), []);

  useEffect(() => {
    if (!board) return;
    const ids = Object.keys(board.attention || {});
    if (seenAttention.current === null) {
      // Items that already wait when the app opens are not news.
      seenAttention.current = new Set(ids);
      return;
    }
    const fresh = ids.filter((id) => !seenAttention.current!.has(id));
    seenAttention.current = new Set(ids);
    const watching = document.visibilityState === "visible" && document.hasFocus();
    for (const id of fresh) {
      const title = board.attention[id].title;
      if (watching) notify(T.newAttention(id, title));
      else if (notifyOnRef.current) showAttentionNotification(id, title, openTask);
    }
  }, [board, notify, openTask]);

  // Open a task from a notification click (service worker message or ?task= on a new window).
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const fromUrl = params.get("task");
    if (fromUrl) {
      setSelectedTaskId(fromUrl);
      params.delete("task");
      const rest = params.toString();
      window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : ""));
    }
    if (!("serviceWorker" in navigator)) return;
    const onMessage = (e: MessageEvent) => {
      if (e.data?.type === "open-task" && typeof e.data.taskId === "string") setSelectedTaskId(e.data.taskId);
    };
    navigator.serviceWorker.addEventListener("message", onMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onMessage);
  }, []);

  // ---- System actions ----
  const runSystem = async (fn: () => Promise<unknown>, okText: string) => {
    setBusy(true);
    try {
      await fn();
      notify(okText);
      await refreshBoard();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const togglePause = () => {
    if (!board) return;
    const next = !board.settings.paused;
    void runSystem(() => api.updateSettings({ paused: next }), next ? T.toastPaused : T.toastResumed);
  };

  const toggleAuto = () => {
    if (!board) return;
    const next = !board.settings.auto_poll_enabled;
    void runSystem(() => api.updateSettings({ auto_poll_enabled: next }), next ? T.toastAutoOn : T.toastAutoOff);
  };

  const runNow = async () => {
    setBusy(true);
    try {
      const res = await api.runTick(false, true);
      notify(res.already_running ? T.toastRunAlready : T.toastRunStarted);
      await refreshBoard();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const toggleNotify = async () => {
    if (notifyOn) {
      setNotifyOn(false);
      saveNotifyPref(false);
      notify(T.notifyOff);
      return;
    }
    if (!notificationsSupported()) {
      notify(T.menuNotifyUnsupported);
      return;
    }
    if (!(await requestNotifyPermission())) {
      notify(T.notifyDenied);
      return;
    }
    setNotifyOn(true);
    saveNotifyPref(true);
    notify(T.notifyOn);
  };

  const notifyBlocked = !notificationsSupported()
    ? T.menuNotifyUnsupported
    : Notification.permission === "denied"
      ? T.menuNotifyDenied
      : null;

  const handleResolved = useCallback(
    (task: Task, action: AttentionAction) => {
      notify(T.resolved(action.label, task.id));
      void refreshBoard();
    },
    [notify, refreshBoard]
  );

  const refreshVoid = useCallback(() => void refreshBoard(), [refreshBoard]);

  const installUpdate = async () => {
    const latest = board?.update?.latest;
    if (!latest || !window.confirm(T.updateConfirm(latest))) return;
    try {
      await api.installUpdate();
      notify(T.updateStarted);
      void refreshBoard();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    }
  };

  const checkUpdate = async () => {
    try {
      const res = await api.checkUpdate();
      if (res.error) notify(res.error);
      else notify(res.available && res.latest ? T.updateFound(res.latest) : T.updateNone(res.current));
      void refreshBoard();
    } catch (ex) {
      notify(T.error((ex as Error).message));
    }
  };

  const goTo = useCallback((next: ViewTab) => {
    setView(next);
    setVisited((prev) => (prev.has(next) ? prev : new Set(prev).add(next)));
  }, []);

  // A fresh install (no agents or projects) opens the getting-started page by itself,
  // only until it has been seen once. Afterwards it lives in the ⋯ menu.
  const setupChecked = useRef(false);
  useEffect(() => {
    if (!board || setupChecked.current) return;
    setupChecked.current = true;
    const needsSetup = Object.keys(board.providers).length === 0 || Object.keys(board.projects).length === 0;
    if (needsSetup && !board.settings.setup_seen && view === "inbox") goTo("setup");
  }, [board, view, goTo]);

  // Leaving the page counts as seen.
  const prevView = useRef(view);
  useEffect(() => {
    const left = prevView.current === "setup" && view !== "setup";
    prevView.current = view;
    if (left && board && !board.settings.setup_seen) {
      void api.updateSettings({ setup_seen: true }).then(refreshVoid, () => undefined);
    }
  }, [view, board, refreshVoid]);

  const navItems: Array<{ id: ViewTab; label: string; icon: React.ReactNode; badge?: number }> = [
    { id: "inbox", label: T.navInbox, icon: <Inbox size={17} />, badge: attentionCount },
    { id: "board", label: T.navBoard, icon: <Kanban size={17} /> },
    { id: "team", label: T.navTeam, icon: <Users size={17} /> },
    { id: "projects", label: T.navProjects, icon: <FolderGit2 size={17} /> },
    { id: "archive", label: T.navArchive, icon: <Archive size={17} /> },
    ...(view === "setup" ? [{ id: "setup" as ViewTab, label: T.navSetup, icon: <Rocket size={17} /> }] : []),
  ];

  return (
    <div className="app-layout">
      <aside className="sidebar">
        <div className="brand-row sidebar-brand">
          <div className="brand-logo">A</div>
          <span>{T.appName}</span>
        </div>
        <nav className="sidebar-nav">
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item ${view === item.id ? "active" : ""}`}
              aria-current={view === item.id ? "page" : undefined}
              onClick={() => goTo(item.id)}
            >
              <span className="nav-item-left">
                {item.icon}
                <span>{item.label}</span>
              </span>
              {item.badge ? <span className="badge tone-amber">{item.badge}</span> : null}
            </button>
          ))}
        </nav>
      </aside>

      <div className="app-main">
        <header className="app-header">
          <div className="brand-row mobile-only-flex">
            <div className="brand-logo">A</div>
          </div>
          <StatusStrip
            board={board}
            connErr={connErr}
            busy={busy}
            notifyOn={notifyOn}
            notifyBlocked={notifyBlocked}
            dark={theme === "dark"}
            onTogglePause={togglePause}
            onToggleAuto={toggleAuto}
            onRunNow={() => void runNow()}
            onToggleNotify={() => void toggleNotify()}
            onToggleTheme={() => setTheme((prev) => (prev === "light" ? "dark" : "light"))}
            onOpenSetup={() => goTo("setup")}
            onInstallUpdate={() => void installUpdate()}
            onCheckUpdate={() => void checkUpdate()}
          />
        </header>

        <main className="main-area">
          {!board ? (
            <div className="surface muted-text">{connErr ? T.error(connErr.message) : T.loading}</div>
          ) : (
            <>
              <div hidden={view !== "inbox"}>
                <InboxView
                  board={board}
                  draft={draft}
                  onDraftChange={setDraft}
                  notify={notify}
                  onRefresh={refreshVoid}
                  onOpenTask={openTask}
                  onResolved={handleResolved}
                />
              </div>
              {visited.has("board") && (
                <div hidden={view !== "board"}>
                  <BoardView
                    board={board}
                    draft={draft}
                    onDraftChange={setDraft}
                    notify={notify}
                    onRefresh={refreshVoid}
                    onOpenTask={openTask}
                  />
                </div>
              )}
              {visited.has("team") && (
                <div hidden={view !== "team"}>
                  <TeamMatrixView board={board} onRefresh={refreshBoard} notify={notify} />
                </div>
              )}
              {visited.has("projects") && (
                <div hidden={view !== "projects"}>
                  <ProjectsTelemetryView
                    board={board}
                    onRefresh={refreshBoard}
                    onOpenTask={openTask}
                    notify={notify}
                    initialProject={startParams.get("project")}
                    initialSection={startParams.get("section")}
                  />
                </div>
              )}
              {visited.has("setup") && (
                <div hidden={view !== "setup"}>
                  <SetupView
                    active={view === "setup"}
                    notify={notify}
                    onRefresh={refreshBoard}
                    onGoProjects={() => goTo("projects")}
                    onDone={() => goTo("inbox")}
                  />
                </div>
              )}
              {visited.has("archive") && (
                <div hidden={view !== "archive"}>
                  <ArchiveView
                    board={board}
                    active={view === "archive"}
                    notify={notify}
                    onRefresh={refreshVoid}
                  />
                </div>
              )}
            </>
          )}
        </main>
      </div>

      <nav className="bottom-nav">
        {navItems.map((item) => (
          <button
            key={item.id}
            type="button"
            className={`bottom-nav-btn ${view === item.id ? "active" : ""}`}
            aria-current={view === item.id ? "page" : undefined}
            onClick={() => goTo(item.id)}
          >
            <span className="bottom-nav-icon">
              {item.icon}
              {item.badge ? <span className="bottom-nav-badge">{item.badge}</span> : null}
            </span>
            <span>{item.label}</span>
          </button>
        ))}
      </nav>

      {selectedTaskId && board && (
        <TaskDrawer
          key={selectedTaskId}
          taskId={selectedTaskId}
          board={board}
          onClose={() => setSelectedTaskId(null)}
          onRefresh={refreshVoid}
          notify={notify}
          onResolved={handleResolved}
        />
      )}

      <div className="toast-stack" aria-live="polite">
        {toasts.map((t) => (
          <div
            key={t.id}
            className="toast"
            role="status"
            onClick={() => setToasts((prev) => prev.filter((x) => x.id !== t.id))}
          >
            {t.text}
          </div>
        ))}
      </div>
    </div>
  );
};

export default App;
