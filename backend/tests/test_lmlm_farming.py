import math

import pytest

from lmlm_farming.intelligence import FarmConditions, recommend_crops


def test_recommendations_are_ranked_and_explainable():
    conditions = FarmConditions(
        nitrogen=90,
        phosphorus=40,
        potassium=40,
        soil_ph=6.2,
        seasonal_rainfall_mm=800,
        region="Lagos, Nigeria",
    )

    results = recommend_crops(conditions, limit=4)

    assert len(results) == 4
    assert results == sorted(
        results, key=lambda item: (-item["suitability_score"], item["crop"])
    )
    assert all(0 <= item["suitability_score"] <= 100 for item in results)
    assert {"soil_ph", "rainfall", "nutrients"} == set(results[0]["score_factors"])


@pytest.mark.parametrize(
    "field,value",
    [
        ("nitrogen", math.nan),
        ("phosphorus", -1),
        ("potassium", 301),
        ("soil_ph", 14.1),
        ("seasonal_rainfall_mm", -0.1),
    ],
)
def test_invalid_conditions_are_rejected(field, value):
    values = {
        "nitrogen": 80,
        "phosphorus": 30,
        "potassium": 40,
        "soil_ph": 6.0,
        "seasonal_rainfall_mm": 700,
    }
    values[field] = value
    with pytest.raises(ValueError):
        recommend_crops(FarmConditions(**values))


def test_limit_must_be_in_supported_range():
    conditions = FarmConditions(80, 30, 40, 6.0, 700)
    with pytest.raises(ValueError):
        recommend_crops(conditions, limit=0)
