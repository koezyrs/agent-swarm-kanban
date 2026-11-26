import React, { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, ExternalLink, RefreshCw, Upload, XCircle } from "lucide-react";
import { api } from "../api";
import { T } from "../i18n";
import type { SetupAgent, SetupStatus } from "../types";

interface SetupViewProps {
  /** True while the page is on screen; checks reload each time it is shown. */
  active: boolean;
  notify: (msg: string) => void;
  onRefresh: () => Promise<void> | void;
  onGoProjects: () => void;
  onDone: () => void;
}

const StatusIcon: React.FC<{ ok: boolean }> = ({ ok }) =>
  ok ? (
    <CheckCircle2 size={16} className="setup-ok" aria-label="OK" />
  ) : (
    <XCircle size={16} className="setup-missing" aria-label="Thiếu" />
  );

const InstallLink: React.FC<{ url: string }> = ({ url }) =>
  url ? (
    <a className="link-btn" href={url} target="_blank" rel="noreferrer">
      {T.setupInstall} <ExternalLink size={12} aria-hidden />
    </a>
  ) : null;

/** First-run checklist: tools, agents and the first project. */
export const SetupView: React.FC<SetupViewProps> = ({ active, notify, onRefresh, onGoProjects, onDone }) => {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [adding, setAdding] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const load = useCallback(async (refresh: boolean) => {
    setChecking(true);
    try {
      setStatus(await api.getSetup(refresh));
      setErr(null);
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    if (active) void load(false);
  }, [active, load]);

  const addAgent = async (agent: SetupAgent) => {
    setAdding(agent.id);
    try {
      await api.addProvider({
        provider_id: agent.id,
        display_name: agent.label,
        orca_agent: agent.id,
        vendor: agent.vendor,
        max_concurrent: 2,
      });
      notify(T.setupAgentAdded(agent.label));
      await onRefresh();
      await load(false);
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setAdding(null);
    }
  };

  const pickStudio = async (file: File | undefined) => {
    if (!file) return;
    try {
      setStatus(await api.uploadStudioPreset(await file.text()));
      notify(T.setupStudioSaved);
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      if (fileInput.current) fileInput.current.value = "";
    }
  };

  return (
    <div className="view-stack setup-view">
      <div className="page-header">
        <div className="page-title-block">
          <h1>{T.setupTitle}</h1>
          <p className="page-subtitle">{T.setupSubtitle}</p>
        </div>
      </div>

      {err && <div className="inline-error">{T.error(err)}</div>}
      {!status && !err && <div className="surface muted-text">{T.setupChecking}</div>}

      {status && (
        <>
          <section className="surface">
            <div className="surface-head">
              <h2 className="surface-title">{T.setupStepTools}</h2>
              <button type="button" className="btn btn-sm" disabled={checking} onClick={() => void load(true)}>
                <RefreshCw size={14} aria-hidden className={checking ? "spin" : undefined} /> {T.setupRecheck}
              </button>
            </div>
            {!status.tools_ok && <p className="muted-text">{T.setupStepToolsHint}</p>}
            <ul className="setup-list">
              {status.tools.map((tool) => (
                <li key={tool.id} className="setup-row">
                  <StatusIcon ok={tool.ok} />
                  <span className="setup-label">{tool.label}</span>
                  <span className="setup-detail muted-text mono">{tool.detail}</span>
                  {!tool.ok && <InstallLink url={tool.url} />}
                </li>
              ))}
            </ul>
          </section>

          <section className="surface">
            <div className="surface-head">
              <h2 className="surface-title">{T.setupStepAgents}</h2>
            </div>
            <p className="muted-text">{T.setupStepAgentsHint}</p>
            <ul className="setup-list">
              {status.agents.map((agent) => (
                <li key={agent.id} className="setup-row">
                  <StatusIcon ok={Boolean(agent.provider_id)} />
                  <span className="setup-label">{agent.label}</span>
                  <span className="setup-detail muted-text">{agent.vendor}</span>
                  {agent.provider_id ? (
                    <span className="badge tone-emerald">{T.setupAdded}</span>
                  ) : agent.installed ? (
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={adding !== null}
                      onClick={() => void addAgent(agent)}
                    >
                      {T.setupAddAgent}
                    </button>
                  ) : (
                    <span className="row-inline">
                      <span className="muted-text">{T.setupNotInstalled}</span>
                      <InstallLink url={agent.url} />
                    </span>
                  )}
                </li>
              ))}
            </ul>
            {status.provider_count > 0 && (
              <p className={status.cross_vendor_ready ? "muted-text" : "att-note"}>
                {status.cross_vendor_ready ? T.setupCrossVendorOk : T.setupCrossVendor}
              </p>
            )}
          </section>

          <section className="surface">
            <div className="surface-head">
              <h2 className="surface-title">{T.setupStepProjects}</h2>
            </div>
            <p className="muted-text">{T.setupStepProjectsHint}</p>
            <div className="row-inline setup-project-row">
              <StatusIcon ok={status.project_count > 0} />
              <span>{T.setupProjectCount(status.project_count)}</span>
              <button type="button" className="btn btn-sm btn-primary" onClick={onGoProjects}>
                {T.setupGoProjects}
              </button>
            </div>
          </section>

          <section className="surface">
            <div className="surface-head">
              <h2 className="surface-title">{T.setupStudio}</h2>
            </div>
            <p className="muted-text">
              {status.studio_name ? T.setupStudioLoaded(status.studio_name) : T.setupStudioHint}
            </p>
            <input
              ref={fileInput}
              type="file"
              accept=".yaml,.yml"
              hidden
              onChange={(e) => void pickStudio(e.target.files?.[0])}
            />
            <button type="button" className="btn btn-sm" onClick={() => fileInput.current?.click()}>
              <Upload size={14} aria-hidden /> {T.setupStudioPick}
            </button>
          </section>

          <div className="row-inline setup-footer">
            {status.complete ? (
              <button type="button" className="btn btn-primary" onClick={onDone}>
                {T.setupDone}
              </button>
            ) : (
              <button type="button" className="btn btn-ghost" onClick={onDone}>
                {T.setupLater}
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
};
