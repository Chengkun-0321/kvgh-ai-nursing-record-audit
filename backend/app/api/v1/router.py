"""v1 API router。"""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    audit_schedule,
    auth,
    available_models,
    chatgpt_auth,
    client_errors,
    llm_configs,
    llm_providers,
    llm_system_prompts,
    patient_audits,
    raw_patients,
    wards,
)

# API 不需登入，院方護理系統可直接呼叫；登入只用來保護網頁畫面，由 /auth/* 與前端負責（ADR 0016）
api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(llm_configs.router)
api_router.include_router(llm_providers.router)
api_router.include_router(chatgpt_auth.router)
api_router.include_router(available_models.router)
api_router.include_router(llm_system_prompts.router)
api_router.include_router(wards.router)
api_router.include_router(raw_patients.router)
api_router.include_router(patient_audits.router)
api_router.include_router(audit_schedule.router)
api_router.include_router(client_errors.router)
