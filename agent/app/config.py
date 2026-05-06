"""Centralized configuration loaded from environment variables.

All callers should depend on `Settings` rather than reading os.environ directly,
so the migration from Langfuse Cloud to self-hosted (and from client_credentials
to authorization_code) is a single-file change.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Anthropic ---
    anthropic_api_key: str = Field(default="", description="Anthropic API key")
    anthropic_model: str = Field(
        default="claude-sonnet-4-5",
        description="Claude model ID. Sonnet 4.5 chosen for instruction-following + 200k context.",
    )

    # --- Langfuse ---
    langfuse_public_key: str = Field(default="")
    langfuse_secret_key: str = Field(default="")
    langfuse_host: str = Field(
        default="https://us.cloud.langfuse.com",
        description="Langfuse host. Cloud for Early Submission; switch to self-hosted before real PHI.",
    )
    langfuse_project_id: str = Field(
        default="",
        description=(
            "Langfuse project ID (found in the Langfuse dashboard URL: "
            "/project/<this-id>/traces). Used to build trace deep-links the "
            "chat UI shows after each turn. The SDK's built-in trace_url "
            "returns the legacy /trace/<id> path which Cloud now 500s on; "
            "we construct /project/<id>/traces/<trace-id> instead."
        ),
    )

    # --- OpenEMR ---
    openemr_base_url: str = Field(default="", description="OpenEMR base URL, no trailing slash")
    openemr_oauth_client_id: str = Field(default="")
    openemr_oauth_client_secret: str = Field(default="")
    openemr_site: str = Field(default="default", description="OpenEMR multi-tenant site name")
    openemr_oauth_scopes: str = Field(
        default=(
            "api:fhir "
            "system/Patient.read system/Encounter.read system/Observation.read "
            "system/AllergyIntolerance.read system/MedicationRequest.read"
        ),
    )
    openemr_fhir_cache_ttl_seconds: int = Field(
        default=60,
        description=(
            "TTL for the per-process FHIR GET response cache. UC-1 (morning "
            "chart prep) repeatedly hits the same patient's allergy / med / "
            "encounter endpoints; caching for ~60s collapses redundant calls "
            "without changing semantics. Set to 0 to disable in environments "
            "where stale-by-up-to-TTL is unacceptable."
        ),
    )

    # SMART Backend Services JWT auth.
    openemr_jwt_kid: str = Field(default="", description="kid in the registered JWKS")
    openemr_private_key_path: str = Field(
        default="",
        description="Path to the RSA private key (PEM) used to sign JWT assertions. "
        "Used in local development. In production, prefer OPENEMR_PRIVATE_KEY_PEM.",
    )
    openemr_private_key_pem: str = Field(
        default="",
        description="Inline PEM-encoded RSA private key. Takes precedence over "
        "OPENEMR_PRIVATE_KEY_PATH when set. Use this in Railway/production "
        "where mounting a private file is awkward. Newlines may use literal "
        "'\\n' which we will normalize.",
    )

    # --- Service ---
    port: int = Field(default=8000)
    log_level: str = Field(default="info")
    demo_patient_pids: str = Field(default="")

    # --- Week 2: extraction + RAG (all optional; absence yields graceful
    # degradation, not /readyz failure — see /readyz comments in main.py) ---
    openai_api_key: str = Field(
        default="",
        description="OpenAI key (used only for text-embedding-3-small in RAG). "
        "Empty disables dense retrieval; BM25 still works.",
    )
    cohere_api_key: str = Field(
        default="",
        description="Cohere key for Rerank v3. Empty falls back to RRF-only "
        "retrieval. Tonight ships RRF-only by design; Cohere lands Thursday.",
    )
    rag_corpus_path: str = Field(
        default="corpus",
        description="Filesystem path to the guideline corpus relative to the "
        "agent service working directory. Pre-baked indexes live under "
        "corpus/.index/.",
    )
    openemr_persist_endpoint: str = Field(
        default="",
        description="Override URL for the W2 persistence receiver "
        "(copilot_persist.php). When empty, defaults to "
        "${OPENEMR_BASE_URL}/interface/patient_file/summary/copilot_persist.php.",
    )

    # --- Embed auth (HMAC token minted by OpenEMR, verified by /chat) ---
    agent_shared_secret: str = Field(
        default="",
        description="Shared secret used to HMAC-sign embed tokens minted by OpenEMR. "
        "Must match AGENT_SHARED_SECRET set on the OpenEMR service. "
        "When empty, /chat fails closed for embedded clients.",
    )
    embed_token_max_age_seconds: int = Field(
        default=900,
        description="Max age of an embed token before /chat rejects it (default 15 min).",
    )
    allowed_embed_origins: str = Field(
        default="",
        description="Comma-separated list of OpenEMR origins allowed to embed the agent UI "
        "(used for CORS). Example: 'https://openemr-production-6c45.up.railway.app'.",
    )

    @property
    def allowed_embed_origin_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_embed_origins.split(",") if o.strip()]

    @property
    def embed_auth_enabled(self) -> bool:
        return bool(self.agent_shared_secret)

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def anthropic_enabled(self) -> bool:
        return bool(self.anthropic_api_key)

    # --- Week 2 derived flags ---

    @property
    def openai_embedding_enabled(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def cohere_enabled(self) -> bool:
        return bool(self.cohere_api_key)

    @property
    def openemr_enabled(self) -> bool:
        # SMART Backend Services flow: needs base URL, client_id, kid, and
        # either an inline PEM (production) or a readable private key path (dev).
        return bool(
            self.openemr_base_url
            and self.openemr_oauth_client_id
            and self.openemr_jwt_kid
            and (self.openemr_private_key_pem or self.openemr_private_key_path)
        )

    @property
    def demo_patient_pid_list(self) -> list[str]:
        return [p.strip() for p in self.demo_patient_pids.split(",") if p.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
