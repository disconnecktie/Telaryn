import { useEffect, useState } from "react";
import "./AtlasReviewProgress.css";

function ElapsedTime({ startedAt }) {
  const [mountedAt] = useState(() => Date.now());
  const [now, setNow] = useState(mountedAt);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const parsed = typeof startedAt === "number" ? startedAt : Date.parse(startedAt);
  const start = Number.isFinite(parsed) ? parsed : mountedAt;
  const seconds = Math.max(0, Math.floor((now - start) / 1000));
  const format = (n) => String(n).padStart(2, "0");
  return (
    <span className="atlas-review-elapsed" role="timer" aria-live="off" aria-label="Elapsed time">
      {format(Math.floor(seconds / 60))}:{format(seconds % 60)}
    </span>
  );
}

function AtlasReviewProgress({
  onCancel,
  compact = false,
  label = "Telaryn is reviewing",
  cancelLabel = "Cancel Review",
  startedAt,
}) {
  return (
    <div className={`atlas-review-progress${compact ? " compact" : ""}`}>
      <span className="atlas-thinking-mark" aria-hidden="true">
        <span /><span /><span />
      </span>
      <span className="atlas-review-progress-label" role="status">{label}</span>
      <ElapsedTime startedAt={startedAt} />
      {onCancel && (
        <button type="button" className="atlas-review-cancel-button"
          onClick={onCancel} aria-label={cancelLabel}>
          Cancel
        </button>
      )}
    </div>
  );
}

export default AtlasReviewProgress;
