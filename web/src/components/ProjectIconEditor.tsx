import React, { useRef, useState } from "react";
import { ImageUp, RotateCcw } from "lucide-react";
import { api } from "../api";
import { T } from "../i18n";
import type { BoardPayload } from "../types";
import { ProjectIcon } from "./ProjectIcon";
import { Sheet, SheetCloseButton } from "./Sheet";

const EMOJIS = ["🍦", "🍩", "🥟", "🍳", "🧁", "💎", "📿", "🛍️", "🎮", "🧸", "🌈", "🚀", "🐝", "🛠️", "🌐", "📱"];
const COLORS = ["", "#fde68a", "#fbcfe8", "#bfdbfe", "#bbf7d0", "#ddd6fe", "#fed7aa", "#1f2937"];

interface ProjectIconEditorProps {
  slug: string;
  board: BoardPayload;
  onClose: () => void;
  onChanged: () => Promise<void>;
  notify: (msg: string) => void;
}

/** Change a project's icon: the game's own icon, an uploaded image, or an emoji on a color. */
export const ProjectIconEditor: React.FC<ProjectIconEditorProps> = ({ slug, board, onClose, onChanged, notify }) => {
  const current = board.project_icons?.[slug];
  const [busy, setBusy] = useState(false);
  const [color, setColor] = useState<string>(current?.color || "");
  const fileRef = useRef<HTMLInputElement>(null);

  const apply = async (body: Parameters<typeof api.setProjectIcon>[1]) => {
    setBusy(true);
    try {
      await api.setProjectIcon(slug, body);
      await onChanged();
      notify(T.iconSaved);
    } catch (ex) {
      notify(T.error((ex as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const upload = (file: File | undefined) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => void apply({ image: String(reader.result), color: color || null });
    reader.onerror = () => notify(T.error(T.iconReadFailed));
    reader.readAsDataURL(file);
  };

  return (
    <Sheet onClose={onClose} label={T.iconTitle}>
      <div className="row-inline" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>{T.iconTitle}</h3>
        <SheetCloseButton />
      </div>
      <div className="icon-editor">
        <div className="icon-editor-preview">
          <ProjectIcon slug={slug} board={board} size={72} />
          <span className="muted-text">{T.iconSource(current?.source || "none")}</span>
        </div>

        <div className="field">
          <span>{T.iconFromGame}</span>
          <div className="row-inline" style={{ flexWrap: "wrap" }}>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void apply({ reset: true })}>
              <RotateCcw size={13} aria-hidden /> {T.iconUseGame}
            </button>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => fileRef.current?.click()}>
              <ImageUp size={13} aria-hidden /> {T.iconUpload}
            </button>
            <input
              ref={fileRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              hidden
              onChange={(e) => {
                upload(e.target.files?.[0]);
                e.target.value = "";
              }}
            />
          </div>
        </div>

        <div className="field">
          <span>{T.iconEmoji}</span>
          <div className="emoji-grid">
            {EMOJIS.map((em) => (
              <button
                key={em}
                type="button"
                className={`emoji-btn ${current?.kind === "emoji" && current.emoji === em ? "active" : ""}`}
                disabled={busy}
                onClick={() => void apply({ emoji: em, color: color || null })}
              >
                {em}
              </button>
            ))}
          </div>
        </div>

        <div className="field">
          <span>{T.iconColor}</span>
          <div className="row-inline" style={{ flexWrap: "wrap" }}>
            {COLORS.map((c) => (
              <button
                key={c || "none"}
                type="button"
                className={`color-swatch ${color === c ? "active" : ""}`}
                style={{ background: c || "var(--neutral-bg)" }}
                aria-label={c || T.iconNoColor}
                title={c || T.iconNoColor}
                disabled={busy}
                onClick={() => {
                  setColor(c);
                  void apply({ color: c || null });
                }}
              />
            ))}
          </div>
        </div>
      </div>
    </Sheet>
  );
};
