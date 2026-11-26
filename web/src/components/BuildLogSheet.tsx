import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api } from "../api";
import { T } from "../i18n";
import { Sheet, SheetCloseButton } from "./Sheet";

interface BuildLogSheetProps {
  buildId: string;
  label: string;
  onClose: () => void;
}

/** The end of a build's log, monospace and scrollable, newest lines in view. */
export const BuildLogSheet: React.FC<BuildLogSheetProps> = ({ buildId, label, onClose }) => {
  const [log, setLog] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const preRef = useRef<HTMLPreElement>(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setLoading(true);
    setErr(null);
    try {
      const res = await api.getBuildLog(buildId);
      if (mine === seq.current) setLog(res.log || "");
    } catch (ex) {
      if (mine === seq.current) setErr((ex as Error).message);
    } finally {
      if (mine === seq.current) setLoading(false);
    }
  }, [buildId]);

  useEffect(() => {
    void load();
    return () => {
      seq.current += 1;
    };
  }, [load]);

  useLayoutEffect(() => {
    const el = preRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [log]);

  return (
    <Sheet onClose={onClose} label={T.logTitle(label)}>
      <div className="row-between">
        <h3 className="sheet-title">{T.logTitle(label)}</h3>
        <div className="row-inline">
          <button type="button" className="btn btn-sm" disabled={loading} onClick={() => void load()}>
            <RefreshCw size={13} aria-hidden /> {T.logReload}
          </button>
          <SheetCloseButton />
        </div>
      </div>
      {err && (
        <div className="inline-error" role="alert">
          {err}
        </div>
      )}
      {log === null && !err ? (
        <span className="muted-text">{T.logLoading}</span>
      ) : log !== null ? (
        <pre ref={preRef} className="log-pre mono" tabIndex={0}>
          {log || T.logEmpty}
        </pre>
      ) : null}
    </Sheet>
  );
};
