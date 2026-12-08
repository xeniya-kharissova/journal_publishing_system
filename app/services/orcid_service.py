"""Business logic for ORCID validation and public profile metadata lookup."""

from app.adapters.orcid import OrcidLookupAdapter
from app.core.errors import UnprocessableEntityError
from app.core.orcid import normalize_orcid
from app.schemas.orcid import OrcidLookupResponse


def lookup_orcid_profile(
    *,
    orcid: str,
    orcid_client: OrcidLookupAdapter,
) -> OrcidLookupResponse:
    """Validate an ORCID iD with ISO 7064 Mod 11-2 checksum and resolve metadata via OrcidLookupAdapter."""
    try:
        canonical_orcid = normalize_orcid(orcid)
        profile = orcid_client.lookup_orcid(canonical_orcid)
    except ValueError as exc:
        raise UnprocessableEntityError(
            str(exc),
            code="invalid_orcid",
            details={"orcid": orcid},
        ) from exc

    return OrcidLookupResponse.model_validate(profile)
