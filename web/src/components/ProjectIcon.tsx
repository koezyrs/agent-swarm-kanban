import React, { useState } from "react";
import type { BoardPayload, ProjectIcon as ProjectIconInfo } from "../types";

const LETTER_COLORS = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#14b8a6", "#ec4899"];

function colorFor(slug: string): string {
  let h = 0;
  for (let i = 0; i < slug.length; i++) h = (h * 31 + slug.charCodeAt(i)) >>> 0;
  return LETTER_COLORS[h % LETTER_COLORS.length];
}

interface ProjectIconProps {
  slug: string;
  board?: Pick<BoardPayload, "projects" | "project_icons">;
  /** Overrides what the board says (e.g. right after a change). */
  icon?: ProjectIconInfo;
  size?: number;
  title?: string;
}

/** The project's game icon, its chosen emoji, or its first letter on a color. */
export const ProjectIcon: React.FC<ProjectIconProps> = ({ slug, board, icon, size = 24, title }) => {
  const info = icon || board?.project_icons?.[slug];
  const name = board?.projects?.[slug]?.name || slug;
  const [broken, setBroken] = useState(false);
  const style: React.CSSProperties = {
    width: size,
    height: size,
    borderRadius: Math.round(size * 0.24),
    fontSize: Math.round(size * (info?.kind === "emoji" ? 0.62 : 0.5)),
    background: info?.color || (info?.kind === "emoji" ? "var(--neutral-bg)" : colorFor(slug)),
  };
  const label = title || name;
  if (info?.kind === "image" && info.url && !broken) {
    return (
      <img
        className="project-icon"
        src={info.url}
        alt=""
        title={label}
        style={{ ...style, background: info.color || "transparent" }}
        onError={() => setBroken(true)}
        loading="lazy"
      />
    );
  }
  if (info?.kind === "emoji" && info.emoji) {
    return (
      <span className="project-icon" style={style} title={label} aria-hidden>
        {info.emoji}
      </span>
    );
  }
  const letter = (name.replace(/^1m[_-]?/i, "").match(/[A-Za-z0-9]/)?.[0] || "?").toUpperCase();
  return (
    <span className="project-icon project-icon-letter" style={style} title={label} aria-hidden>
      {letter}
    </span>
  );
};
