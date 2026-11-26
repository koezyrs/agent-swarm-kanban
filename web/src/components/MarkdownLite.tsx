import React from "react";
import { CheckSquare, Square } from "lucide-react";

interface MarkdownLiteProps {
  content: string;
}

function renderInline(text: string): React.ReactNode[] {
  const tokens = text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\)|https?:\/\/[^\s)]+)/g);
  return tokens.map((tok, i) => {
    if (!tok) return null;
    if (tok.startsWith("**") && tok.endsWith("**")) {
      return <strong key={i}>{tok.slice(2, -2)}</strong>;
    }
    if (tok.startsWith("`") && tok.endsWith("`")) {
      return <code key={i}>{tok.slice(1, -1)}</code>;
    }
    const mdLink = tok.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);
    if (mdLink) {
      return (
        <a key={i} href={mdLink[2]} target="_blank" rel="noreferrer">
          {mdLink[1]}
        </a>
      );
    }
    if (tok.startsWith("http://") || tok.startsWith("https://")) {
      return (
        <a key={i} href={tok} target="_blank" rel="noreferrer">
          {tok}
        </a>
      );
    }
    return <React.Fragment key={i}>{tok}</React.Fragment>;
  });
}

export const MarkdownLite: React.FC<MarkdownLiteProps> = ({ content }) => {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (line.trim().startsWith("```")) {
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      blocks.push(<pre key={`pre-${i}`}>{codeLines.join("\n")}</pre>);
      i += 1;
      continue;
    }

    if (line.startsWith("### ")) {
      blocks.push(<h3 key={i}>{renderInline(line.slice(4))}</h3>);
      i += 1;
      continue;
    }
    if (line.startsWith("## ")) {
      blocks.push(<h2 key={i}>{renderInline(line.slice(3))}</h2>);
      i += 1;
      continue;
    }
    if (line.startsWith("# ")) {
      blocks.push(<h1 key={i}>{renderInline(line.slice(2))}</h1>);
      i += 1;
      continue;
    }

    if (line.trim() === "---") {
      blocks.push(
        <hr
          key={i}
          style={{ border: "none", borderTop: "1px solid var(--border)", margin: "6px 0" }}
        />
      );
      i += 1;
      continue;
    }

    if (/^\s*-\s+\[[ xX]\]\s+/.test(line)) {
      const items: React.ReactNode[] = [];
      while (i < lines.length && /^\s*-\s+\[[ xX]\]\s+/.test(lines[i])) {
        const checked = /^\s*-\s+\[[xX]\]/.test(lines[i]);
        const body = lines[i].replace(/^\s*-\s+\[[ xX]\]\s+/, "");
        items.push(
          <div key={i} className="md-check">
            {checked ? (
              <CheckSquare size={15} style={{ color: "var(--emerald-fg)", flexShrink: 0, marginTop: 2 }} />
            ) : (
              <Square size={15} style={{ color: "var(--text-muted)", flexShrink: 0, marginTop: 2 }} />
            )}
            <span>{renderInline(body)}</span>
          </div>
        );
        i += 1;
      }
      blocks.push(<div key={`chk-${i}`} style={{ display: "grid", gap: 4 }}>{items}</div>);
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items: React.ReactNode[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(<li key={i}>{renderInline(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>);
        i += 1;
      }
      blocks.push(<ul key={`ul-${i}`}>{items}</ul>);
      continue;
    }

    if (!line.trim()) {
      i += 1;
      continue;
    }

    blocks.push(<p key={i}>{renderInline(line)}</p>);
    i += 1;
  }

  return <div className="md-lite">{blocks}</div>;
};
