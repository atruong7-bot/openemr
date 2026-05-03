"""Tool functions exposed to the LangGraph agent.

All tools call OpenEMR's FHIR R4 API (not the standard REST API). This is a
deliberate choice: FHIR resources are accessible via `system/*` scopes that
the `client_credentials` grant can issue, while the standard `/api/...`
endpoints require `user/*` scopes that only work in user-context grants.

Switching every tool to FHIR also resolves AUDIT.md s1.4 / s3.2 / s4.6 —
the dual-identifier (:puuid vs :pid) inconsistency that the original
architecture inherited from OpenEMR's standard REST surface. FHIR uses one
identifier across the board, so the agent backend no longer has to maintain
both. See CHANGES.md s4 for the migration note.

Tool result shape:

    Success:
        {
            "ok": True,
            "data": <tool-specific payload>,
            "source_record_id": "openemr/<resource>/<id>",
            "fetched_at": "<iso8601 utc>",
            "notes": [<plain-string warnings the agent must surface>],
        }

    Failure:
        {
            "ok": False,
            "error": "forbidden" | "not_found" | "network" | "unavailable" | "config",
            "message": "<sanitized human-readable>",
            "source_record_id": None,
        }

Empty-allergy ambiguity (AUDIT.md s4.2):
  An empty AllergyIntolerance bundle is clinically ambiguous — it could mean
  "assessed and no known drug allergies" OR "nobody has documented allergies."
  `get_allergies` surfaces this in `notes` so the agent must say
  "list is empty - verify documentation" rather than "no allergies."
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.logging_setup import get_logger
from app.tools.openemr_client import (
    OpenEMRAPIError,
    OpenEMRAuthError,
    OpenEMRForbiddenError,
    get_openemr_client,
)

log = get_logger("openemr_tools")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ok(
    data: Any,
    *,
    source_record_id: str,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "data": data,
        "source_record_id": source_record_id,
        "fetched_at": _utc_now_iso(),
        "notes": list(notes or []),
    }


def _fail(error: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": error,
        "message": message,
        "source_record_id": None,
    }


async def _safe_call(label: str, coro) -> dict[str, Any]:
    """Run a tool body and convert known exceptions into structured failures."""
    try:
        return await coro
    except OpenEMRAuthError as exc:
        # Distinct from "forbidden": this is the agent's *own* OAuth client failing
        # to obtain a bearer (token endpoint rejected the assertion or scope set).
        # Without surfacing this distinctly, every tool result looks like a network
        # blip and the model says "no record found" — masking a deployment problem.
        log.error("tool_auth_error", tool=label, error=str(exc))
        return _fail(
            "config",
            "Agent could not authenticate to OpenEMR (OAuth token request was rejected). "
            "The EHR-side API client is likely missing, disabled, or registered without "
            "the required scopes — see DEPLOY.md.",
        )
    except OpenEMRForbiddenError as exc:
        log.warning(
            "tool_forbidden", tool=label, status_code=exc.status_code, endpoint=exc.endpoint
        )
        return _fail(
            "forbidden",
            "OpenEMR refused this request. The agent must not answer from prior knowledge.",
        )
    except OpenEMRAPIError as exc:
        if exc.status_code == 404:
            log.info("tool_not_found", tool=label, endpoint=exc.endpoint)
            return _fail("not_found", "OpenEMR returned no record for this request.")
        log.warning(
            "tool_api_error", tool=label, status_code=exc.status_code, endpoint=exc.endpoint
        )
        return _fail(
            "unavailable",
            f"OpenEMR returned an unexpected status ({exc.status_code}). Tool result is not trustworthy.",
        )
    except Exception:  # noqa: BLE001
        log.exception("tool_unexpected_exception", tool=label)
        return _fail("network", "Network or transport error while contacting OpenEMR.")


# ---------------------------------------------------------------------------
# FHIR Bundle helpers
# ---------------------------------------------------------------------------

def _bundle_resources(bundle: Any) -> list[dict[str, Any]]:
    """Pull resources out of a FHIR Bundle response. Returns [] for empty bundles."""
    if not isinstance(bundle, dict):
        return []
    entries = bundle.get("entry")
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for e in entries:
        if isinstance(e, dict):
            r = e.get("resource")
            if isinstance(r, dict):
                out.append(r)
    return out


def _first_or_none(seq):
    if isinstance(seq, list) and seq:
        return seq[0]
    return None


def _coding_display(codeable_concept):
    """Return the human-readable label of a FHIR CodeableConcept.

    Falls through `data-absent-reason` codings — these are FHIR's way of saying
    "we have no coded value." The narrative text or sibling text fields usually
    have the actual label.
    """
    if not isinstance(codeable_concept, dict):
        return None
    if codeable_concept.get("text"):
        return codeable_concept["text"]
    codings = codeable_concept.get("coding")
    if isinstance(codings, list) and codings:
        for c in codings:
            if not isinstance(c, dict):
                continue
            system = c.get("system") or ""
            # Skip data-absent-reason placeholders; caller should fall back.
            if "data-absent-reason" in system:
                continue
            display = c.get("display") or c.get("code")
            if display:
                return display
    return None


def _narrative_text(resource: dict[str, Any]) -> str | None:
    """Pull a plain-text label out of a FHIR resource's `text.div` (HTML
    narrative). OpenEMR sometimes stores the human-readable label here when
    no coded value is available.
    """
    if not isinstance(resource, dict):
        return None
    text = resource.get("text")
    if not isinstance(text, dict):
        return None
    div = text.get("div")
    if not isinstance(div, str) or not div:
        return None
    # Strip HTML tags very crudely; FHIR narrative is XHTML so simple regex is fine.
    import re as _re
    stripped = _re.sub(r"<[^>]+>", "", div).strip()
    return stripped or None


def _human_name(name_array) -> dict[str, str | None]:
    """Extract given + family names from a FHIR HumanName[]."""
    if not isinstance(name_array, list) or not name_array:
        return {"given": None, "family": None, "text": None}
    n = name_array[0] if isinstance(name_array[0], dict) else {}
    given_list = n.get("given")
    given = " ".join(given_list) if isinstance(given_list, list) else None
    return {
        "given": given,
        "family": n.get("family"),
        "text": n.get("text"),
    }


def _format_observation_value(resource: dict[str, Any]) -> str | None:
    if not isinstance(resource, dict):
        return None
    vq = resource.get("valueQuantity")
    if isinstance(vq, dict) and vq.get("value") is not None:
        unit = vq.get("unit") or ""
        return f"{vq['value']} {unit}".strip()
    if resource.get("valueString"):
        return resource["valueString"]
    vc = resource.get("valueCodeableConcept")
    if isinstance(vc, dict):
        return _coding_display(vc)
    return None


def _format_reference_range(ranges):
    if not isinstance(ranges, list) or not ranges:
        return None
    r = ranges[0]
    if not isinstance(r, dict):
        return None
    low = (r.get("low") or {}).get("value")
    high = (r.get("high") or {}).get("value")
    if low is None and high is None:
        return r.get("text")
    return f"{low if low is not None else ''}-{high if high is not None else ''}".strip()


def _medication_display(resource: dict[str, Any]) -> str | None:
    """MedicationRequest.medicationCodeableConcept OR medicationReference.display."""
    mcc = resource.get("medicationCodeableConcept")
    if isinstance(mcc, dict):
        d = _coding_display(mcc)
        if d:
            return d
    ref = resource.get("medicationReference")
    if isinstance(ref, dict):
        return ref.get("display")
    return None


def _dosage_display(resource: dict[str, Any]) -> str | None:
    """MedicationRequest.dosageInstruction[0].text or first sig string."""
    instructions = resource.get("dosageInstruction")
    if isinstance(instructions, list) and instructions:
        first = instructions[0]
        if isinstance(first, dict):
            return first.get("text")
    return None


# ---------------------------------------------------------------------------
# Patient lookup (FHIR)
# ---------------------------------------------------------------------------

async def _lookup_fhir_patient(identifier: str) -> dict[str, Any] | None:
    """Resolve a FHIR Patient resource. Accepts the FHIR resource id (uuid)."""
    client = get_openemr_client()
    path = f"/apis/{client.site}/fhir/Patient/{identifier}"
    try:
        return await client.request_json("GET", path)
    except OpenEMRAPIError as exc:
        if exc.status_code == 404:
            return None
        raise


# ---------------------------------------------------------------------------
# Tool: get_patient_summary
# ---------------------------------------------------------------------------

async def get_patient_summary(patient_identifier: str) -> dict[str, Any]:
    """Return demographics + clinical-summary fields for a single patient.

    Args:
        patient_identifier: FHIR Patient resource id.
    """
    async def _impl():
        patient = await _lookup_fhir_patient(patient_identifier)
        if patient is None:
            return _fail(
                "not_found",
                f"No FHIR Patient resource found for id {patient_identifier!r}.",
            )

        names = _human_name(patient.get("name"))
        notes: list[str] = []
        for field, label in (("birthDate", "date of birth"), ("gender", "gender")):
            if not patient.get(field):
                notes.append(f"Missing {label} on patient record.")
        if not (names["given"] or names["family"] or names["text"]):
            notes.append("Missing name on patient record.")

        # Optional: race + ethnicity sit on extensions in US-Core.
        race = _us_core_extension_text(
            patient.get("extension"),
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-race",
        )
        ethnicity = _us_core_extension_text(
            patient.get("extension"),
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-ethnicity",
        )

        summary = {
            "id": patient.get("id"),
            "given_name": names["given"],
            "family_name": names["family"],
            "display_name": names["text"]
            or " ".join(filter(None, [names["given"], names["family"]])),
            "dob": patient.get("birthDate"),
            "gender": patient.get("gender"),
            "race": race,
            "ethnicity": ethnicity,
        }
        return _ok(
            summary,
            source_record_id=f"openemr/Patient/{patient.get('id')}",
            notes=notes,
        )

    return await _safe_call("get_patient_summary", _impl())


def _us_core_extension_text(extensions, url: str) -> str | None:
    if not isinstance(extensions, list):
        return None
    for ext in extensions:
        if not isinstance(ext, dict) or ext.get("url") != url:
            continue
        for inner in ext.get("extension") or []:
            if isinstance(inner, dict) and inner.get("url") == "text":
                return inner.get("valueString")
    return None


# ---------------------------------------------------------------------------
# Tool: get_medications
# ---------------------------------------------------------------------------

async def get_medications(patient_identifier: str) -> dict[str, Any]:
    """Return the medication list for a patient via FHIR MedicationRequest.

    AUDIT.md s4.3: incomplete medication lists are a safety risk. We surface
    that ambiguity in `notes` when the list is empty.
    """
    async def _impl():
        client = get_openemr_client()
        path = f"/apis/{client.site}/fhir/MedicationRequest"
        params = {"patient": patient_identifier}
        bundle = await client.request_json("GET", path, params=params)
        resources = _bundle_resources(bundle)

        meds = []
        for r in resources:
            meds.append(
                {
                    "id": r.get("id"),
                    "drug": _medication_display(r),
                    "dosage": _dosage_display(r),
                    "status": r.get("status"),
                    "intent": r.get("intent"),
                    "authored_on": r.get("authoredOn"),
                }
            )

        notes: list[str] = []
        if not meds:
            notes.append(
                "Medication list is empty in OpenEMR. This may mean (a) the patient takes no medications, "
                "(b) medications are documented elsewhere (other providers, OTC), or (c) reconciliation is incomplete."
            )

        return _ok(
            meds,
            source_record_id=f"openemr/MedicationRequest?patient={patient_identifier}",
            notes=notes,
        )

    return await _safe_call("get_medications", _impl())


# ---------------------------------------------------------------------------
# Tool: get_labs
# ---------------------------------------------------------------------------

async def get_labs(patient_identifier: str, *, max_results: int = 25) -> dict[str, Any]:
    """Return recent lab Observations for a patient via FHIR Observation."""
    async def _impl():
        client = get_openemr_client()
        path = f"/apis/{client.site}/fhir/Observation"
        params = {
            "patient": patient_identifier,
            "category": "laboratory",
            "_count": str(max_results),
            "_sort": "-date",
        }
        bundle = await client.request_json("GET", path, params=params)
        resources = _bundle_resources(bundle)[:max_results]

        labs = []
        for r in resources:
            code = _coding_display(r.get("code"))
            labs.append(
                {
                    "id": r.get("id"),
                    "name": code,
                    "value": _format_observation_value(r),
                    "issued": r.get("issued") or r.get("effectiveDateTime"),
                    "status": r.get("status"),
                    "interpretation": _coding_display(_first_or_none(r.get("interpretation"))),
                    "reference_range": _format_reference_range(r.get("referenceRange")),
                }
            )

        notes: list[str] = []
        if not labs:
            notes.append(
                "No lab observations returned. This may mean the patient has no labs in OpenEMR, "
                "or labs are routed via an external system not surfaced through FHIR."
            )

        return _ok(
            labs,
            source_record_id=f"openemr/Observation?patient={patient_identifier}",
            notes=notes,
        )

    return await _safe_call("get_labs", _impl())


# ---------------------------------------------------------------------------
# Tool: get_allergies
# ---------------------------------------------------------------------------

async def get_allergies(patient_identifier: str) -> dict[str, Any]:
    """Return the allergy list for a patient via FHIR AllergyIntolerance.

    AUDIT.md s4.2 (highest-risk data quality finding): an empty allergy list
    is clinically ambiguous. Notes block forces the agent to surface this
    ambiguity rather than paraphrase as 'no known allergies.'
    """
    async def _impl():
        client = get_openemr_client()
        path = f"/apis/{client.site}/fhir/AllergyIntolerance"
        params = {"patient": patient_identifier}
        bundle = await client.request_json("GET", path, params=params)
        resources = _bundle_resources(bundle)

        allergies = []
        for r in resources:
            reactions = []
            for rx in r.get("reaction") or []:
                if not isinstance(rx, dict):
                    continue
                manifestations = [
                    _coding_display(m) for m in rx.get("manifestation") or [] if isinstance(m, dict)
                ]
                manifestations = [m for m in manifestations if m]
                if manifestations or rx.get("severity"):
                    reactions.append(
                        {
                            "manifestation": manifestations,
                            "severity": rx.get("severity"),
                        }
                    )

            substance = _coding_display(r.get("code"))
            if not substance:
                # Fall back to the FHIR narrative text. OpenEMR puts the human-
                # readable substance label here when no coded value is attached.
                substance = _narrative_text(r)
            allergies.append(
                {
                    "id": r.get("id"),
                    "substance": substance,
                    "category": r.get("category"),
                    "criticality": r.get("criticality"),
                    "clinical_status": _coding_display(r.get("clinicalStatus")),
                    "verification_status": _coding_display(r.get("verificationStatus")),
                    "reactions": reactions,
                    "recorded_date": r.get("recordedDate"),
                }
            )

        notes: list[str] = []
        if not allergies:
            # AUDIT.md s4.2 — agent must surface this ambiguity, not collapse it.
            notes.append(
                "ALLERGY LIST IS EMPTY. This is clinically ambiguous: it may mean (a) the patient "
                "has been assessed and has no known drug allergies, OR (b) allergies have not been "
                "documented. The agent must NOT state 'no known allergies' - surface this gap to the physician."
            )

        return _ok(
            allergies,
            source_record_id=f"openemr/AllergyIntolerance?patient={patient_identifier}",
            notes=notes,
        )

    return await _safe_call("get_allergies", _impl())


# ---------------------------------------------------------------------------
# Tool: get_encounters
# ---------------------------------------------------------------------------

async def get_encounters(
    patient_identifier: str,
    *,
    max_results: int = 5,
) -> dict[str, Any]:
    """Return the most recent N encounters for a patient via FHIR Encounter."""
    async def _impl():
        client = get_openemr_client()
        path = f"/apis/{client.site}/fhir/Encounter"
        params = {
            "patient": patient_identifier,
            "_count": str(max_results * 2),
            "_sort": "-date",
        }
        bundle = await client.request_json("GET", path, params=params)
        resources = _bundle_resources(bundle)

        # Sort newest-first by period.start; some OpenEMR builds ignore _sort.
        def _date_key(r: dict[str, Any]) -> str:
            period = r.get("period") or {}
            return str(period.get("start") or r.get("date") or "")

        sorted_resources = sorted(resources, key=_date_key, reverse=True)[:max_results]

        encounters = []
        for r in sorted_resources:
            period = r.get("period") or {}
            type_label = None
            etypes = r.get("type")
            if isinstance(etypes, list) and etypes:
                type_label = _coding_display(etypes[0])

            reasons = []
            for rc in r.get("reasonCode") or []:
                d = _coding_display(rc)
                if d:
                    reasons.append(d)

            encounters.append(
                {
                    "id": r.get("id"),
                    "start": period.get("start"),
                    "end": period.get("end"),
                    "status": r.get("status"),
                    "type": type_label,
                    "class": (r.get("class") or {}).get("display") or (r.get("class") or {}).get("code"),
                    "reasons": reasons,
                }
            )

        notes: list[str] = []
        if not encounters:
            notes.append(
                "No encounters returned. Patient may be new, or encounter history not migrated."
            )

        return _ok(
            encounters,
            source_record_id=f"openemr/Encounter?patient={patient_identifier}",
            notes=notes,
        )

    return await _safe_call("get_encounters", _impl())


# ---------------------------------------------------------------------------
# Tool: check_drug_interactions (OpenFDA, unchanged)
# ---------------------------------------------------------------------------

_OPENFDA_CACHE: dict[tuple[str, ...], dict[str, Any]] = {}
OPENFDA_BASE = "https://api.fda.gov/drug/label.json"
OPENFDA_TIMEOUT_SECONDS = 4.0


async def check_drug_interactions(drug_names: list[str]) -> dict[str, Any]:
    """Look up interaction warnings for a list of drug names.

    External API (api.fda.gov). Drug names only - no PHI.
    Failure mode required by UC-3: if OpenFDA is unavailable, the tool MUST
    return ok=False so the agent refuses with "I could not verify interactions"
    rather than implying safety.
    """
    import httpx  # local import keeps openemr_client decoupled

    if not drug_names:
        return _ok([], source_record_id="openfda/none", notes=["No drugs supplied; nothing to check."])

    normalized = tuple(sorted({d.strip().lower() for d in drug_names if d and d.strip()}))
    if not normalized:
        return _ok([], source_record_id="openfda/none", notes=["No drugs supplied; nothing to check."])

    cached = _OPENFDA_CACHE.get(normalized)
    if cached is not None:
        return cached

    async def _impl():
        warnings_per_drug: list[dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=OPENFDA_TIMEOUT_SECONDS) as http:
            for drug in normalized:
                params = {"search": f'openfda.generic_name:"{drug}"', "limit": "1"}
                try:
                    resp = await http.get(OPENFDA_BASE, params=params)
                except httpx.HTTPError:
                    return _fail(
                        "unavailable",
                        "OpenFDA API unreachable. Drug interactions could not be verified.",
                    )
                if resp.status_code == 404:
                    warnings_per_drug.append({"drug": drug, "warnings": [], "found": False})
                    continue
                if resp.status_code >= 500:
                    return _fail(
                        "unavailable",
                        f"OpenFDA returned {resp.status_code}. Drug interactions could not be verified.",
                    )
                if resp.status_code != 200:
                    warnings_per_drug.append({"drug": drug, "warnings": [], "found": False})
                    continue

                payload = resp.json()
                results = payload.get("results") or []
                first = results[0] if results else {}
                warnings = (
                    (first.get("drug_interactions") or [])
                    + (first.get("warnings") or [])
                    + (first.get("contraindications") or [])
                )
                warnings_per_drug.append(
                    {
                        "drug": drug,
                        "warnings": [w[:500] for w in warnings if isinstance(w, str)][:5],
                        "found": bool(results),
                    }
                )

        result = _ok(
            warnings_per_drug,
            source_record_id=f"openfda/drugs/{','.join(normalized)}",
            notes=[
                "OpenFDA drug interaction data is not exhaustive. "
                "It does not replace a formal interaction-checker for clinical decisions."
            ],
        )
        _OPENFDA_CACHE[normalized] = result
        return result

    return await _safe_call("check_drug_interactions", _impl())


# ---------------------------------------------------------------------------
# Public registry
# ---------------------------------------------------------------------------

TOOL_REGISTRY = {
    "get_patient_summary": get_patient_summary,
    "get_medications": get_medications,
    "get_labs": get_labs,
    "get_allergies": get_allergies,
    "get_encounters": get_encounters,
    "check_drug_interactions": check_drug_interactions,
}
