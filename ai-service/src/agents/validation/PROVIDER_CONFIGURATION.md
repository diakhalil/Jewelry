# Validation provider trust boundary

Validation provider implementations are not present in this package. The
Database Agent, 3D Configuration Agent, and approved pricing owner must provide
the typed interfaces declared in `providers.py` before their checks can pass.

The application must construct and inject provider instances from server-owned
configuration at startup or another trusted composition boundary. HTTP request
data, `AgentState`, and LLM tool arguments must never select a provider class,
endpoint, database handle, credential, or pricing implementation. Secrets stay
in the existing server secret/configuration mechanism and must not be copied to
validation inputs, evidence, tool results, or logs.

Each provider must:

- Accept only the typed request contract and bind its result to the canonical
  request/configuration fingerprint supplied by Validation.
- Return the check-specific evidence model with bounded fields and approved
  provenance. Do not return SQL, unrestricted database rows, or customer/account
  data.
- Set `is_authoritative` and `is_current` only after source authorization and
  the owner's freshness policy have succeeded. Timestamps alone do not prove
  currentness.
- For Database Agent results, set `query_status="succeeded"` and
  `result_complete=True` only for successful exhaustive results. Use explicit
  `unavailable_components` only when that successful result establishes
  unavailability; failed queries are `query_status="failed"`, and unresolved
  results remain unresolved.
- For 3D results, attest `assembly_evidence_complete` and return exact assembled
  component IDs and quantities. Validation compares that manifest with the
  trusted expected manifest; geometry and compatibility policy stay with the
  3D Agent.
- For pricing, return the authoritative preview total and its currency. Currency
  identifiers and meaning must be established by the pricing owner; Validation
  performs no conversion or price calculation.
- Enforce bounded network timeouts in their client implementations, propagate
  failures as technical errors, and never convert timeouts into unavailable
  catalog/inventory results.

Only the complete server-owned validation policy can authorize design approval.
Focused validation reports a focused result and cannot approve a design. The
current full policy includes an adaptation check that remains incomplete until
its approved interface is integrated.
