from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Process liveness. Dependency readiness (DB/Redis) is a separate later endpoint."""
    return HealthResponse(status="ok")
