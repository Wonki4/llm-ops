import os
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api import model_demand as api
from app.api.benchmarks import _serving_snapshot
from app.db.models.custom_benchmark_run import CustomBenchmarkRun
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_user import GlobalRole
from app.services import deployment_capacity as dc
from app.services import model_demand as service
from app.services.benchmark_credentials import public_snapshot
from app.services.capacity_identity import deployment_identity
from app.services.litellm_registration import names_routed_to, registration_preview
from app.services.model_demand import (
    Consumer,
    DemandScope,
    Forecast,
    counted_tpm,
    forecasts,
    observed,
    scope_key,
    split_capacity,
)

ADMIN = SimpleNamespace(user_id="ops", litellm_user_id=None, global_role=GlobalRole.SUPER_USER)
USER = SimpleNamespace(user_id="u1", litellm_user_id=None, global_role=GlobalRole.USER)
TEAM = {"scope": "team", "subject": "A", "model": "shared/model"}


def forecast(**changes):
    fields = dict(
        **TEAM,
        period_start="2026-01-01",
        period_end="2026-12-31",
        mode="per_request",
        rpm=6,
        input_tokens=100_000,
        output_tokens=1_000,
    )
    return Forecast(**(fields | changes))


def test_forecast_period_and_units():
    per_request = forecast()
    assert per_request.rates() == {"rpm": 6, "input_tpm": 600_000, "output_tpm": 6_000}
    assert forecast(mode="per_minute").rates() == {"rpm": 6, "input_tpm": 100_000, "output_tpm": 1000}
    assert scope_key(per_request) != scope_key(forecast(model="other"))
    with pytest.raises(ValidationError):
        forecast(period_end="2024-01-02")
    with pytest.raises(ValidationError):
        forecast(rpm=0)


def test_shared_capacity_reserve_and_accounting():
    rates = dict(rpm=10, input_tpm=500, output_tpm=200)
    demand = dict(rpm=8, input_tpm=100, output_tpm=200)
    result = split_capacity(rates, [demand, demand], 20)
    assert result["limiting_dimension"] == "output_tpm"
    assert result["recommendations"] == [dict(rpm=3, input_tpm=40, output_tpm=80)] * 2
    assert [counted_tpm(demand, k) for k in ("input", "output", "total", None)] == [100, 200, 300, None]


async def test_permissions_and_overlapping_consumers():
    with pytest.raises(HTTPException, match="private"):
        await api.authorize(DemandScope(scope="user", subject="other", model="a"), USER, None)
    with pytest.raises(HTTPException, match="Overlapping"):
        await api.disjoint_consumers(
            [Consumer(**TEAM), Consumer(scope="user", subject="u1", model=TEAM["model"])], None
        )
    await api.disjoint_consumers(
        [Consumer(**TEAM), Consumer(scope="personal", subject="u1", model=TEAM["model"])], None
    )
    with pytest.raises(ValidationError, match="Duplicate"):
        api.Simulation(run_id=uuid4(), deployment_id=uuid4(), consumers=[Consumer(**TEAM), Consumer(**TEAM)])


def _capacity_case(**fields):
    """A serving as measured by a benchmark of its own, and the proxy's current connections."""
    dep = CustomModelDeployment(**{
        **dict(
            id=uuid4(), cluster_id=uuid4(), namespace="ns", model_name="a", model_path="/models/a", engine="vllm",
            image="A", engine_args={}, env={}, replicas=1, ready_replicas=1, status="Ready", serving_mode="aggregated",
            gpu_count=1, gpu_resource_key="nvidia.com/gpu", ingress_host="server", ingress_path="/",
        ),
        **fields,
    })
    result = {
        "scope": "deployment",
        "confirmed": True,
        "best": {"slo_rates": {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}},
    }
    run = CustomBenchmarkRun(
        id=uuid4(), cluster_id=dep.cluster_id, deployment_id=dep.id, k8s_namespace="ns", ephemeral=True,
        serving_snapshot=public_snapshot(_serving_snapshot(dep)), result={"capacity_search": result},
        params={"_capacity_identity": deployment_identity(dep)},
    )

    def row(name, base):
        return {"model_name": name, "litellm_params": {"api_base": base, "model": "hosted_vllm//models/a"}}

    rows = [
        row("a", "https://server/v1"),
        row("b", "https://server/v1/"),
        row("mixed", "https://server/v1"),
        row("mixed", "https://other/v1"),
    ]
    return dep, dc.Measurement(run), result, rows


def test_capacity_evidence_adds_only_the_alias_condition():
    dep, measurement, result, rows = _capacity_case()
    entry, reason = api.capacity_evidence(measurement, dep, rows)
    assert reason is None and entry["aliases"] == ["a", "b"]
    assert (entry["id"], entry["deployment_id"]) == (measurement.run.id, dep.id)
    assert api.capacity_evidence(measurement, dep, [rows[2], rows[3]]) == (None, "alias_shared")
    assert api.capacity_evidence(measurement, dep, []) == (None, "alias_shared")
    # A search through an endpoint that no validation attempt owns may have measured other servings too.
    result["scope"] = "endpoint"
    assert api.capacity_evidence(measurement, dep, rows) == (None, "unconfirmed")


def test_a_name_belongs_to_a_deployment_only_with_all_its_connections():
    dep, _, _, rows = _capacity_case()
    here = rows[0]["litellm_params"]
    nameless = {"model_name": None, "litellm_params": here}
    elsewhere = {"model_name": "c", "litellm_params": {**here, "api_base": "https://other/v1"}}
    other_model = {"model_name": "d", "litellm_params": {**here, "model": "hosted_vllm/b"}}
    assert names_routed_to(dep, [*rows, elsewhere, other_model, nameless, {"model_name": "e"}]) == ["a", "b"]
    assert names_routed_to(dep, []) == []


def test_a_name_leads_to_a_deployment_at_the_address_of_its_router():
    dep, _, _, rows = _capacity_case()
    at_router = {"model_name": "r", "litellm_params": {**rows[0]["litellm_params"], "api_base": "https://router/v1"}}
    assert names_routed_to(dep, [*rows, at_router], "https://router") == ["r"]


async def test_simulation_never_writes_and_unknown_tpm_stays_unknown(monkeypatch):
    rates, chosen = forecast().rates(), uuid4()
    baseline = {"aliases": [TEAM["model"], "b"], "rates": rates}
    monkeypatch.setattr(api, "capacities", AsyncMock(return_value=([baseline], None)))
    monkeypatch.setattr(api, "forecasts", AsyncMock(return_value=[{"rates": rates}]))
    monkeypatch.setattr(api, "token_accounting", AsyncMock(return_value=None))
    monkeypatch.setattr(api, "live_limits", AsyncMock(return_value={"rpm": 1, "tpm": 2}))
    proxy = AsyncMock()
    result = await api.simulate(
        api.Simulation(
            run_id=uuid4(), deployment_id=chosen, consumers=[Consumer(**TEAM), Consumer(**(TEAM | {"model": "b"}))]
        ),
        ADMIN,
        AsyncMock(),
        AsyncMock(),
        proxy,
    )
    assert result["available"]["rpm"] == pytest.approx(4.8)
    assert [c["recommended"]["rpm"] for c in result["consumers"]] == [2, 2]
    assert result["consumers"][0]["counted_tpm"] is None and result["basis"] == "scenario"
    proxy.update_team.assert_not_called()
    proxy.update_key.assert_not_called()


async def test_scoped_save_merges_effective_maps_and_rechecks_live_value(monkeypatch):
    row = {
        "team_id": "A",
        "metadata": {},
        "inherited": {"model_rpm_limit": {"shared/model": 10, "other": 12}, "model_tpm_limit": {"other": 100}},
    }
    monkeypatch.setattr(api, "key_record", AsyncMock(return_value=row))
    target = api.ModelLimitPatch(
        scope="key", subject="hash", model="shared/model", rpm=4, tpm=120, expected_rpm=10, expected_tpm=None
    )
    proxy = AsyncMock()
    with pytest.raises(HTTPException, match="inherits"):
        await api.save_model_limits(target, ADMIN, AsyncMock(), None, proxy)
    proxy.update_key.assert_not_called()
    row["metadata"] = row["inherited"]
    row["inherited"] = {}
    await api.save_model_limits(target, ADMIN, AsyncMock(), None, proxy)
    proxy.update_key.assert_awaited_once_with(
        "hash", model_rpm_limit={"shared/model": 4, "other": 12}, model_tpm_limit={"shared/model": 120, "other": 100}
    )
    target.expected_rpm = 9
    with pytest.raises(HTTPException, match="changed"):
        await api.save_model_limits(target, ADMIN, AsyncMock(), None, proxy)
    for scope in ("user", "personal"):
        target.scope = scope
        with pytest.raises(HTTPException, match="per-model"):
            await api.save_model_limits(target, ADMIN, AsyncMock(), None, proxy)


@pytest.fixture
async def postgres():
    url = os.environ.get("MODEL_DEMAND_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MODEL_DEMAND_TEST_DATABASE_URL to exercise PostgreSQL aggregation and storage")
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        async with AsyncSession(bind=conn) as db:
            await db.execute(
                text("""CREATE TEMP TABLE "LiteLLM_SpendLogs"(
                "startTime" timestamp, "user" text, team_id text, api_key text,
                model_group text, prompt_tokens integer, completion_tokens integer,status text)""")
            )
            await db.execute(
                text("""CREATE TEMP TABLE custom_portal_settings(
                key varchar(128) PRIMARY KEY,value text,updated_at timestamptz DEFAULT now(),updated_by text)""")
            )
            try:
                yield db
            finally:
                await db.rollback()
    await engine.dispose()


async def test_observed_request_minutes_and_forecasts_in_postgres(postgres):
    db = postgres
    await db.execute(
        text("""INSERT INTO "LiteLLM_SpendLogs" VALUES
      ('2026-06-01 10:10:01','u1','A','k','shared/model',100,1,'success'),
      ('2026-06-01 10:10:59','u2','A','k2','shared/model',200,2,'failure'),
      ('2026-06-01 10:16:00','u1','A','k','shared/model',0,0,'success'),
      ('2026-06-01 10:15:00','u1','A','k','',8,4,'success'),
      ('2026-06-01 10:10:05','u1','','p','shared/model',999,99,'success'),
      ('2026-06-02 00:00:01','u1','A','k','shared/model',999,99,'success')""")
    )
    target = DemandScope(**TEAM)
    now = datetime(2026, 6, 2, tzinfo=UTC)
    actual = await observed(db, target, 7, now)
    assert actual["peak"] == {"rpm": 2, "input_tpm": 300, "output_tpm": 3}
    assert actual["p95"] == actual["peak"]
    assert actual["active_minutes"] == 2 and actual["errors"] == 1 and actual["unassigned"] == 1
    assert actual["first_seen"] == datetime(2026, 6, 1, 10, 10, 1)
    absent = await observed(db, DemandScope(**(TEAM | {"model": "no calls"})), 7, now)
    assert absent["peak"] is None
    personal = await observed(db, DemandScope(scope="personal", subject="u1", model=target.model), 7, now)
    assert personal["peak"] == {"rpm": 1, "input_tpm": 999, "output_tpm": 99}
    await db.execute(text("INSERT INTO custom_portal_settings(key,value) VALUES ('default_team_id','not JSON')"))
    body = forecast()
    await api.submit(body, ADMIN, db, None)
    await api.submit(body, ADMIN, db, None)
    await api.submit(forecast(subject="B"), ADMIN, db, None)
    assert (await forecasts(db, target, date(2026, 6, 1)))[0]["rates"] == body.rates()
    assert (await forecasts(db, target, date(2027, 6, 1))) == []
    assert len(await forecasts(db, target)) == 1


async def test_a_log_that_is_too_long_to_read_is_let_go(postgres, monkeypatch):
    """LiteLLM needs its database for every call."""
    db = postgres
    await db.execute(
        text("""INSERT INTO "LiteLLM_SpendLogs" SELECT timestamp '2026-06-01' + n * interval '0.1 second',
             'u1','A','k','shared/model',100,1,'success' FROM generate_series(1, 200000) n""")
    )
    now, target = datetime(2026, 6, 2, tzinfo=UTC), DemandScope(**TEAM)
    assert (await observed(db, target, 7, now))["requests"] == 200_000
    monkeypatch.setattr(service, "LONGEST", "1ms")
    stopped = await observed(db, target, 7, now)
    assert (stopped["coverage"], stopped["peak"], stopped["p95"]) == ("too_long", None, None)
    assert await forecasts(db, target) == []  # the session goes on


async def test_the_log_is_read_on_one_core_and_for_half_a_minute_at_most(postgres):
    db, seen = postgres, []
    execute = db.execute

    async def watched(statement, *args, **kwargs):
        if "LiteLLM_SpendLogs" in str(statement):
            for name in ("max_parallel_workers_per_gather", "statement_timeout"):
                seen.append((await execute(text(f"SHOW {name}"))).scalar())
        return await execute(statement, *args, **kwargs)

    db.execute = watched
    try:
        await observed(db, DemandScope(**TEAM), 7)
    finally:
        del db.execute
    assert seen == ["0", "30s"]


async def test_a_simulation_tells_that_the_log_is_too_long(monkeypatch):
    monkeypatch.setattr(api, "capacities", AsyncMock(return_value=([{"aliases": [TEAM["model"]]}], None)))
    monkeypatch.setattr(api, "disjoint_consumers", AsyncMock())
    stopped = {"coverage": "too_long", "peak": None, "p95": None}
    monkeypatch.setattr(api, "observed", AsyncMock(return_value=stopped))
    body = api.Simulation(
        run_id=uuid4(), deployment_id=uuid4(), days=30, on_date=date(2026, 6, 1), reserve_percent=20,
        consumers=[Consumer(**TEAM, source="peak")],
    )  # fmt: skip
    with pytest.raises(HTTPException) as told:
        await api.simulate(body, None, None, None, None)
    assert told.value.status_code == 422
    assert told.value.detail == "The request log of 30 days is too long to read. Choose a shorter period"


async def test_published_validation_producer_to_allocation():
    import time
    from unittest.mock import Mock

    from app.services import portal_bench_runner as runner
    from app.services.validation_runtime import prepare_benchmark

    attempt = SimpleNamespace(id=uuid4())
    dep = CustomModelDeployment(
        id=uuid4(),
        cluster_id=uuid4(),
        namespace="tenant-ns",
        model_name="candidate-x",
        model_path="/models/a",
        engine="vllm",
        image="engine:1",
        engine_args={},
        env={"MODE": "a"},
        replicas=2,
        ready_replicas=2,
        status="Ready",
        serving_mode="aggregated",
        gpu_count=1,
        gpu_resource_key="nvidia.com/gpu",
        ingress_host="model.example",
        ingress_path="/",
        validation_state="candidate",
        validation_attempt_id=attempt.id,
    )
    job = SimpleNamespace(
        id=uuid4(), cluster_id=dep.cluster_id, namespace=dep.namespace, model_name="public", created_by="ops"
    )
    slo = dict(ttft_ms=100, tpot_ms=None, e2el_ms=None, min_slo_percent=95, max_error_percent=0)
    options = dict(max_rate=1, max_lag_ms=100, refinements=1, repeats=3)
    db = AsyncMock()
    db.add = Mock()
    db.get.return_value = None
    run = await prepare_benchmark(
        db,
        job,
        SimpleNamespace(name="fixture"),
        attempt,
        dep,
        "capacity-search",
        {"slo": slo, "capacity_search": options, "random_input_len": 100_000, "random_output_len": 1000},
    )

    async def measure(rate, index):
        sample = runner.Sample(100_000, 1000, 40, 400, 10, [])
        return {
            **runner.summarize([sample] * 60, 600, None, slo),
            "requested": 60,
            "target_arrivals_per_sec": rate,
            "actual_arrivals_per_sec": rate,
            "p99_runner_delay_ms": 0,
        }

    result = {}
    await runner.search_rates(run.params, options, result, measure, time.monotonic() + 30, "deployment")
    run.result = result
    upstream = registration_preview(dep)
    conns = [
        {"model_name": name, "litellm_params": {"api_base": upstream["api_base"], "model": upstream["litellm_model"]}}
        for name in ("A", "B")
    ]
    measurement = dc.Measurement(run)
    assert api.capacity_evidence(measurement, dep, conns) == (None, "superseded")
    dep.validation_state = "published"
    dep.litellm_model_id = str(uuid4())
    entry, _ = api.capacity_evidence(measurement, dep, conns)
    assert entry["rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert entry["aliases"] == ["A", "B"] and entry["repetitions"] == 3
    dep.ready_replicas = 1
    assert api.capacity_evidence(measurement, dep, conns) == (None, "not_ready")
    dep.ready_replicas = 2
    dep.env = {"MODE": "b"}
    assert api.capacity_evidence(measurement, dep, conns) == (None, "config_changed")


def test_workload_mixes_require_measured_proportions():
    from app.services.model_demand import workload_basis

    consumer = Consumer(**TEAM, workload_match=True)
    demands = [dict(rpm=4, input_tpm=400, output_tpm=80), dict(rpm=4, input_tpm=4000, output_tpm=8)]
    base = {"rates": dict(rpm=80, input_tpm=44000, output_tpm=880)}
    assert workload_basis(base, [consumer] * 2, demands) == "scenario"
    base["mixed_profiles"] = [
        dict(input_per_request=100, output_per_request=20, request_fraction=0.5),
        dict(input_per_request=1000, output_per_request=2, request_fraction=0.5),
    ]
    assert workload_basis(base, [consumer] * 2, demands) == "measured_mix"
    assert workload_basis(base, [consumer], [demands[0]]) == "scenario"
