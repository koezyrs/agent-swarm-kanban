import React, { useState } from "react";
import { AlertTriangle, CheckCircle2, CircleAlert, ClipboardCheck, Hand, Images, RotateCcw, XCircle } from "lucide-react";
import type { ReviewBrief as Brief, ReviewImage } from "../types";

/** Render `code` spans and file:line references in agent text as monospace. */
const InlineText: React.FC<{ text: string }> = ({ text }) => {
  const parts = text.split(/(`[^`]+`|\b[\w./-]+\.[A-Za-z]{1,6}:\d+(?:-\d+)?\b)/g);
  return (
    <>
      {parts.map((part, i) => {
        if (!part) return null;
        if (part.startsWith("`") && part.endsWith("`")) {
          return <code key={i}>{part.slice(1, -1)}</code>;
        }
        if (/^[\w./-]+\.[A-Za-z]{1,6}:\d+/.test(part)) return <code key={i}>{part}</code>;
        return <React.Fragment key={i}>{part}</React.Fragment>;
      })}
    </>
  );
};

const ItemList: React.FC<{ items: string[]; tone?: "danger" | "warn" | "plain"; label: string }> = ({
  items,
  tone = "plain",
  label,
}) => (
  <ul className={`brief-list brief-list-${tone}`} aria-label={label}>
    {items.map((item, i) => (
      <li key={i}>
        <InlineText text={item} />
      </li>
    ))}
  </ul>
);

/** Small preview that shows a retry button instead of a broken image. */
const Thumb: React.FC<{ url: string; alt: string }> = ({ url, alt }) => {
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  if (failed) {
    return (
      <div className="brief-thumb-error" role="status">
        <span>Không tải được ảnh</span>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            setFailed(false);
            setAttempt((n) => n + 1);
          }}
        >
          <RotateCcw size={12} aria-hidden /> Tải lại ảnh
        </button>
      </div>
    );
  }
  return (
    <img
      src={`${url}?size=thumb${attempt ? `&retry=${attempt}` : ""}`}
      alt={alt}
      loading="lazy"
      decoding="async"
      onError={() => {
        // One silent retry first: a slow link often fails only once.
        if (attempt === 0) setAttempt(1);
        else setFailed(true);
      }}
    />
  );
};

/** Images an agent asked the person to look at, grouped per decision. */
export const ImageGallery: React.FC<{
  images: ReviewImage[];
  taskId: string;
  picks: Record<string, string[]>;
  onPick?: (group: string, label: string) => void;
}> = ({ images, taskId, picks, onPick }) => {
  const groups = new Map<string, ReviewImage[]>();
  for (const img of images) {
    const key = img.group || "Ảnh";
    groups.set(key, [...(groups.get(key) || []), img]);
  }
  return (
    <div className="brief-section">
      <div className="brief-head">
        <span className="brief-title">
          <Images size={14} aria-hidden /> Ảnh cần bạn xem ({images.length})
        </span>
        {onPick && (
          <span className="brief-meta">Chọn một hoặc nhiều phương án; lựa chọn được điền vào ô trả lời</span>
        )}
      </div>
      {[...groups.entries()].map(([group, items]) => (
        <div key={group} className="brief-gallery-group">
          <div className="brief-subtitle">
            <span className="mono">{group}</span>
            {(picks[group] || []).length > 0 && (
              <span className="badge tone-emerald">Đã chọn {(picks[group] || []).join(", ")}</span>
            )}
          </div>
          <ul className="brief-gallery" aria-label={`Ảnh của ${group}`}>
            {items.map((img) => {
              const url = `/api/tasks/${encodeURIComponent(taskId)}/images/${img.index}`;
              const selected = (picks[group] || []).includes(img.label);
              return (
                <li key={img.index} className={`brief-thumb ${selected ? "selected" : ""}`}>
                  <a href={url} target="_blank" rel="noreferrer" title={`Mở ${img.label} cỡ lớn`}>
                    <Thumb url={url} alt={`${group} ${img.label}`} />
                  </a>
                  <div className="brief-thumb-foot">
                    <span className="brief-thumb-label">{img.label}</span>
                    {onPick && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        aria-label={`${selected ? "Bỏ chọn" : "Chọn"} ${img.label} cho ${group}`}
                        aria-pressed={selected}
                        onClick={() => onPick(group, img.label)}
                      >
                        {selected ? (
                          <>
                            <CheckCircle2 size={13} className="brief-icon-ok" aria-hidden /> Bỏ chọn
                          </>
                        ) : (
                          `Chọn ${img.label}`
                        )}
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
};

interface ReviewBriefProps {
  brief: Brief;
  taskId: string;
  picks?: Record<string, string[]>;
  onPickImage?: (group: string, label: string) => void;
  /** The decision card above already lists what to try in the game. */
  hidePlaytest?: boolean;
}

/**
 * Everything a person needs to decide on a task, most important first:
 * what still has to be fixed, what the agent needs from you, what to test yourself,
 * then the evidence behind the verdict.
 */
export const ReviewBrief: React.FC<ReviewBriefProps> = ({ brief, taskId, picks = {}, onPickImage, hidePlaytest }) => {
  const { reviewer, implementer, stop_kind } = brief;
  const images = brief.images || [];
  const [checked, setChecked] = useState<Record<number, boolean>>({});
  if (!reviewer && !implementer && images.length === 0) return null;

  const failedChecks = (reviewer?.spec_checks || []).filter((c) => !c.passed);
  const passedCount = (reviewer?.spec_checks || []).length - failedChecks.length;
  const agentNeedsYou = stop_kind === "agent_needs_you" && (implementer?.notes_for_reviewer.length || 0) > 0;
  const playtest = hidePlaytest ? [] : reviewer?.manual_playtest_checklist || [];

  return (
    <section className="brief" aria-label={`Tóm tắt để duyệt ${taskId}`}>
      {images.length > 0 && (
        <ImageGallery images={images} taskId={taskId} picks={picks} onPick={onPickImage} />
      )}
      {reviewer && (
        <div className="brief-section">
          <div className="brief-head">
            <span className="brief-title">Kết quả kiểm định chéo</span>
            {reviewer.verdict === "APPROVE" ? (
              <span className="badge tone-emerald">
                <CheckCircle2 size={12} aria-hidden /> Đã duyệt
              </span>
            ) : (
              <span className="badge tone-amber">
                <CircleAlert size={12} aria-hidden /> Yêu cầu sửa
              </span>
            )}
            {reviewer.spec_checks.length > 0 && (
              <span className="brief-meta">
                Đạt {passedCount}/{reviewer.spec_checks.length} tiêu chí đặc tả
              </span>
            )}
          </div>
          {reviewer.summary && (
            <p className="brief-text">
              <InlineText text={reviewer.summary} />
            </p>
          )}

          {reviewer.blocking_issues.length > 0 && (
            <div className="brief-block brief-block-danger">
              <div className="brief-subtitle">
                <AlertTriangle size={13} aria-hidden /> Phải sửa trước khi merge (
                {reviewer.blocking_issues.length})
              </div>
              <ItemList items={reviewer.blocking_issues} tone="danger" label="Điểm phải sửa" />
            </div>
          )}

          {failedChecks.length > 0 && (
            <div className="brief-block">
              <div className="brief-subtitle">Tiêu chí chưa đạt</div>
              <ul className="brief-checks" aria-label="Tiêu chí chưa đạt">
                {failedChecks.map((c, i) => (
                  <li key={i}>
                    <XCircle size={13} className="brief-icon-danger" aria-hidden />
                    <span>
                      <InlineText text={c.criterion} />
                      {c.evidence && (
                        <span className="brief-evidence">
                          <InlineText text={c.evidence} />
                        </span>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {implementer && (agentNeedsYou || implementer.local_checks.length > 0 || implementer.summary) && (
        <div className="brief-section">
          <div className="brief-head">
            <span className="brief-title">Báo cáo của lập trình viên AI</span>
            {implementer.commit_sha && (
              <span className="brief-meta mono">
                {implementer.commit_sha.slice(0, 9)} · {implementer.changed_files_count} file
              </span>
            )}
          </div>
          {agentNeedsYou && (
            <div className="brief-block brief-block-warn">
              <div className="brief-subtitle">
                <Hand size={13} aria-hidden /> Agent cần bạn
              </div>
              <ItemList items={implementer.notes_for_reviewer} tone="warn" label="Việc agent cần bạn làm" />
            </div>
          )}
          {implementer.summary && (
            <p className="brief-text">
              <InlineText text={implementer.summary} />
            </p>
          )}
          {implementer.local_checks.length > 0 && (
            <details className="brief-details">
              <summary>Agent đã tự kiểm tra ({implementer.local_checks.length})</summary>
              <ItemList items={implementer.local_checks} label="Agent đã tự kiểm tra" />
            </details>
          )}
          {!agentNeedsYou && implementer.notes_for_reviewer.length > 0 && (
            <details className="brief-details">
              <summary>Ghi chú cho người duyệt ({implementer.notes_for_reviewer.length})</summary>
              <ItemList items={implementer.notes_for_reviewer} label="Ghi chú cho người duyệt" />
            </details>
          )}
        </div>
      )}

      {playtest.length > 0 && (
        <div className="brief-section">
          <div className="brief-head">
            <span className="brief-title">
              <ClipboardCheck size={14} aria-hidden /> Bạn nên tự kiểm tra trước khi merge
            </span>
            <span className="brief-meta">
              {Object.values(checked).filter(Boolean).length}/{playtest.length}
            </span>
          </div>
          <ul className="brief-todo" aria-label="Danh sách tự kiểm tra">
            {playtest.map((step, i) => (
              <li key={i}>
                <label>
                  <input
                    type="checkbox"
                    checked={Boolean(checked[i])}
                    onChange={(e) => setChecked((prev) => ({ ...prev, [i]: e.target.checked }))}
                  />
                  <span>
                    <InlineText text={step} />
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </div>
      )}

      {reviewer &&
        (reviewer.non_blocking_notes.length > 0 || reviewer.spec_checks.some((c) => c.passed)) && (
          <details className="brief-details">
            <summary>
              Chi tiết thêm: {reviewer.non_blocking_notes.length} góp ý không bắt buộc ·{" "}
              {passedCount} tiêu chí đã đạt
            </summary>
            {reviewer.non_blocking_notes.length > 0 && (
              <ItemList items={reviewer.non_blocking_notes} label="Góp ý không bắt buộc" />
            )}
            <ul className="brief-checks" aria-label="Tiêu chí đã đạt">
              {reviewer.spec_checks
                .filter((c) => c.passed)
                .map((c, i) => (
                  <li key={i}>
                    <CheckCircle2 size={13} className="brief-icon-ok" aria-hidden />
                    <span>
                      <InlineText text={c.criterion} />
                      {c.evidence && (
                        <span className="brief-evidence">
                          <InlineText text={c.evidence} />
                        </span>
                      )}
                    </span>
                  </li>
                ))}
            </ul>
          </details>
        )}
    </section>
  );
};
