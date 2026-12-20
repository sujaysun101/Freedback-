"""FastAPI routes exposing the Freedback model to the product.

Mount with: app.include_router(model_router)
Auth and subscription checks stay in the existing product layer; add the
same dependency used by /api/translate before deploying this publicly.
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from services.freedback_model_client import (FreedbackModelClient, ModelBadOutput,
    ModelInputError, ModelTimeout, ModelUnavailable)

model_router = APIRouter(prefix="/api/model", tags=["freedback-model"])
class TranslateIn(BaseModel):
    feedback: str = Field(min_length=1, max_length=20000)
    project_context: str = ""
    source: str = ""

@model_router.get("/health")
def model_health():
    return FreedbackModelClient().health()

@model_router.post("/translate")
def model_translate(body: TranslateIn):
    try:
        return FreedbackModelClient().translate(body.feedback, body.project_context, body.source).to_dict()
    except ModelInputError as e: raise HTTPException(422, str(e))
    except ModelTimeout as e: raise HTTPException(504, str(e))
    except ModelUnavailable as e: raise HTTPException(503, str(e))
    except ModelBadOutput as e: raise HTTPException(502, str(e))
