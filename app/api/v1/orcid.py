"""ORCID identifier validation and public researcher metadata lookup endpoint."""

from fastapi import APIRouter, Depends

from app.adapters.orcid import OrcidLookupAdapter
from app.api.deps import get_current_user, get_orcid_client
from app.models.user import User
from app.schemas.orcid import OrcidLookupResponse
from app.services import orcid_service

router = APIRouter(prefix="/orcid", tags=["ORCID"])


@router.get(
    "/{orcid}",
    response_model=OrcidLookupResponse,
    summary="Validate an ORCID iD and look up public researcher metadata",
)
def lookup_orcid(
    orcid: str,
    _current_user: User = Depends(get_current_user),
    orcid_client: OrcidLookupAdapter = Depends(get_orcid_client),
) -> OrcidLookupResponse:
    """Validate ISO 7064 checksum locally and optionally enrich metadata from the ORCID Public API."""
    return orcid_service.lookup_orcid_profile(
        orcid=orcid,
        orcid_client=orcid_client,
    )
