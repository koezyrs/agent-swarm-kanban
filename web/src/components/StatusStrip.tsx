import React, { useMemo, useRef, useState } from "react";
import { AlertTriangle, Download, MoreHorizontal, WifiOff } from "lucide-react";
import { readStorage, useDismiss, useNow, writeStorage } from "../hooks";
import { T } from "../i18n";
import type { BoardPayload, SystemAlert } from "../types";

export interface ConnectionError {
  message: string;
  retryAt: number;
}

interface StatusStripProps {
  board: BoardPayload | null;
  connErr: ConnectionError | null;
  busy: boolean;
  notifyOn: boolean;
  notifyBlocked: string | null;
  dark: boolean;
  onTogglePause: () => void;
  onToggleAuto: () => void;
  onRunNow: () => void;
  onToggleNotify: () => void;
  onToggleTheme: () => void;
  onOpenSetup: () => void;
  onInstallUpdate: () => void;
  onCheckUpdate: () => void;
}

const DISMISSED_KEY = "agent-hq-dismissed-alerts";
const LEVEL_RANK: Record<SystemAlert["level"], number> = { info: 0, warning: 1, error: 2 };

/**
 * One fixed-height line with the system state. It never grows, so it never
 * pushes the content below it; details open in popovers.
 */
export const StatusStrip: React.FC<StatusStripProps> = ({
  board,
  connErr,
  busy,
  notifyOn,
  notifyBlocked,
  dark,
  onTogglePause,
  onToggleAuto,
  onRunNow,
  onToggleNotify,
  onToggleTheme,
  onOpenSetup,
  onInstallUpdate,
  onCheckUpdate,
}) => {
  const now = useNow(1000);
  const [alertsOpen, setAlertsOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [dismissed, setDismissed] = useState<string[]>(() => readStorage<string[]>(DISMISSED_KEY, []));
  const alertsRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  useDismiss(alertsOpen, alertsRef, () => setAlertsOpen(false));
  useDismiss(menuOpen, menuRef, () => setMenuOpen(false));

  const alerts = board?.system_alerts || [];
  const visibleAlerts = useMemo(
    () => alerts.filter((a) => !dismissed.includes(a.message)),
    [alerts, dismissed]
  );
  const worstLevel = visibleAlerts.reduce<SystemAlert["level"]>(
    (acc, a) => (LEVEL_RANK[a.level] > LEVEL_RANK[acc] ? a.level : acc),
    "info"
  );

  const dismiss = (message: string) => {
    // Keep only messages that are still reported, so a fixed-then-recurring problem shows again.
    const current = new Set(alerts.map((a) => a.message));
    const next = [...dismissed.filter((m) => current.has(m)), message];
    setDismissed(next);
    writeStorage(DISMISSED_KEY, next);
  };

  const settings = board?.settings;
  const tick = board?.tick_status;
  const update = board?.update;
  const running = board?.active_runs.length || 0;
  const retrySecs = connErr ? Math.max(0, Math.ceil((connErr.retryAt - now) / 1000)) : 0;

  return (
    <div className="status-strip">
      <div className="strip-items">
        {connErr && (
          <span className="badge tone-rose" title={connErr.message}>
            <WifiOff size={12} aria-hidden />
            {retrySecs > 0 ? T.connLost(retrySecs) : T.connLostNow}
          </span>
        )}
        {settings && (
          <span
            className={`badge ${
              settings.paused ? "tone-amber" : settings.auto_poll_enabled ? "tone-emerald" : "tone-neutral"
            }`}
          >
            <span className="status-dot" />
            {settings.paused ? T.paused : settings.auto_poll_enabled ? T.autoOn : T.autoOff}
          </span>
        )}
        {board && (
          <span className={`badge ${running > 0 ? "tone-indigo" : "tone-neutral"}`}>
            {running > 0 && <span className="status-dot pulse" />}
            {T.agentsRunning(running)}
          </span>
        )}
        {tick?.running && (
          <span className="strip-phase" title={tick.phase || T.checking}>
            {tick.phase || T.checking}…
          </span>
        )}
      </div>

      <div className="strip-actions">
        {update?.available && update.latest && (
          update.state === "downloading" || update.state === "installing" ? (
            <span className="badge tone-emerald">
              <Download size={12} aria-hidden />
              {update.state === "installing" ? T.updateInstalling : T.updateDownloading(Math.round(update.progress * 100))}
            </span>
          ) : update.can_install ? (
            <button type="button" className="badge strip-alert tone-emerald" onClick={onInstallUpdate} title={update.error || undefined}>
              <Download size={12} aria-hidden />
              {T.updateAvailable(update.latest)}
            </button>
          ) : (
            <a className="badge strip-alert tone-emerald" href={update.notes_url} target="_blank" rel="noreferrer" title={T.updateOpenRelease}>
              <Download size={12} aria-hidden />
              {T.updateAvailable(update.latest)}
            </a>
          )
        )}
        {visibleAlerts.length > 0 && (
          <div className="popover-anchor" ref={alertsRef}>
            <button
              type="button"
              className={`badge strip-alert tone-${worstLevel === "error" ? "rose" : worstLevel === "warning" ? "amber" : "sky"}`}
              onClick={() => setAlertsOpen((v) => !v)}
              aria-expanded={alertsOpen}
            >
              <AlertTriangle size={12} aria-hidden />
              {T.alerts(visibleAlerts.length)}
            </button>
            {alertsOpen && (
              <div className="popover popover-wide" role="dialog" aria-label={T.alertsTitle}>
                <div className="popover-title">{T.alertsTitle}</div>
                {visibleAlerts.map((a) => (
                  <div key={a.code + a.message} className={`alert-row alert-${a.level}`}>
                    <span className="alert-text">{a.message}</span>
                    <button type="button" className="btn btn-sm btn-ghost" onClick={() => dismiss(a.message)}>
                      {T.alertHide}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="popover-anchor" ref={menuRef}>
          <button
            type="button"
            className="btn btn-ghost btn-sm strip-menu-btn"
            onClick={() => setMenuOpen((v) => !v)}
            aria-expanded={menuOpen}
            aria-label={T.systemMenu}
            title={T.systemMenu}
          >
            <MoreHorizontal size={16} aria-hidden />
            <span className="strip-menu-label">{T.systemMenu}</span>
          </button>
          {menuOpen && (
            <div className="popover" role="menu" aria-label={T.systemMenu}>
              {settings && (
                <>
                  <button
                    type="button"
                    className="menu-item"
                    role="menuitem"
                    disabled={busy}
                    onClick={onTogglePause}
                  >
                    <span>
                      <span className="menu-item-label">{settings.paused ? T.menuResume : T.menuPause}</span>
                      <span className="menu-item-hint">{T.menuPauseHint}</span>
                    </span>
                  </button>
                  <button
                    type="button"
                    className="menu-item"
                    role="menuitemcheckbox"
                    aria-checked={settings.auto_poll_enabled}
                    disabled={busy}
                    onClick={onToggleAuto}
                  >
                    <span>
                      <span className="menu-item-label">{T.menuAuto}</span>
                      <span className="menu-item-hint">{T.menuAutoHint}</span>
                    </span>
                    <span className={`switch ${settings.auto_poll_enabled ? "on-brand" : ""}`} aria-hidden />
                  </button>
                  <button
                    type="button"
                    className="menu-item"
                    role="menuitem"
                    disabled={busy || Boolean(tick?.running)}
                    onClick={() => {
                      onRunNow();
                      setMenuOpen(false);
                    }}
                  >
                    <span>
                      <span className="menu-item-label">{tick?.running ? T.menuRunning : T.menuRunNow}</span>
                      <span className="menu-item-hint">{T.menuRunNowHint}</span>
                    </span>
                  </button>
                </>
              )}
              <button
                type="button"
                className="menu-item"
                role="menuitemcheckbox"
                aria-checked={notifyOn}
                onClick={onToggleNotify}
              >
                <span>
                  <span className="menu-item-label">{T.menuNotify}</span>
                  {notifyBlocked && <span className="menu-item-hint">{notifyBlocked}</span>}
                </span>
                <span className={`switch ${notifyOn ? "on-brand" : ""}`} aria-hidden />
              </button>
              <button
                type="button"
                className="menu-item"
                role="menuitemcheckbox"
                aria-checked={dark}
                onClick={onToggleTheme}
              >
                <span className="menu-item-label">{T.menuTheme}</span>
                <span className={`switch ${dark ? "on-brand" : ""}`} aria-hidden />
              </button>
              <button
                type="button"
                className="menu-item"
                role="menuitem"
                onClick={() => {
                  onOpenSetup();
                  setMenuOpen(false);
                }}
              >
                <span>
                  <span className="menu-item-label">{T.menuSetup}</span>
                  <span className="menu-item-hint">{T.menuSetupHint}</span>
                </span>
              </button>
              <button
                type="button"
                className="menu-item"
                role="menuitem"
                onClick={() => {
                  onCheckUpdate();
                  setMenuOpen(false);
                }}
              >
                <span>
                  <span className="menu-item-label">{T.menuCheckUpdate}</span>
                  {update && <span className="menu-item-hint">{T.menuVersion(update.current)}</span>}
                </span>
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
