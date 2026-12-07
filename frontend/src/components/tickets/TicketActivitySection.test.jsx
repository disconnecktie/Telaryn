import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import TicketActivitySection from "./TicketActivitySection";

const base = { source_type: "activity_event", source_id: 1, actor_type: "user", actor_name: "Example user", created_at: "2026-12-07T10:00:00Z", previous_value: null };
function show(event, projects = []) {
  return render(<TicketActivitySection items={[{ ...base, ...event }]} projects={projects} expanded />);
}

test.each([false, true])("summarizes project review creation and preserves original payload (imported=%s)", (imported) => {
  const payload = { changes: [{ proposal_type: "create_ticket", created: { title: "Puzzle engine", priority: "high", ticket_type: "task", acceptance_criteria: ["Valid cipher"], subtasks: ["Build mapping"] } }] };
  show({ event_type: "project_review_applied", field_name: "project_review", new_value: payload, imported, source_actor_type: "user", actor_name: imported ? null : "Example user", note: "Approved changes" });
  expect(screen.getByText("Ticket created through Project Review")).toBeInTheDocument();
  expect(screen.getByText("Puzzle engine")).toBeInTheDocument();
  expect(screen.getByText("Valid cipher")).toBeInTheDocument();
  expect(screen.getByText("Build mapping")).toBeInTheDocument();
  expect(screen.getByText("Approved changes")).toBeInTheDocument();
  expect(screen.getByText(imported ? "Imported history · user" : "Example user")).toBeInTheDocument();
  const raw = screen.getByText("View original change details").closest("details");
  expect(raw).not.toHaveAttribute("open");
  expect(raw.querySelector("pre").textContent).toBe(JSON.stringify(payload, null, 2));
  expect(raw.querySelectorAll("pre")).toHaveLength(1);
  expect(screen.queryByText("[object Object]")).not.toBeInTheDocument();
  expect(document.querySelector("time")).toHaveAttribute("datetime", base.created_at);
});

test("shows project review field edits and added child items", () => {
  show({ event_type: "project_review_applied", field_name: "project_review", new_value: { changes: [
    { proposal_type: "edit_ticket", fields: { title: { before: "Old", after: "New" } } },
    { proposal_type: "add_acceptance_criteria", fields: { acceptance_criteria: [{ text: "Test output" }] } },
    { proposal_type: "add_subtasks", fields: { subtasks: [{ title: "Write tests" }] } }
  ] } });
  expect(screen.getByText("Old → New")).toBeInTheDocument();
  expect(screen.getByText(/Added: Test output/)).toBeInTheDocument();
  expect(screen.getByText(/Added: Write tests/)).toBeInTheDocument();
});

test("unknown structured events have a collapsed readable fallback", () => {
  const payload = { nested: [{ key: "value" }, null] };
  show({ event_type: "future_event", field_name: "future", new_value: payload });
  expect(screen.getByText("Structured change recorded.")).toBeInTheDocument();
  const raw = screen.getByText("View original change details").closest("details");
  expect(raw).not.toHaveAttribute("open");
  expect(raw.querySelector("pre").textContent).toBe(JSON.stringify(payload, null, 2));
});

test("imported drawer snapshots compare historical values without current project lookup", () => {
  const child = { text: "Unchanged criterion", completed: false };
  show({ event_type: "drawer_session_committed", imported: true, source_actor_type: "user", previous_value: { ticket: { project_id: 1 }, acceptance_criteria: [child] }, new_value: { ticket: { project_id: 2 }, acceptance_criteria: [child] } }, [{ id: 1, name: "Unrelated live project" }]);
  expect(screen.getByText("1 change committed")).toBeInTheDocument();
  expect(screen.getByText("Historical project reference: 1 → Historical project reference: 2")).toBeInTheDocument();
  expect(screen.queryByText("Unrelated live project")).not.toBeInTheDocument();
  expect(screen.queryByText("Unchanged criterion")).not.toBeInTheDocument();
});

test("imported ticket creation shows readable counts and collapses large child lists", () => {
  show({ event_type: "ticket_created", imported: true, new_value: { title: "Imported ticket", status: "ready", priority: "high", ticket_type: "development", acceptance_criteria: Array.from({ length: 8 }, (_, i) => ({ text: "Criterion " + i })), subtasks: [{ title: "Task" }] } });
  expect(screen.getByText("Imported ticket")).toBeInTheDocument();
  expect(screen.getByText("Status: Ready · Priority: High · Type: Development")).toBeInTheDocument();
  expect(screen.getByText("9 items created with ticket").closest("details")).not.toHaveAttribute("open");
  expect(screen.getByText("View original change details").closest("details")).not.toHaveAttribute("open");
});

test("native scalar changes retain existing live project labels", () => {
  show({ event_type: "ticket_field_changed", field_name: "project_id", previous_value: 1, new_value: 2 }, [{ id: 1, name: "Original project" }, { id: 2, name: "New project" }]);
  expect(screen.getByText("Original project")).toBeInTheDocument();
  expect(screen.getByText("New project")).toBeInTheDocument();
});

test("null and malformed collection payloads do not crash activity", () => {
  show({ event_type: "ai_review_applied", new_value: { ticket_changes: {}, acceptance_criteria: null, subtasks: [] } });
  expect(screen.getByText("0 Telaryn suggestions applied")).toBeInTheDocument();
});
