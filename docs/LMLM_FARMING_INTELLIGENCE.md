# LMLM Farming Intelligence

This change adds an isolated, opt-in agricultural intelligence package under
`backend/lmlm_farming`. It does not replace the existing Flask or FastAPI
applications and does not alter existing model artifacts.

## Capabilities

- Explainable crop-suitability screening using soil N/P/K, soil pH, and seasonal rainfall.
- A versioned FastAPI router for crop recommendations.
- Optional LMLM advisory generation through a local Ollama-compatible
  `/api/chat` endpoint.
- Deterministic baseline behavior when the local model is not requested or is
  unavailable.
- Unit tests for ranking, score bounds, and invalid measurements.

## Mount the router

From the `backend` directory, import and mount the router in the FastAPI
application after creating `app`:

```python
from lmlm_farming.router import router as lmlm_farming_router

app.include_router(lmlm_farming_router)
```

The router is deliberately not auto-mounted: this keeps the feature opt-in and
avoids changing the behavior of existing application entry points.

## Local model configuration

Set these variables in the backend process environment:

- `LMLM_BASE_URL`: local Ollama-compatible endpoint; defaults to
  `http://127.0.0.1:11434`.
- `LMLM_MODEL`: local model name; defaults to `lmlm`.

The model is contacted only when a request sets `include_advisory: true`.
No hosted inference provider is configured by this package.

## Example request

```http
POST /api/v1/farming/intelligence/crop-recommendations
Content-Type: application/json
```

```json
{
  "nitrogen": 90,
  "phosphorus": 40,
  "potassium": 40,
  "soil_ph": 6.2,
  "seasonal_rainfall_mm": 800,
  "region": "Lagos, Nigeria",
  "limit": 5,
  "include_advisory": false
}
```

## Validation and limitations

The included crop profiles are broad screening ranges, not locally calibrated
agronomic models. The score is a transparent heuristic, not a probability,
yield estimate, fertilizer prescription, or guarantee of crop performance.
Nutrient values are assumed to be mg/kg; use a consistent laboratory method.
Before production use, validate crop profiles against Nigerian agroecological
zones, local cultivars, planting dates, soil-test conventions, and extension
service guidance.

Run tests from the repository root:

```bash
cd backend
python -m pytest tests/test_lmlm_farming.py
```
