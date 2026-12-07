import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ProjectImportPanel from "./ProjectImportPanel";
import { applyProjectImport, previewProjectImport } from "../../api";

vi.mock("../../api", () => ({ applyProjectImport: vi.fn(), previewProjectImport: vi.fn() }));

const preview = {
  project: { name: "Synthetic project", local_reference: "PRJ-001", archived: false, private: true },
  counts: { tickets: 2 }, ticket_statuses: { done: 1, ready: 1 },
  can_import: true, approval_token: "synthetic-token", conflicts: [], warnings: ["Attachments unavailable"],
};
const result = { project_id: 10, project: { name: "Synthetic project", local_reference: "PRJ-002" },
  counts: { tickets: 2 }, reference_mappings: [], warnings: [] };

function open(onImported = vi.fn()) {
  render(<ProjectImportPanel onImported={onImported} />);
  fireEvent.click(screen.getByRole("button", { name: "Import Project" }));
  const file = new File(['{}'], "project.json", { type: "application/json" });
  fireEvent.change(screen.getByLabelText(/Project export/), { target: { files: [file] } });
  fireEvent.click(screen.getByRole("button", { name: "Preview import" }));
  return file;
}

beforeEach(() => {
  vi.resetAllMocks();
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
});

describe("Project import", () => {
  it("requires explicit approval and sends the original file", async () => {
    previewProjectImport.mockResolvedValue(preview);
    applyProjectImport.mockResolvedValue(result);
    const onImported = vi.fn().mockResolvedValue(undefined);
    const file = open(onImported);
    const button = await screen.findByRole("button", { name: "Import approved project" });
    expect(button).toBeDisabled();
    expect(previewProjectImport).toHaveBeenCalledWith(file);
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(button);
    await screen.findByText(/was imported as PRJ-002/);
    expect(applyProjectImport).toHaveBeenCalledWith(file, "synthetic-token");
    await waitFor(() => expect(onImported).toHaveBeenCalledWith(result));
  });
  it("blocks conflicts and allows cancellation without writes", async () => {
    previewProjectImport.mockResolvedValue({ ...preview, can_import: false, conflicts: ["Already exists"] });
    open();
    await screen.findByText("Already exists");
    expect(screen.queryByRole("button", { name: "Import approved project" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(applyProjectImport).not.toHaveBeenCalled();
  });
  it("does not retry a successful import when refresh fails", async () => {
    previewProjectImport.mockResolvedValue(preview);
    applyProjectImport.mockResolvedValue(result);
    const onImported = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(undefined);
    open(onImported);
    fireEvent.click(await screen.findByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Import approved project" }));
    await screen.findByText(/Import succeeded, but workspace refresh failed/);
    fireEvent.click(screen.getByRole("button", { name: "Retry refresh" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(2));
    expect(applyProjectImport).toHaveBeenCalledTimes(1);
  });
});
