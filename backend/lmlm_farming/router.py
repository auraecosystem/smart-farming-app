"""FastAPI routes for explainable crop screening and optional local LMLM advice."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .client import LMLMClient
from .intelligence import FarmConditions, recommend_crops

router = APIRouter(prefix="/api/v1/farming/intelligence", tags=["farming-intelligence"])


class CropRecommendationRequest(BaseModel):
    nitrogen: float = Field(ge=0, le=300, description="Soil nitrogen, mg/kg")
    phosphorus: float = Field(ge=0, le=300, description="Soil phosphorus, mg/kg")
    potassium: float = Field(ge=0, le=300, description="Soil potassium, mg/kg")
    soil_ph: float = Field(ge=0, le=14)
    seasonal_rainfall_mm: float = Field(ge=0, le=5000)
    region: str | None = Field(default=None, max_length=120)
    limit: int = Field(default=5, ge=1, le=6)
    include_advisory: bool = Field(
        default=False,
        description="Request an advisory from the configured local LMLM endpoint.",
    )


@router.post("/crop-recommendations")
def crop_recommendations(payload: CropRecommendationRequest) -> dict[str, Any]:
    conditions = FarmConditions(
        nitrogen=payload.nitrogen,
        phosphorus=payload.phosphorus,
        potassium=payload.potassium,
        soil_ph=payload.soil_ph,
        seasonal_rainfall_mm=payload.seasonal_rainfall_mm,
        region=payload.region,
    )
    recommendations = recommend_crops(conditions, limit=payload.limit)
    advisory = None
    advisory_status = "not_requested"
    if payload.include_advisory:
        advisory = LMLMClient().agricultural_advisory(
            conditions={
                "nitrogen": conditions.nitrogen,
                "phosphorus": conditions.phosphorus,
                "potassium": conditions.potassium,
                "soil_ph": conditions.soil_ph,
                "seasonal_rainfall_mm": conditions.seasonal_rainfall_mm,
                "region": conditions.region,
            },
            recommendations=recommendations,
        )
        advisory_status = "available" if advisory else "local_model_unavailable"

    return {
        "engine": "lmlm-farming-baseline",
        "method": "explainable_heuristic_screening",
        "recommendations": recommendations,
        "advisory": advisory,
        "advisory_status": advisory_status,
        "disclaimer": (
            "Screening guidance only. Scores are not calibrated probabilities, "
            "yield forecasts, or fertilizer prescriptions. Validate with local "
            "soil tests, crop varieties, seasonal data, and agricultural extension advice."
        ),
    }
