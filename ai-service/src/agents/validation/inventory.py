"""Deterministic exact-ID stock checks over Database Agent evidence."""

from __future__ import annotations

from collections import defaultdict

from .contracts import DatabaseComponentEvidence, DatabaseEvidence, DatabaseInventoryRequest
from .schemas import (
    CheckName,
    CheckResult,
    CheckStatus,
    ClarificationRequest,
    EvidenceSource,
    InventoryCheckInput,
    InventoryComponentResult,
    RequestedComponent,
    RevisionFeedback,
    ValidationRequest,
    _seal_check_result,
)


def aggregate_requested_components(
    components: list[RequestedComponent],
) -> tuple[list[RequestedComponent], list[str]]:
    """Aggregate repeated exact IDs without supplying missing quantity defaults."""
    totals: dict[tuple[str, str], int] = defaultdict(int)
    issues: list[str] = []
    for index, item in enumerate(components):
        if not item.component_id or not item.component_id.strip():
            issues.append(f"Component selection {index + 1} needs an exact component ID.")
            continue
        if item.quantity is None:
            issues.append(f"Quantity for component {item.component_id} must be confirmed.")
            continue
        if isinstance(item.quantity, bool) or item.quantity < 1:
            issues.append(f"Quantity for component {item.component_id} must be a positive whole number.")
            continue
        key = (item.component_type, item.component_id.strip())
        totals[key] += item.quantity
    aggregated = [
        RequestedComponent(component_type=kind, component_id=component_id, quantity=quantity)
        for (kind, component_id), quantity in sorted(totals.items())
    ]
    return aggregated, issues


def make_database_inventory_request(
    request_fingerprint: str,
    inventory: InventoryCheckInput,
) -> tuple[DatabaseInventoryRequest, list[RequestedComponent], list[str]]:
    components, issues = aggregate_requested_components(inventory.components)
    database_request = DatabaseInventoryRequest(
        request_fingerprint=request_fingerprint,
        material_id=inventory.material_id.strip() if inventory.material_id and inventory.material_id.strip() else None,
        components=components,
    )
    return database_request, components, issues


def validate_inventory_evidence(
    inventory: InventoryCheckInput,
    evidence: DatabaseEvidence | None,
    decision_request: ValidationRequest,
) -> CheckResult:
    """Check exact material/stone/charm IDs and aggregate repeated quantities."""
    db_request, requested, issues = make_database_inventory_request(
        decision_request.request_fingerprint, inventory,
    )
    material_id = inventory.material_id.strip() if inventory.material_id and inventory.material_id.strip() else None
    if inventory.material_id is not None and material_id is None:
        issues.append("The material selection needs an exact non-blank ID.")
    if material_id is None and not requested and not issues:
        issues.append("At least one confirmed material or component selection is required.")
    if issues:
        question = "Please confirm the missing inventory details: " + " ".join(issues)
        return CheckResult(
            check=CheckName.INVENTORY,
            status=CheckStatus.CLARIFICATION_REQUIRED,
            message="Inventory validation needs explicit component IDs and quantities.",
            clarification=ClarificationRequest(
                code="inventory_selection_incomplete",
                question=question,
                affected_fields=["inventory_request"],
                customer_confirmation_required=True,
            ),
        )
    if evidence is None:
        return CheckResult(
            check=CheckName.INVENTORY,
            status=CheckStatus.SKIPPED,
            message="Inventory evidence was not provided.",
        )
    if evidence.query_status == "failed":
        return CheckResult(
            check=CheckName.INVENTORY,
            status=CheckStatus.TECHNICAL_ERROR,
            evidence=evidence,
            message="The Database Agent reported an inventory query failure.",
        )
    if (
        evidence.operation != "inventory"
        or
        evidence.source != EvidenceSource.DATABASE_AGENT
        or evidence.request_fingerprint != db_request.request_fingerprint
        or not evidence.is_authoritative
        or not evidence.is_current
        or not evidence.result_complete
        or evidence.query_status != "succeeded"
        or evidence.truncated
    ):
        return CheckResult(
            check=CheckName.INVENTORY,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="Inventory evidence is incomplete, stale, or not authoritative for this request.",
        )

    rows: dict[tuple[str, str], DatabaseComponentEvidence] = {}
    for row in evidence.components:
        key = (row.component_type, str(row.component_id))
        if key in rows:
            return CheckResult(
                check=CheckName.INVENTORY,
                status=CheckStatus.SKIPPED,
                evidence=evidence,
                message="Inventory evidence contains duplicate component records.",
            )
        rows[key] = row

    expected_keys: set[tuple[str, str]] = set()
    if material_id:
        expected_keys.add(("material", material_id))
    expected_keys.update(
        (item.component_type, item.component_id or "") for item in requested
    )
    unavailable_keys = {
        (item.component_type, str(item.component_id)) for item in evidence.unavailable_components
    }
    unresolved_keys = {
        (item.component_type, str(item.component_id)) for item in evidence.unresolved_components
    }
    if (
        len(unavailable_keys) != len(evidence.unavailable_components)
        or len(unresolved_keys) != len(evidence.unresolved_components)
        or set(rows).intersection(unavailable_keys | unresolved_keys)
        or unavailable_keys.intersection(unresolved_keys)
        or (set(rows) | unavailable_keys | unresolved_keys) != expected_keys
    ):
        return CheckResult(
            check=CheckName.INVENTORY,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="Inventory evidence does not contain exactly the requested component IDs.",
        )
    if unresolved_keys:
        return CheckResult(
            check=CheckName.INVENTORY,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="The Database Agent marked one or more requested IDs unresolved; availability cannot be inferred.",
        )

    results: list[InventoryComponentResult] = []
    failures: list[str] = []
    if material_id:
        exists = ("material", material_id) in rows
        results.append(InventoryComponentResult(
            component_type="material",
            component_id=material_id,
            exists=exists,
            requested_quantity=None,
            available_quantity=None,
            quantity_sufficient=None,
        ))
        if ("material", material_id) in unavailable_keys:
            failures.append(f"Selected material {material_id} is unavailable.")

    for item in requested:
        component_id = item.component_id or ""
        key = (item.component_type, component_id)
        row = rows.get(key)
        exists = row is not None
        available = row.available_quantity if row else None
        if exists and row.requested_quantity != item.quantity:
            return CheckResult(
                check=CheckName.INVENTORY,
                status=CheckStatus.SKIPPED,
                evidence=evidence,
                message="Inventory evidence does not attest to the exact requested quantity.",
            )
        enough = bool(exists and available is not None and item.quantity is not None and item.quantity <= available)
        results.append(InventoryComponentResult(
            component_type=item.component_type,
            component_id=component_id,
            exists=exists,
            requested_quantity=item.quantity,
            available_quantity=available,
            quantity_sufficient=enough if exists else False,
        ))
        if key in unavailable_keys:
            failures.append(f"Selected {item.component_type} {component_id} is unavailable.")
        elif available is None:
            return CheckResult(
                check=CheckName.INVENTORY,
                status=CheckStatus.SKIPPED,
                evidence=evidence,
                inventory_components=results,
                message="Inventory evidence omitted an available quantity for a selected stocked component.",
            )
        elif not enough:
            failures.append(
                f"{item.component_type.capitalize()} {component_id} has insufficient stock: "
                f"requested {item.quantity}, available {available}."
            )

    if failures:
        message = " ".join(failures)
        feedback = RevisionFeedback(
            check=CheckName.INVENTORY,
            explanation=message,
            affected_fields=["inventory_request"],
            suggested_actions=["Revise the selected component IDs or quantities; do not substitute a component without customer confirmation."],
            customer_confirmation_required=False,
        )
        status = CheckStatus.FAILED
    else:
        message = "Every selected exact component ID exists and requested quantities are available."
        feedback = None
        status = CheckStatus.PASSED
    return _seal_check_result(CheckResult(
        check=CheckName.INVENTORY,
        status=status,
        evidence=evidence,
        message=message,
        revision_feedback=feedback,
        inventory_components=results,
    ))
