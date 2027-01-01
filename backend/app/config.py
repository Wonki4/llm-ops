from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://llmproxy:dbpassword9090@localhost:5432/litellm"
    litellm_database_url: str = ""

    litellm_base_url: str = "http://localhost:4000"
    # Set from the same environment as LiteLLM general_settings when it is file-based.
    litellm_token_rate_limit_type: Literal["input", "output", "total"] | None = None
    litellm_admin_api_key: str = "sk-1234"

    keycloak_base_url: str = "http://localhost:8082"
    keycloak_internal_url: str = ""
    keycloak_realm: str = "litellm"
    keycloak_client_id: str = "litellm-portal"
    keycloak_client_secret: str = "change-me-in-keycloak"
    keycloak_redirect_uri: str = "http://localhost:8002/api/auth/callback"
    keycloak_idp_hint: str = ""
    keycloak_ssl_verify: str = ""

    jwt_audience: str = "litellm-portal"
    super_user_role: str = "super_user"
    admin_groups: list[str] = []

    session_secret_key: str = "change-me-in-production-must-be-32-bytes"
    encryption_key: str = ""  # Fernet key for at-rest secrets; derived from session_secret_key if empty
    session_cookie_name: str = "litellm_session"
    session_cookie_secure: bool = False
    session_cookie_domain: str = ""
    session_cookie_samesite: str = "lax"
    session_max_age: int = 86400 * 14

    # How often the worker re-evaluates time-of-day cost rules. The loop aligns
    # each pass to a wall-clock multiple of this interval, so with the 300s
    # default a pass lands on every :00/:05/.../:55. Rules are hour-granular
    # (transitions at HH:00, always a 5-min boundary), so an on-the-hour change
    # is applied within seconds of HH:00 — not up to a full interval late.
    cost_schedule_interval_seconds: int = 300

    # Wall-clock timezone that time-of-day cost rules are authored in. Rules store
    # local days/hours; the worker converts `now` into this zone before matching,
    # so what an admin picks is exactly what's stored and displayed (no UTC round
    # trip). IANA name, e.g. "Asia/Seoul" (KST), "UTC", "America/New_York".
    schedule_timezone: str = "Asia/Seoul"

    frontend_url: str = "http://localhost:3002"

    external_api_key: str = ""

    # ── Inference gateway Keycloak SSO ──────────────────────────
    # Web apps forward a user's Keycloak access token to the gateway, which
    # asks /api/external/token-auth to swap it for that user's SSO key.
    gateway_sso_enabled: bool = False
    gateway_token_audience: str = "litellm-gateway"  # `aud` the forwarded token must carry
    gateway_allowed_azp: list[str] = []  # token-exchange clients (<app>-gw) allowed; required when enabled

    # ── Portal admin MCP (/mcp) ─────────────────────────────────
    # Super users connect Claude Code through Keycloak OAuth. The Keycloak
    # client is the operator's choice; tokens issued to it (`azp`) are only
    # accepted by the MCP, never by the portal REST API.
    mcp_enabled: bool = False
    mcp_client_id: str = "portal-mcp"  # `azp` of MCP tokens; must differ from keycloak_client_id
    mcp_token_audience: str = "portal-mcp"  # `aud` MCP tokens must carry
    mcp_public_url: str = ""  # externally reachable MCP URL ending in /mcp; required when enabled

    # Pin each portal user id (사번) to the Keycloak account (`sub`) first seen
    # for it, so a reused or re-mapped username cannot inherit another person's
    # role, keys and grants. off: ignore; record: store the sub and log
    # mismatches; enforce: also reject mismatches and tokens without `sub`.
    keycloak_sub_pinning: Literal["off", "record", "enforce"] = "record"

    # Model deployment / Kubernetes
    kubeconfig_path: str = ""  # mounted kubeconfig file path; empty disables K8s features
    k8s_default_namespace: str = "default"
    # Prometheus for deployments targeting the portal cluster (cluster_id IS NULL).
    # The UI's default registered cluster is a separate, ID-addressed destination.
    prometheus_url: str = ""
    prometheus_shared: bool = False
    prometheus_cluster_label: str = ""
    prometheus_cluster_value: str = ""
    prometheus_namespace_label: str = ""  # empty: namespace
    prometheus_pod_label: str = ""  # empty: pod
    prometheus_bearer_token: SecretStr = SecretStr("")
    # GPU profile node scan (LIST nodes + LIST pods in all namespaces); grows with cluster size.
    # Keep below the ingress read timeout (commonly 60s).
    gpu_node_scan_timeout: float = 30.0

    # Python image (aiohttp and transformers) used by the portal runner for performance benchmarks when the
    # target isn't a portal-managed serving deployment (which reuses its own image).
    vllm_bench_image: str = "vllm/vllm-openai:latest"
    benchmark_accuracy_image: str = "llmops-benchmark:portal-v1"

    # llm-d stack (ArgoCD-deployed). Air-gap: internal chart repo + image registry.
    # Isolation: every Application is scoped to a dedicated AppProject so it can
    # never affect other projects' apps.
    # NOTE on llmd_chart_*, llmd_epp_image_* and llmd_sidecar_image_*: migration
    # 073 reads these (from the environment, with its own copy of the defaults)
    # only to seed the first llmd_releases rows. Later versions are managed in the
    # admin llm-d page's Releases tab. Remaining runtime readers, as fallbacks for
    # rows that carry no release: llmd_chart_* and llmd_epp_image_* in
    # app/services/llmd_stacks.py (chart_source/epp_image) and app/api/llmd.py
    # (chart-defaults, default values). llmd_sidecar_image_* has no runtime
    # reader; only migrations 073/074 use it.
    # llm-d-router "standalone" chart = the EPP router (Envoy sidecar + cache-aware
    # scorers), using the router.* values schema. Air-gap: mirror the chart + EPP
    # image to an internal registry and override these. The repoURL's oci:// scheme
    # is stripped for ArgoCD 3.x by build_argo_application.
    llmd_chart_repo: str = "oci://ghcr.io/llm-d/charts"
    llmd_chart_name: str = "llm-d-router-standalone"
    llmd_chart_version: str = "v0.9.0"
    llmd_image_registry: str = "registry.k8s.io"
    # llm-d router EPP image — GIE EPP extended with llm-d's routing intelligence.
    # Lives on ghcr.io (NOT the GIE registry.k8s.io). Air-gap: mirror + override all three.
    llmd_epp_image_registry: str = "ghcr.io"
    llmd_epp_image_repository: str = "llm-d/llm-d-router-endpoint-picker"
    llmd_epp_image_tag: str = "v0.9.0"
    # llm-d routing sidecar for P/D decode pods (guide pins `main`; air-gapped
    # clusters point the registry at their mirror).
    llmd_sidecar_image_registry: str = "ghcr.io"
    llmd_sidecar_image_repository: str = "llm-d/llm-d-router-disagg-sidecar"
    llmd_sidecar_image_tag: str = "main"
    # llm-d router Ingress. The portal always creates one Ingress per stack and
    # manages its lifecycle directly (not via ArgoCD). Air-gap/ops override
    # these globally; there are no per-stack ingress fields.
    llmd_ingress_class: str = ""  # APP_LLMD_INGRESS_CLASS; empty -> cluster's default IngressClass
    # APP_LLMD_INGRESS_DOMAIN; host = "{argo_app_name}.{domain}". Enforced non-empty
    # via effective_ingress_domain so multi-stack hosts never collide.
    llmd_ingress_domain: str = "llm-d.local"
    llmd_ingress_path: str = "/"  # APP_LLMD_INGRESS_PATH; pathType Prefix
    argo_project: str = "llm-d"
    argocd_namespace: str = "argocd"  # ArgoCD control-plane ns for null-cluster stacks

    slack_webhook_url: str = ""
    cors_origins: list[str] = ["http://localhost:3002"]
    debug: bool = False

    model_config = {"env_prefix": "APP_", "env_file": ".env", "extra": "ignore"}

    @property
    def keycloak_issuer(self) -> str:
        return f"{self.keycloak_base_url}/realms/{self.keycloak_realm}"

    @property
    def effective_ingress_domain(self) -> str:
        """The llm-d ingress domain, enforced non-empty (blank -> default)."""
        return self.llmd_ingress_domain.strip() or "llm-d.local"

    @property
    def keycloak_internal_base(self) -> str:
        return self.keycloak_internal_url or self.keycloak_base_url

    @property
    def keycloak_internal_issuer(self) -> str:
        return f"{self.keycloak_internal_base}/realms/{self.keycloak_realm}"

    @property
    def effective_jwks_uri(self) -> str:
        return f"{self.keycloak_internal_issuer}/protocol/openid-connect/certs"

    @property
    def ssl_verify(self) -> str | bool:
        if not self.keycloak_ssl_verify:
            return True
        if self.keycloak_ssl_verify.lower() == "true":
            return True
        if self.keycloak_ssl_verify.lower() == "false":
            return False
        return self.keycloak_ssl_verify


settings = Settings()
