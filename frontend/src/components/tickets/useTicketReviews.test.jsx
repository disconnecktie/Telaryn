import { act, renderHook } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { createAIReview } from "../../api";
import { useTicketReviews } from "./useTicketReviews";

vi.mock("../../api", () => ({ createAIReview: vi.fn() }));

test("keeps ticket requests isolated across navigation, failed retries and sign-out", async () => {
  const pending = Promise.withResolvers();
  createAIReview.mockReturnValueOnce(pending.promise);
  const { result, rerender } = renderHook((id) => useTicketReviews(id), { initialProps: 1 });
  let request;
  act(() => {
    request = result.current.runAIReview();
    void result.current.runAIReview();
  });
  expect(createAIReview).toHaveBeenCalledTimes(1);
  const start = result.current.reviewStartedAt;
  rerender(2);
  expect(result.current.aiReviewLoading).toBe(false);
  rerender(1);
  expect(result.current.reviewStartedAt).toBe(start);
  rerender(2);
  await act(async () => {
    pending.resolve({ id: 4, acceptance_criteria: ["Ready"] });
    await request;
  });
  expect(result.current.aiReview).toBeUndefined();
  rerender(1);
  expect(result.current.aiReview.id).toBe(4);
  createAIReview.mockRejectedValueOnce(new Error("Timeout"));
  await act(async () => result.current.runAIReview());
  expect(result.current.aiReviewError).toBe("Timeout");
  expect(result.current.aiReviewLoading).toBe(false);
  expect(result.current.aiReview.id).toBe(4);
  const late = Promise.withResolvers();
  createAIReview.mockReturnValueOnce(late.promise);
  act(() => { request = result.current.runAIReview(); });
  act(() => result.current.resetReviews());
  expect(createAIReview.mock.lastCall[1].signal.aborted).toBe(true);
  await act(async () => {
    late.resolve({ id: 5, acceptance_criteria: [] });
    await request;
  });
  expect(result.current.aiReview).toBeUndefined();
});
