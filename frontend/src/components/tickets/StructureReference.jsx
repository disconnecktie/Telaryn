// Presents stable nested-work identifiers without exposing database row IDs.
import "./StructureReference.css";

function StructureReference({ prefix, referenceNumber, id, ticketPublicId, itemName }) {
  const hasReferenceNumber = Number.isInteger(referenceNumber) && referenceNumber > 0;
  const persisted = hasReferenceNumber || (id !== null && id !== undefined);
  // A database row ID only indicates persistence; it is not a work reference.
  const reference = hasReferenceNumber
    ? `${prefix}-${String(referenceNumber).padStart(3, "0")}`
    : persisted
      ? `${prefix}-???`
      : "NEW";
  const completeReference = hasReferenceNumber && ticketPublicId
    ? `${ticketPublicId}-${reference}`
    : reference;
  const accessibleLabel = hasReferenceNumber
    ? `${itemName} reference ${completeReference}`
    : persisted
      ? `${itemName} reference unavailable`
      : `New ${itemName}; a permanent reference will be assigned after save`;

  return (
    <span
      className={`structure-reference ${persisted ? "" : "pending"}`}
      aria-label={accessibleLabel}
      title={persisted && completeReference !== reference ? `${accessibleLabel}. Full reference: ${completeReference}` : accessibleLabel}
    >
      {reference}
    </span>
  );
}

export default StructureReference;
