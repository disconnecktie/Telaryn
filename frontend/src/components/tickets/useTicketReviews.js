// Ticket reviews use a single HTTP request. Keep them in memory for this session only.
import { useCallback, useEffect, useRef, useState } from "react";
import { createAIReview } from "../../api";

export function useTicketReviews(ticketId) {
  const [entries, setEntries] = useState({});
  const requests = useRef(new Map());
  const entry = entries[ticketId] || {};

  const resetReviews = useCallback(() => {
    for (const controller of requests.current.values()) controller.abort();
    requests.current.clear();
    setEntries({});
  }, []);

  useEffect(() => {
    const pending = requests.current;
    return () => {
      for (const controller of pending.values()) controller.abort();
      pending.clear();
    };
  }, []);

  function update(changes, id = ticketId) {
    setEntries((current) => ({
      ...current,
      [id]: { ...current[id], ...changes },
    }));
  }

  async function runAIReview() {
    if (ticketId == null || requests.current.has(ticketId)) return;
    const controller = new AbortController();
    requests.current.set(ticketId, controller);
    update({ startedAt: Date.now(), error: null });
    try {
      const review = await createAIReview(ticketId, { signal: controller.signal });
      if (requests.current.get(ticketId) !== controller) return;
      update({ review, startedAt: null, criteria: review.acceptance_criteria.map(() => true) });
    } catch (err) {
      if (requests.current.get(ticketId) === controller) {
        update({ startedAt: null, error: err.message || "Review interrupted. Please retry." });
      }
    } finally {
      if (requests.current.get(ticketId) === controller) requests.current.delete(ticketId);
    }
  }

  return {
    aiReview: entry.review,
    aiReviewError: entry.error,
    aiReviewLoading: entry.startedAt != null,
    reviewStartedAt: entry.startedAt,
    selectedReviewCriteria: entry.criteria || [],
    runAIReview,
    resetReviews,
    cancelAIReview: () => requests.current.get(ticketId)?.abort(),
    setAIReviewError: (error, id) => update({ error }, id),
    discardReview: () => update({ review: null, criteria: [], error: null }),
    toggleReviewCriterion: (index) => update({
      criteria: entry.criteria.map((checked, i) => i === index ? !checked : checked),
    }),
  };
}
