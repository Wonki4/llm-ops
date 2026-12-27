"""How a portal deployment is registered in LiteLLM.

Two names are involved and they differ on purpose:

* ``litellm_name`` is what callers ask LiteLLM for (/model/new ``model_name``,
  the catalog row). It defaults to the deployment's ``model_name`` (the K8s
  name) and may be shared: LiteLLM load-balances deployments with one name.
* ``served_model_name`` is what LiteLLM must send to the server. vLLM answers
  only to ``--served-model-name`` or, without it, the full ``--model`` value,
  so it is read from the rendered launch line, not guessed from the path.
"""

import logging
from decimal import Decimal
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.services import pd_serving
from app.services.benchmark_serving import served_and_model_arg, serving_cli
from app.services.model_deployment_manifests import serving_api_key
from app.services.serving_engines import container_launch, render_engine_args

logger = logging.getLogger(__name__)

# LiteLLM's price fields and the names people see them under, in USD per 1M tokens.
PRICE_NAMES = {
    "input_cost_per_token": "input",
    "output_cost_per_token": "output",
    "cache_read_input_token_cost": "cache_read",
}
_MILLION = 1_000_000


def per_million(per_token: float | None) -> float | None:
    return None if per_token is None else round(per_token * _MILLION, 9)


def prices_per_million(prices: dict | None) -> dict | None:
    if not prices:
        return None
    return {short: per_million(prices.get(field)) for field, short in PRICE_NAMES.items()}


class PricesPerMillion(BaseModel):
    """What a deployment costs, in USD per 1M tokens. LiteLLM counts cached input as free when its price is
    missing, so all three are required."""

    model_config = ConfigDict(extra="forbid")
    input: float = Field(ge=0, allow_inf_nan=False)
    output: float = Field(ge=0, allow_inf_nan=False)
    cache_read: float = Field(ge=0, allow_inf_nan=False)

    def per_token(self) -> dict[str, float]:
        # Through Decimal, so 0.2 per 1M is stored as 2e-07 and not 2.0000000000000002e-07.
        return {field: float(Decimal(str(getattr(self, short))) / _MILLION) for field, short in PRICE_NAMES.items()}


def registration_state(dep) -> str:
    """``registered`` with an entry id, ``requested`` when asked for and not made yet, else ``none``."""
    if dep.litellm_model_id:
        return "registered"
    return "requested" if getattr(dep, "litellm_wanted", False) else "none"


async def remove_entry(litellm: LiteLLMClient, model_id: str) -> bool:
    """True when LiteLLM no longer has the entry: the delete succeeded, or it failed and the
    model list does not have the id (LiteLLM answers 400 for an id it does not have)."""
    try:
        await litellm.delete_model(model_id)
        return True
    except Exception as exc:
        delete_error = exc
    try:
        rows = await litellm.get_model_info()
    except Exception:
        logger.warning(
            "LiteLLM entry %s could not be removed and the model list cannot be read", model_id, exc_info=delete_error
        )
        return False
    if any((row.get("model_info") or {}).get("id") == model_id for row in rows):
        logger.warning("LiteLLM entry %s could not be removed", model_id, exc_info=delete_error)
        return False
    return True


async def keep_entry_values(litellm: LiteLLMClient, dep: CustomModelDeployment) -> None:
    """Save on the row what only its LiteLLM entry holds, before the entry is replaced or removed.

    Prices can be typed into LiteLLM, and its access groups are labels on the entry. ``registration`` gives
    both to the next entry. Raises when LiteLLM's list cannot be read; an entry that is gone changes nothing.
    """
    rows = await litellm.get_model_info()
    entry = next((row for row in rows if (row.get("model_info") or {}).get("id") == dep.litellm_model_id), None)
    if entry is None:
        return
    # Only litellm_params: in model_info LiteLLM also shows the prices of its own list, which are not set here.
    params = entry.get("litellm_params") or {}
    prices = {key: value for key, value in params.items() if "cost" in key and type(value) in (int, float)}
    if prices:
        dep.litellm_prices = prices
    dep.litellm_access_groups = entry["model_info"].get("access_groups") or None


def litellm_name(dep: CustomModelDeployment) -> str:
    return getattr(dep, "litellm_model_name", None) or dep.model_name


def served_model_name(dep: CustomModelDeployment) -> str:
    """The ``model`` the serving answers to. P/D: the decode pool's (it answers through the router)."""
    if pd_serving.is_pd(dep):
        command = None
        args = pd_serving.role_args(dep, pd_serving.role_view(dep, "decode"))
    else:
        command, args = container_launch(dep)
    served, _ = served_and_model_arg(serving_cli({"command": command, "args": args}))
    return served or dep.model_path


def _http_base(value: str) -> str:
    value = value.strip()
    if not value.lower().startswith(("http://", "https://")) or any(c.isspace() for c in value):
        raise ValueError("API base must be an absolute HTTP or HTTPS URL")
    if not urlsplit(value).netloc or "\\" in value:
        raise ValueError("API base must include a valid hostname")
    url = HttpUrl(value)
    if url.username or url.password or url.query is not None or url.fragment is not None:
        raise ValueError("API base must not contain credentials, a query or a fragment")
    return value.rstrip("/")


ApiBase = Annotated[str, AfterValidator(_http_base)]


def with_v1(base: str) -> str:
    base = base.rstrip("/")
    return base if urlsplit(base).path.endswith("/v1") else f"{base}/v1"


def ingress_api_base(dep: CustomModelDeployment) -> str:
    api_base = f"https://{dep.ingress_host}".rstrip("/")
    if dep.ingress_path and dep.ingress_path != "/":
        api_base = f"{api_base}{dep.ingress_path.rstrip('/')}"
    return api_base


def registration_fields(model_name: str, served_name: str, api_base: str) -> dict:
    return {"model_name": model_name, "litellm_model": f"hosted_vllm/{served_name}", "api_base": api_base}


def registration_preview(dep: CustomModelDeployment, api_base: str | None = None) -> dict:
    """The /model/new arguments. ``api_base`` overrides the ingress URL (P/D: the router's host)."""
    base = getattr(dep, "litellm_api_base", None) or with_v1(api_base or ingress_api_base(dep))
    return registration_fields(litellm_name(dep), served_model_name(dep), base)


def names_routed_to(
    dep: CustomModelDeployment, connections: list[dict], router_base: str | None = None
) -> list[str]:
    """The names in LiteLLM's list whose every connection leads to this deployment.

    ``router_base``: the address of its router, where it is registered. Unknown, the router has the host of the
    deployment, as the ones that the portal makes for a deployment do.
    """
    if router_base is None and pd_serving.is_pd(dep):
        router_base = f"https://{dep.ingress_host}"  # without the path
    intended = registration_preview(dep, router_base)
    here = (intended["api_base"].rstrip("/"), intended["litellm_model"])
    only_here: dict[str, bool] = {}
    for row in connections:
        params = row.get("litellm_params") or {}
        if name := row.get("model_name"):
            leads_here = ((params.get("api_base") or "").rstrip("/"), params.get("model")) == here
            only_here[name] = only_here.get(name, True) and leads_here
    return sorted(name for name, only in only_here.items() if only)


def registration(dep: CustomModelDeployment, api_base: str | None = None) -> dict:
    """The /model/new arguments with the key the serving asks for, whether the row sets
    ``--api-key`` in its structured args, in its free-text args or through the environment."""
    auth_source = pd_serving.role_view(dep, "decode").pool if pd_serving.is_pd(dep) else dep
    flags = [*render_engine_args(getattr(auth_source, "engine_args", None)), *(auth_source.vllm_extra_args or [])]
    payload = {**registration_preview(dep, api_base), "api_key": serving_api_key(flags, auth_source.env)}
    if prices := registration_prices(dep):
        payload["extra_params"] = prices  # litellm_params: LiteLLM 1.102 drops prices from a model_info it is sent
    if groups := getattr(dep, "litellm_access_groups", None):
        payload["model_info"] = {"access_groups": groups}
    return payload


def registration_prices(dep: CustomModelDeployment) -> dict | None:
    """The deployment's own USD-per-token prices, None when it has none."""
    saved = getattr(dep, "litellm_prices", None) or {}
    return {key: value for key, value in saved.items() if value is not None} or None
