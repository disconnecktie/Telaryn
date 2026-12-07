// Presents authoritative activity sources as one readable, newest-first timeline.
import { useRef, useState } from "react";
import "./TicketActivitySection.css";
import useDrawerTargetFocus from "../../hooks/useDrawerTargetFocus";

const COLLAPSIBLE_UPDATE_LENGTH = 180;

function CollapsibleUpdate({ children, className = "" }) {
  const [expanded, setExpanded] = useState(false);
  const text = String(children || "");
  const isLong = text.length > COLLAPSIBLE_UPDATE_LENGTH || text.split("\n").length > 3;

  return (
    <div className="activity-collapsible-update">
      <p className={`${className}${isLong && !expanded ? " activity-update-clamped" : ""}`.trim()}>
        {text}
      </p>
      {isLong && (
        <button
          type="button"
          className="activity-update-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((current) => !current)}
        >
          {expanded ? "Show Less" : "Show Full Update"}
        </button>
      )}
    </div>
  );
}

function titleCase(value) {
  return String(value)
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function parseAtlasTimestamp(value) {
  // Older SQLite rows contain UTC clock time without an offset marker.
  const hasOffset = /(?:Z|[+-]\d{2}:\d{2})$/i.test(value);
  return new Date(hasOffset ? value : `${value}Z`);
}

function isStructured(value) {
  return value !== null && typeof value === "object";
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function formatValue(fieldName, value, projects, imported = false) {
  if (value === null || value === undefined || value === "") {
    return "None";
  }

  if (isStructured(value)) return JSON.stringify(value, null, 2);

  if (fieldName === "project_id") {
    if (imported) return `Historical project reference: ${value}`;
    return projects.find((project) => project.id === value)?.name || "Project unavailable";
  }

  if (["status", "priority", "ticket_type"].includes(fieldName)) {
    return titleCase(value);
  }

  return String(value);
}

function ActivityValues({ item, projects }) {
  const previous = formatValue(item.field_name, item.previous_value, projects, item.imported);
  const next = formatValue(item.field_name, item.new_value, projects, item.imported);

  if (item.field_name === "description" || isStructured(item.previous_value) || isStructured(item.new_value)) {
    return (
      <details className="activity-description-change">
        <summary>{item.field_name === "description" ? "View description changes" : "View field changes"}</summary>
        <div><span>Before</span><p>{previous}</p></div>
        <div><span>After</span><p>{next}</p></div>
      </details>
    );
  }

  return (
    <p className="activity-values">
      <span>{previous}</span>
      <span aria-hidden="true">→</span>
      <strong>{next}</strong>
    </p>
  );
}

function resourceLabel(value, isCriterion) {
  if (typeof value === "string") return value;
  if (isCriterion) {
    const state = value?.deferred ? "Deferred" : value?.completed ? "Complete" : "Incomplete";
    return `${value?.text || "Untitled criterion"} · ${state}`;
  }
  return [value?.title || "Untitled subtask", titleCase(value?.status || "todo"), value?.description]
    .filter(Boolean)
    .join(" · ");
}

function collectionChanges(item) {
  const previous = asArray(item.previous_value);
  const next = asArray(item.new_value);
  if (item.imported || [...previous, ...next].some((value) => !value?.id)) {
    const remaining = [...previous];
    const changes = [];
    for (const value of next) {
      const match = remaining.findIndex((old) => JSON.stringify(old) === JSON.stringify(value));
      if (match >= 0) remaining.splice(match, 1);
      else changes.push({ kind: "Added", value });
    }
    return [...changes, ...remaining.map((value) => ({ kind: "Removed", value }))];
  }
  const previousById = new Map(previous.filter((value) => value.id).map((value) => [value.id, value]));
  const nextById = new Map(next.filter((value) => value.id).map((value) => [value.id, value]));
  const changes = [];
  next.forEach((value) => {
    if (!value.id || !previousById.has(value.id)) changes.push({ kind: "Added", value });
    else if (JSON.stringify(previousById.get(value.id)) !== JSON.stringify(value)) {
      changes.push({ kind: "Changed", value, previous: previousById.get(value.id) });
    }
  });
  previous.forEach((value) => {
    if (value.id && !nextById.has(value.id)) changes.push({ kind: "Removed", value });
  });
  return changes;
}

function criterionOutcome(change) {
  if (change.kind !== "Changed") return change.kind;
  if (change.previous?.deferred !== change.value?.deferred) {
    return change.value.deferred ? "Deferred" : "Restored";
  }
  if (change.previous?.completed !== change.value?.completed) {
    return change.value.completed ? "Met" : "Reopened";
  }
  return "Edited";
}

function subtaskOutcome(change) {
  if (change.kind !== "Changed") return change.kind;
  if (change.previous?.status !== change.value?.status) {
    return titleCase(change.value.status);
  }
  return "Edited";
}

function StructureChangeGroup({ title, changes, isCriterion }) {
  if (!changes.length) return null;
  return (
    <section className="activity-change-group">
      <h4>{title}<span>{changes.length}</span></h4>
      <ul>
        {changes.map((change, index) => {
          const outcome = isCriterion ? criterionOutcome(change) : subtaskOutcome(change);
          const label = resourceLabel(change.value, isCriterion);
          return (
            <li key={`${title}-${index}`}>
              <span className={`activity-outcome ${outcome.toLowerCase().replaceAll(" ", "-")}`}>
                {outcome}
              </span>
              <p>{label}</p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function StructureActivityValues({ item }) {
  const isCriterion = item.event_type.startsWith("acceptance_criter");
  const isCollection = ["acceptance_criteria_changed", "subtasks_changed"].includes(item.event_type);
  if (isCollection) {
    return (
      <ul className="activity-structure-changes">
        {collectionChanges(item).map((change, index) => (
          <li key={`${change.kind}-${change.value?.id || index}`}>
            <strong>{change.kind}:</strong> {resourceLabel(change.value, isCriterion)}
          </li>
        ))}
      </ul>
    );
  }
  const value = item.event_type.endsWith("_removed") ? item.previous_value : item.new_value;
  return <p className="activity-content">{resourceLabel(value, isCriterion)}</p>;
}

function DrawerSessionActivityValues({ item, projects }) {
  const previous = item.previous_value || {};
  const next = item.new_value || {};
  const ticketChanges = Object.keys(next.ticket || {}).filter(
    (field) => JSON.stringify(previous.ticket?.[field]) !== JSON.stringify(next.ticket[field])
  );
  const criteriaChanges = collectionChanges({
    imported: item.imported,
    previous_value: previous.acceptance_criteria,
    new_value: next.acceptance_criteria,
  });
  const subtaskChanges = collectionChanges({
    imported: item.imported,
    previous_value: previous.subtasks,
    new_value: next.subtasks,
  });
  const changeCount = ticketChanges.length + criteriaChanges.length + subtaskChanges.length;
  const includesDescription = ticketChanges.includes("description");
  const descriptionOnly = includesDescription && changeCount === 1;
  const summary = descriptionOnly
    ? "Description changed"
    : `${changeCount} ${changeCount === 1 ? "change" : "changes"} committed`;

  return (
    <details
      className="activity-description-change"
      open={changeCount <= 3 && !includesDescription}
    >
      <summary>{summary}</summary>
      <div className="activity-change-groups">
        {ticketChanges.length > 0 && (
          <section className="activity-change-group">
            <h4>Ticket<span>{ticketChanges.length}</span></h4>
            <ul>
              {ticketChanges.map((field) => (
                <li key={field}>
                  <span className="activity-outcome edited">{titleCase(field)}</span>
                  <p>{formatValue(field, previous.ticket?.[field], projects, item.imported)} → {formatValue(field, next.ticket[field], projects, item.imported)}</p>
                </li>
              ))}
            </ul>
          </section>
        )}
        <StructureChangeGroup title="Acceptance Criteria" changes={criteriaChanges} isCriterion />
        <StructureChangeGroup title="Subtasks" changes={subtaskChanges} isCriterion={false} />
      </div>
    </details>
  );
}

function AIReviewActivityValues({ item, projects }) {
  const values = item.new_value || {};
  const ticketChanges = asArray(values.ticket_changes).filter((change) => change && typeof change.field_name === "string");
  const criteria = asArray(values.acceptance_criteria);
  const subtasks = asArray(values.subtasks);
  const changeCount = ticketChanges.length + criteria.length + subtasks.length;
  const includesDescription = ticketChanges.some(
    (change) => change.field_name === "description"
  );

  return (
    <details
      className="activity-description-change"
      open={changeCount <= 3 && !includesDescription}
    >
      <summary>{changeCount} Telaryn {changeCount === 1 ? "suggestion" : "suggestions"} applied</summary>
      <div className="activity-change-groups">
        {ticketChanges.length > 0 && (
          <section className="activity-change-group">
            <h4>Ticket<span>{ticketChanges.length}</span></h4>
            <ul>
              {ticketChanges.map((change) => (
                <li key={change.field_name}>
                  <span className="activity-outcome edited">{titleCase(change.field_name)}</span>
                  <p>{formatValue(change.field_name, change.previous_value, projects, item.imported)} → {formatValue(change.field_name, change.new_value, projects, item.imported)}</p>
                </li>
              ))}
            </ul>
          </section>
        )}
        {criteria.length > 0 && (
          <StructureChangeGroup
            title="Acceptance Criteria"
            changes={criteria.map((value) => ({ kind: "Added", value }))}
            isCriterion
          />
        )}
        {subtasks.length > 0 && (
          <StructureChangeGroup
            title="Subtasks"
            changes={subtasks.map((value) => ({ kind: "Added", value }))}
            isCriterion={false}
          />
        )}
      </div>
    </details>
  );
}

function TicketCreationActivityValues({ item }) {
  const criteria = asArray(item.new_value?.acceptance_criteria);
  const subtasks = asArray(item.new_value?.subtasks);
  const itemCount = criteria.length + subtasks.length;
  if (!itemCount) return null;

  return (
    <details className="activity-description-change" open={itemCount <= 3}>
      <summary>{itemCount} items created with ticket</summary>
      {criteria.map((criterion, index) => (
        <div key={`created-criterion-${criterion?.id || index}`}>
          <span>Acceptance Criterion</span>
          <p>{resourceLabel(criterion, true)}</p>
        </div>
      ))}
      {subtasks.map((subtask, index) => (
        <div key={`created-subtask-${subtask?.id || index}`}>
          <span>Subtask</span>
          <p>{resourceLabel(subtask, false)}</p>
        </div>
      ))}
    </details>
  );
}

function ProgressReviewActivityValues({ item }) {
  const raw = item.new_value || {};
  const result = Object.fromEntries(["applied", "stale", "not_selected"].map((key) => [key, asArray(raw[key]).map((value) => formatValue(null, value, [], true))]));
  return <details className="activity-description-change" open>
    <summary>{result.applied?.length || 0} progress {(result.applied?.length || 0) === 1 ? "item" : "items"} approved</summary>
    <div className="activity-change-groups">
      {result.applied?.length > 0 && <p>Completed: {result.applied.join(", ")}</p>}
      {result.stale?.length > 0 && <p>Skipped because the ticket changed: {result.stale.join(", ")}</p>}
      {result.not_selected?.length > 0 && <p>Not selected: {result.not_selected.join(", ")}</p>}
    </div>
  </details>;
}

function OriginalActivityDetails({ item }) {
  return (
    <details className="activity-description-change activity-original-details">
      <summary>View original change details</summary>
      {item.previous_value != null && <div><span>Before</span><pre>{JSON.stringify(item.previous_value, null, 2)}</pre></div>}
      <div><span>After</span><pre>{JSON.stringify(item.new_value ?? null, null, 2)}</pre></div>
    </details>
  );
}

function ProjectReviewActivityValues({ item, projects }) {
  const changes = asArray(item.new_value?.changes);
  const createdTickets = changes.filter((change) => change?.proposal_type === "create_ticket");
  const large = changes.length > 3 || changes.some((change) => change?.fields?.description || Object.values(change?.fields || {}).some((value) => Array.isArray(value) && value.length > 3));
  return (
    <details className="activity-description-change" open={changes.length > 0 && !large}>
      <summary>{changes.length ? createdTickets.length === 1 && changes.length === 1 ? "Ticket created through Project Review" : `${changes.length} approved project review ${changes.length === 1 ? "change" : "changes"}` : "Project review details"}</summary>
      <div className="activity-change-groups">
        {changes.map((change, index) => {
          const created = change?.created;
          const fields = change?.fields || {};
          return (
            <section className="activity-change-group" key={index}>
              <h4>{change?.proposal_type === "create_ticket" ? "Created ticket" : titleCase(change?.proposal_type || "Approved change")}</h4>
              {created && <>
                <p>{created.title || "Ticket created"}</p>
                <p>{[created.priority && `Priority: ${titleCase(created.priority)}`, created.ticket_type && `Type: ${titleCase(created.ticket_type)}`].filter(Boolean).join(" · ")}</p>
                <TicketCreationActivityValues item={{ new_value: created }} />
              </>}
              {Object.entries(fields).map(([field, value]) => (
                <div key={field}>
                  <span>{titleCase(field)}</span>
                  {["acceptance_criteria", "subtasks"].includes(field) && Array.isArray(value)
                    ? <ul className="activity-structure-changes">{value.map((child, childIndex) => <li key={childIndex}><p>Added: {resourceLabel(child, field === "acceptance_criteria")}</p></li>)}</ul>
                    : <p>{isStructured(value) && ("before" in value || "after" in value)
                      ? `${formatValue(field, value.before, projects, item.imported)} → ${formatValue(field, value.after, projects, item.imported)}`
                      : formatValue(field, value, projects, item.imported)}</p>}
                </div>
              ))}
            </section>
          );
        })}
      </div>
    </details>
  );
}

function ActivityItem({ item, projects }) {
  const eventHeadings = {
    ticket_created: "Ticket created",
    ticket_update_added: "Update added",
    status_changed: "Status changed",
    acceptance_criterion_added: "Acceptance criterion added",
    acceptance_criterion_updated: "Acceptance criterion changed",
    acceptance_criterion_removed: "Acceptance criterion removed",
    acceptance_criteria_changed: "Acceptance criteria changed",
    subtask_added: "Subtask added",
    subtask_updated: "Subtask changed",
    subtask_removed: "Subtask removed",
    subtasks_changed: "Subtasks changed",
    drawer_session_committed: "Ticket update committed",
    ai_review_applied: "Telaryn review applied",
    project_review_applied: "Project Review Applied",
    ai_progress_review_applied: "Telaryn progress review applied",
  };
  let heading = eventHeadings[item.event_type] || titleCase(item.event_type);
  if (item.event_type === "ticket_field_changed") {
    heading = `${titleCase(item.field_name)} changed`;
  }
  const isStructureEvent = item.event_type.startsWith("acceptance_criter") || item.event_type.startsWith("subtask");
  const isDrawerSession = item.event_type === "drawer_session_committed";
  const isAIReview = item.event_type === "ai_review_applied";
  const isProgressReview = item.event_type === "ai_progress_review_applied";
  const actorLabel = item.imported
    ? `Imported history${item.actor_name ? ` · ${item.actor_name}` : item.source_actor_type ? ` · ${item.source_actor_type}` : ""}`
    : item.actor_type === "user"
    ? item.actor_name || "Telaryn user"
    : item.actor_type === "local_user"
      ? "Legacy local activity"
      : item.actor_type === "atlas_ai"
        ? "Telaryn AI"
        : item.actor_type;

  const isProjectReview = item.event_type === "project_review_applied";
  const structured = isStructured(item.previous_value) || isStructured(item.new_value);
  const hasKnownRenderer = isStructureEvent || isDrawerSession || isAIReview || isProgressReview || isProjectReview || item.event_type === "ticket_created";

  return (
    <article className={`activity-item ${item.event_type}`}>
      <strong className="activity-heading">{heading}</strong>
      {item.content && (
        item.event_type === "ticket_update_added"
          ? <CollapsibleUpdate className="activity-content">{item.content}</CollapsibleUpdate>
          : <p className="activity-content">{item.content}</p>
      )}
      {item.event_type === "ticket_created" && item.new_value?.title && (
        <>
          <p className="activity-content">{item.new_value.title}</p>
          <p className="activity-content">{[item.new_value.status && `Status: ${titleCase(item.new_value.status)}`, item.new_value.priority && `Priority: ${titleCase(item.new_value.priority)}`, item.new_value.ticket_type && `Type: ${titleCase(item.new_value.ticket_type)}`].filter(Boolean).join(" · ")}</p>
          <TicketCreationActivityValues item={item} />
        </>
      )}
      {isStructureEvent && <StructureActivityValues item={item} />}
      {isDrawerSession && <DrawerSessionActivityValues item={item} projects={projects} />}
      {isAIReview && <AIReviewActivityValues item={item} projects={projects} />}
      {isProgressReview && <ProgressReviewActivityValues item={item} />}
      {isProjectReview && <ProjectReviewActivityValues item={item} projects={projects} />}
      {item.field_name && !hasKnownRenderer && (!structured || item.event_type === "ticket_field_changed") && (
        <ActivityValues item={item} projects={projects} />
      )}
      {structured && !hasKnownRenderer && <p className="activity-content">Structured change recorded.</p>}
      {(structured || (item.imported && item.source_type === "activity_event")) && <OriginalActivityDetails item={item} />}
      {item.note && (
        <div className="activity-note">
          <span>Update</span>
          <CollapsibleUpdate>{item.note}</CollapsibleUpdate>
        </div>
      )}
      <div className="activity-meta">
        <span>{actorLabel}</span>
        <time dateTime={item.created_at}>
          {parseAtlasTimestamp(item.created_at).toLocaleString()}
        </time>
        {item.attachment_count > 0 && (
          <span>{item.attachment_count} {item.attachment_count === 1 ? "attachment" : "attachments"}</span>
        )}
      </div>
    </article>
  );
}

// Presents all authorized ticket history while leaving storage and loading to its hook.
function TicketActivitySection({
  items,
  projects,
  loading,
  error,
  expanded,
  adding,
  canAdd,
  draft,
  saving,
  onStartAdding,
  onDraftChange,
  onCancelAdding,
  onSave,
  onToggleExpanded,
}) {
  const visibleItems = expanded ? items : items.slice(0, 3);
  const updateFieldRef = useRef(null);
  useDrawerTargetFocus(adding, updateFieldRef);

  return (
    <section className="detail-section">
      <div className="detail-section-header">
        <p className="detail-label">Activity · {items.length}</p>
        {canAdd && (
          <button type="button" className="activity-add-button" onClick={onStartAdding}>
            + Add Update
          </button>
        )}
      </div>

      {adding && (
        <form className="activity-update-form" onSubmit={onSave}>
          <textarea
            ref={updateFieldRef}
            rows="4"
            maxLength="5000"
            placeholder="What changed, what did you learn, or what happens next?"
            value={draft}
            onChange={(event) => onDraftChange(event.target.value)}
          />
          <div className="activity-attachment-boundary">
            <button type="button" disabled>Attach File</button>
            <span>Attachments are coming next. Uploading will never automatically send a file to AI.</span>
          </div>
          <div className="activity-update-actions">
            <button type="button" className="secondary-button" onClick={onCancelAdding}>Cancel</button>
            <button type="submit" className="ai-button" disabled={!draft.trim() || saving}>
              {saving ? "Saving..." : "Record Update"}
            </button>
          </div>
        </form>
      )}

      {error && <p className="criterion-error">{error}</p>}
      {loading ? (
        <p className="muted">Loading activity...</p>
      ) : items.length === 0 ? (
        <p className="muted">No progress recorded yet. Use Add Update to capture what changed, what you learned, or what happens next.</p>
      ) : (
        <>
          <div className="activity-list">
            {visibleItems.map((item) => (
              <ActivityItem
                item={item}
                projects={projects}
                key={`${item.source_type}-${item.source_id}`}
              />
            ))}
          </div>
          {items.length > 3 && (
            <button type="button" className="activity-toggle" onClick={onToggleExpanded} aria-expanded={expanded}>
              {expanded ? "Show Recent Only" : "Show History"}
            </button>
          )}
        </>
      )}
    </section>
  );
}

export default TicketActivitySection;
