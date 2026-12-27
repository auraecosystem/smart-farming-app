"""Deterministic crop-suitability baseline for the LMLM farming service.

The baseline is intentionally explainable and does not claim to replace
locally validated agronomic advice or trained, calibrated prediction models.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Any


@dataclass(frozen=True)
class FarmConditions:
    nitrogen: float
    phosphorus: float
    potassium: float
    soil_ph: float
    seasonal_rainfall_mm: float
    region: str | None = None

    def validate(self) -> None:
        values = {
            "nitrogen": self.nitrogen,
            "phosphorus": self.phosphorus,
            "potassium": self.potassium,
            "soil_ph": self.soil_ph,
            "seasonal_rainfall_mm": self.seasonal_rainfall_mm,
        }
        for name, value in values.items():
            if not isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        for name in ("nitrogen", "phosphorus", "potassium"):
            value = getattr(self, name)
            if not 0 <= value <= 300:
                raise ValueError(f"{name} must be between 0 and 300 mg/kg")
        if not 0 <= self.soil_ph <= 14:
            raise ValueError("soil_ph must be between 0 and 14")
        if not 0 <= self.seasonal_rainfall_mm <= 5000:
            raise ValueError("seasonal_rainfall_mm must be between 0 and 5000 mm")


@dataclass(frozen=True)
class CropProfile:
    name: str
    ph_min: float
    ph_max: float
    rainfall_min: float
    rainfall_max: float
    nitrogen_target: float
    phosphorus_target: float
    potassium_target: float
    notes: str


# Broad screening ranges only. Replace or calibrate with local extension-service
# guidance, cultivar, soil-test units, planting window, and production system.
CROP_PROFILES: tuple[CropProfile, ...] = (
    CropProfile("maize", 5.5, 7.0, 500, 1200, 90, 40, 40,
                "Confirm variety, planting window, and soil-test recommendations."),
    CropProfile("rice", 5.0, 6.5, 1000, 2000, 100, 35, 35,
                "Water availability and production system strongly affect suitability."),
    CropProfile("cassava", 5.0, 6.5, 500, 1500, 60, 30, 100,
                "Use healthy planting material and check drainage."),
    CropProfile("sorghum", 5.5, 7.5, 350, 800, 60, 30, 30,
                "A drought-tolerant option; cultivar and local rainfall remain important."),
    CropProfile("cowpea", 5.5, 7.0, 300, 700, 25, 35, 30,
                "Inoculation and pest management may materially affect performance."),
    CropProfile("tomato", 5.5, 7.0, 400, 800, 100, 45, 100,
                "Irrigation, disease pressure, and cultivar selection need local review."),
)


def _range_score(value: float, low: float, high: float) -> float:
    """Return 100 in-range, decreasing linearly outside the screening range."""
    if low <= value <= high:
        return 100.0
    distance = low - value if value < low else value - high
    scale = max((high - low) / 2.0, 1.0)
    return max(0.0, 100.0 * (1.0 - distance / scale))


def _nutrient_score(value: float, target: float) -> float:
    # A transparent distance heuristic, not a fertilizer prescription.
    return max(0.0, 100.0 - (abs(value - target) / max(target, 25.0)) * 50.0)


def _score(conditions: FarmConditions, crop: CropProfile) -> tuple[float, dict[str, float]]:
    ph = _range_score(conditions.soil_ph, crop.ph_min, crop.ph_max)
    rainfall = _range_score(
        conditions.seasonal_rainfall_mm, crop.rainfall_min, crop.rainfall_max
    )
    nutrients = (
        _nutrient_score(conditions.nitrogen, crop.nitrogen_target)
        + _nutrient_score(conditions.phosphorus, crop.phosphorus_target)
        + _nutrient_score(conditions.potassium, crop.potassium_target)
    ) / 3.0
    factors = {
        "soil_ph": round(ph, 1),
        "rainfall": round(rainfall, 1),
        "nutrients": round(nutrients, 1),
    }
    total = ph * 0.25 + rainfall * 0.30 + nutrients * 0.45
    return round(total, 1), factors


def recommend_crops(conditions: FarmConditions, limit: int = 5) -> list[dict[str, Any]]:
    """Rank crop screening profiles for the supplied farm conditions."""
    conditions.validate()
    if not 1 <= limit <= len(CROP_PROFILES):
        raise ValueError(f"limit must be between 1 and {len(CROP_PROFILES)}")

    ranked: list[dict[str, Any]] = []
    for crop in CROP_PROFILES:
        score, factors = _score(conditions, crop)
        ranked.append({
            "crop": crop.name,
            "suitability_score": score,
            "score_factors": factors,
            "screening_ranges": {
                "soil_ph": [crop.ph_min, crop.ph_max],
                "seasonal_rainfall_mm": [crop.rainfall_min, crop.rainfall_max],
            },
            "notes": crop.notes,
        })
    ranked.sort(key=lambda item: (-item["suitability_score"], item["crop"]))
    return ranked[:limit]
