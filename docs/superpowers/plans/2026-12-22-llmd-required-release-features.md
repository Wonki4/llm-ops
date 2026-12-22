# 모든 배포에 llm-d 라우터를 붙이고 EPP를 기능 단위로 관리하는 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 포털이 만드는 모든 배포에 llm-d 라우터를 붙이고, 레시피는 라우팅 기능을 골라 EPP 설정을 만들고, 배포는 관리자가 등록한 릴리스와 이미지 태그를 고른다.

**Architecture:** 기능 정의는 `backend/app/services/llmd_features/`의 순수 코드로 두고 차트 버전 계열마다 묶음 하나를 둔다. 릴리스는 새 표 `custom_llmd_release`에 두고, 레시피와 배포는 `router` JSONB에 켠 기능과 값을 저장한다. 새 렌더러 `llmd_render.router_values`가 뼈대, 레시피 값, EPP 설정, 릴리스 이미지, 추가 values, 포털 소유 키 순서로 스택 values를 만들고, 일반 배포와 P/D 배포와 검증이 모두 이것을 쓴다.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, pydantic v2, PyYAML, Next.js, next-intl, TanStack Query.

**Spec:** `docs/superpowers/specs/2026-12-22-llmd-required-release-features-design.md`. 실행자는 이 계획과 스펙을 함께 읽는다. 플러그인 파라미터와 버전 차이의 출처는 그룹 공유 노트 `llmd-epp-plugin-catalog.md`에 있다.

## Global Constraints

- 브랜치는 `claude/llmd-release-features`다. 푸시와 PR은 사용자가 말할 때만 한다.
- 메인 체크아웃 `/Users/wongibaek/Documents/litellm-ops`는 건드리지 않는다. 백엔드 테스트는 `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest`를 `backend/`에서 실행한다.
- 로컬 docker compose 스택을 다시 빌드하거나 재시작하지 않는다. 로컬 DB `litellm_portal_main`과 Keycloak `litellm` realm은 읽기만 한다. 마이그레이션 실행 확인은 pgserver로 띄운 임시 Postgres에서 한다.
- 폐쇄망이다. 외부 CDN이나 외부 런타임 의존을 더하지 않는다. 공개 레지스트리 주소는 시드 데이터와 환경 변수 기본값에만 둔다.
- 화면을 열기만 해서 클러스터 작업이나 느린 클러스터 조회가 시작되면 안 된다. 전환과 적용은 저장이나 명시적 버튼에서만 시작한다.
- 마이그레이션 파일은 앱 코드를 import하지 않는다. 필요한 기본값은 마이그레이션 안에 고정된 사본으로 둔다.
- 기능 정의 묶음 이름은 `router-v0.9`와 `router-v1` 두 개다.
- `router-v0.9`의 EndpointPickerConfig apiVersion은 `llm-d.ai/v1alpha1`, `router-v1`은 `llm-d.ai/v1`이다.
- 사이드카 기본 인자: `router-v0.9`는 `["--port=8000", "--vllm-port=8200", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]`, `router-v1`은 `["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"]`.
- 지금의 `pd_serving.SIDECAR_ARGS`는 `["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]`이고, 환경 변수 시드 릴리스가 이 값을 그대로 가진다.
- 움직이는 태그는 `main`과 `latest`다. 저장은 되고 경고가 붙는다. 빈 태그는 저장하지 않는다.
- EPP 설정 파일 이름은 P/D가 `pd-config.yaml`, 일반이 `epp-config.yaml`이다.
- 화면 문구는 `frontend/messages/ko.json`과 `en.json`에 함께 넣는다. 한국어 문구는 줄표와 화살표를 쓰지 않는다.
- 커밋 메시지 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`를 붙인다.

## Review Focus

1. 레시피 없이 만든 llm-d 없음 일반 배포를 관리자가 수정 저장할 때. 일반 모드 기본 기능과 기본 릴리스로 전환이 시작되고, 리컨실러가 바꾸기 전까지 모델 Ingress가 그대로 있어야 한다. Task 12가 테스트한다.
2. 보관된 릴리스를 쓰는 배포를 일반 수정하거나 복구할 때. 보관 검사는 새 배포와 릴리스 변경에만 걸리고, 이미 쓰는 배포의 수정은 막히지 않아야 한다. Task 9가 테스트한다.
3. 기본 릴리스를 보관하려 할 때. 400으로 거절하고, 기본 릴리스가 없는 상태가 생기지 않아야 한다. Task 5가 테스트한다.
4. 전환 중인 배포에 전환을 다시 누르거나 그 배포를 삭제할 때. 두 번째 전환은 409이고, 삭제는 스택과 모델 Ingress를 함께 지워야 한다. Task 12가 테스트한다.
5. 레시피에서 `precise_prefix_cache`를 켰다가 끄고 다시 저장할 때. 남아 있는 KV 이벤트와 `--block-size` 값 때문에 저장이 막히지 않아야 한다. Task 3이 테스트한다.

---

## 파일 구조

새로 만드는 파일:

| 파일 | 책임 |
|---|---|
| `backend/app/services/llmd_features/__init__.py` | 묶음 목록, 레시피 `router` 정규화와 검사, 배포 시 릴리스 호환 검사, API용 목록 |
| `backend/app/services/llmd_features/model.py` | `InputField`, `Feature`, `FeatureSet` 데이터 클래스와 버전 비교 |
| `backend/app/services/llmd_features/router_v09.py` | `router-v0.9` 묶음 |
| `backend/app/services/llmd_features/router_v1.py` | `router-v1` 묶음 |
| `backend/app/services/llmd_features/render.py` | 기능 선택에서 EndpointPickerConfig YAML을 만드는 순수 함수 |
| `backend/app/services/llmd_features/serving.py` | 기능이 vLLM 쪽에 요구하는 값을 레시피에 채우고 검사 |
| `backend/app/services/llmd_render.py` | 배포 하나의 라우터 values 렌더링, 포털 소유 키 검사, 미리보기 |
| `backend/app/services/llmd_releases.py` | 릴리스 조회, 기본 릴리스, 태그 해석, 이미지 주소, 사용 수 |
| `backend/app/db/models/custom_llmd_release.py` | `CustomLlmdRelease` 모델 |
| `backend/app/api/llmd_releases.py` | `/api/admin/llmd/releases`, `/api/admin/llmd/feature-sets` |
| `backend/migrations/versions/073_llmd_releases.py` | 릴리스 표, 새 열, 시드 릴리스 세 개 |
| `backend/migrations/versions/074_llmd_router_backfill.py` | 기존 라우터 설정을 `router`와 릴리스로 옮기고 옛 키와 열을 지움 |
| `frontend/src/components/llmd-releases-tab.tsx` | 릴리스 목록과 등록, 수정, 기본 지정, 보관 |
| `frontend/src/components/recipe-router-tab.tsx` | 레시피 라우터 탭. 기능 체크, 입력 칸, EPP와 Envoy, 고급 편집, 추가 values, 미리보기 |
| `frontend/src/components/llmd-release-picker.tsx` | 릴리스 선택과 태그 칸. 배포 대화상자, 전환 창, 검증 시작, 독립 스택 폼이 함께 쓴다 |

고치는 파일은 각 Task의 Files 칸에 적는다. `pd-router-panel.tsx`는 Task 15에서 지운다.

---

### Task 1: 기능 정의 묶음과 레시피 router 검사

**Files:**
- Create: `backend/app/services/llmd_features/__init__.py`, `model.py`, `router_v09.py`, `router_v1.py`
- Test: `backend/tests/test_llmd_features.py`

**Interfaces:**
- Produces:
  - `model.InputField(name: str, kind: Literal["int", "float", "bool", "choice"], default: Any, minimum: float | None = None, maximum: float | None = None, choices: tuple[str, ...] = (), required: bool = False, min_chart_version: str | None = None, omit_when: Any = NEVER)`. `NEVER`는 모듈 상수 센티널이다. 값이 `omit_when`과 같으면 렌더링에서 파라미터를 빼고 최소 버전 검사도 하지 않는다.
  - `model.Feature(key: str, label_key: str, modes: frozenset[str], fields: tuple[InputField, ...], requires_any: tuple[str, ...] = (), conflicts: tuple[str, ...] = (), single_epp: bool = False, serving_change: bool = False, mandatory_in: frozenset[str] = frozenset())`
  - `model.FeatureSet(name: str, api_version: str, features: dict[str, Feature], default_sidecar_args: tuple[str, ...], mode_defaults: dict[str, dict[str, dict]], ha_mode: bool)`
  - `model.version_tuple(version: str) -> tuple[int, int, int]`. 앞의 `v`와 `-` 뒤를 버린다. `"v1.1.0"`과 `"1.1.0-mirror"`는 `(1, 1, 0)`이다. 읽을 수 없으면 `ValueError`.
  - `llmd_features.FEATURE_SETS: dict[str, FeatureSet]`
  - `llmd_features.get(name: str) -> FeatureSet`. 없는 이름은 `ValueError("Unknown llm-d feature set 'x'")`.
  - `llmd_features.default_router(mode: str, feature_set: str) -> dict`. 모양은 `{"features": {...}, "epp": {"replicas": 1}, "proxy": {}, "extra_values": None, "advanced": None}`이고 기능 값은 기본값으로 채운다.
  - `llmd_features.normalize_router(router: dict | None, *, mode: str, engine: str, feature_set: str) -> dict`. None이면 `default_router`. 빠진 입력 칸은 기본값으로 채운다. 어긋나면 `ValueError`.
  - `llmd_features.check_release(router: dict, *, mode: str, feature_set: str, chart_version: str) -> None`. 배포할 때의 호환 검사. 어긋나면 `ValueError`.
  - `llmd_features.feature_sets_payload() -> list[dict]`. API가 그대로 돌려준다.

기능 정의 값은 스펙의 "첫 기능 목록"을 그대로 쓴다.

| 기능 | modes | 입력 칸 이름과 기본값 | 규칙 |
|---|---|---|---|
| `load_balance` | aggregated, pd | `queue_weight` int 2, `kv_cache_weight` int 2. 둘 다 `omit_when=1` | |
| `prefix_cache` | aggregated, pd | `weight` int 3 `omit_when=1`, `no_hit_lru` bool False, `no_hit_lru_weight` int 2 `omit_when=1` | conflicts `prefix_affinity` |
| `prefix_affinity` | aggregated, pd | `peak_prefill_throughput` int required, 기본 없음 `default=None`, minimum 1. `max_prefix_tokens_to_match` int 131072. `affinity_threshold` float 0.8, 0 이상 1 이하, `omit_when=0.8` | conflicts `prefix_cache`, `single_epp=True` |
| `precise_prefix_cache` | aggregated | `block_size` int 64, minimum 1 | `router-v1`에만 있다. requires_any `prefix_cache`, `prefix_affinity`. `serving_change=True` |
| `pd_disagg` | pd | `decider` choice `always` 또는 `prefix`, 기본 `always`. `non_cached_tokens` int 0, `omit_when=0`. `decode_weight` int 1, `omit_when=1` | `mandatory_in={"pd"}`, `single_epp=True` |

`mode_defaults`는 `{"aggregated": {"load_balance": {}, "prefix_cache": {}}, "pd": {"pd_disagg": {}, "prefix_affinity": {"peak_prefill_throughput": 33821}}}`이다. P/D 기본의 `peak_prefill_throughput` 33821은 지금 `default_llmd_values`의 기본값이다.

`router-v1`의 `ha_mode`는 True, `router-v0.9`는 False다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
from app.services import llmd_features
from app.services.llmd_features.model import version_tuple


def test_feature_sets_are_registered():
    assert set(llmd_features.FEATURE_SETS) == {"router-v0.9", "router-v1"}
    assert "precise_prefix_cache" not in llmd_features.get("router-v0.9").features
    assert llmd_features.get("router-v1").api_version == "llm-d.ai/v1"


def test_default_router_per_mode():
    agg = llmd_features.default_router("aggregated", "router-v1")
    assert agg["features"] == {
        "load_balance": {"queue_weight": 2, "kv_cache_weight": 2},
        "prefix_cache": {"weight": 3, "no_hit_lru": False, "no_hit_lru_weight": 2},
    }
    assert agg["epp"] == {"replicas": 1} and agg["advanced"] is None and agg["extra_values"] is None
    pd = llmd_features.default_router("pd", "router-v0.9")
    assert pd["features"]["prefix_affinity"] == {
        "peak_prefill_throughput": 33821, "max_prefix_tokens_to_match": 131072, "affinity_threshold": 0.8,
    }
    assert pd["features"]["pd_disagg"] == {"decider": "always", "non_cached_tokens": 0, "decode_weight": 1}


@pytest.mark.parametrize("router,mode,message", [
    ({"features": {"prefix_cache": {}, "prefix_affinity": {"peak_prefill_throughput": 1}}}, "aggregated", "prefix_affinity"),
    ({"features": {"precise_prefix_cache": {}}}, "aggregated", "requires"),
    ({"features": {"pd_disagg": {}}}, "aggregated", "pd_disagg"),
    ({"features": {"prefix_affinity": {"peak_prefill_throughput": 1}}}, "pd", "pd_disagg"),
    ({"features": {"prefix_affinity": {}}}, "aggregated", "peak_prefill_throughput"),
    ({"features": {"load_balance": {"queue_weight": "x"}}}, "aggregated", "queue_weight"),
    ({"features": {"nope": {}}}, "aggregated", "nope"),
    ({"features": {"prefix_affinity": {"peak_prefill_throughput": 1}}, "epp": {"replicas": 2}}, "aggregated", "replicas"),
    ({"features": {"pd_disagg": {"decider": "prefix"}, "load_balance": {}}}, "pd", "vLLM"),
])
def test_normalize_router_rejects(router, mode, message):
    engine = "sglang" if message == "vLLM" else "vllm"
    with pytest.raises(ValueError, match=message):
        llmd_features.normalize_router(router, mode=mode, engine=engine, feature_set="router-v1")


def test_advanced_needs_known_feature_set_and_mapping():
    base = llmd_features.default_router("aggregated", "router-v1")
    with pytest.raises(ValueError, match="feature set"):
        llmd_features.normalize_router({**base, "advanced": {"feature_set": "x", "epp_config": "kind: EndpointPickerConfig"}},
                                       mode="aggregated", engine="vllm", feature_set="router-v1")
    with pytest.raises(ValueError, match="EndpointPickerConfig"):
        llmd_features.normalize_router({**base, "advanced": {"feature_set": "router-v1", "epp_config": "- a"}},
                                       mode="aggregated", engine="vllm", feature_set="router-v1")


def test_check_release():
    router = llmd_features.default_router("aggregated", "router-v1")
    llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.0.0")
    precise = {**router, "features": {**router["features"], "precise_prefix_cache": {"block_size": 64}}}
    with pytest.raises(ValueError, match="precise_prefix_cache"):
        llmd_features.check_release(precise, mode="aggregated", feature_set="router-v0.9", chart_version="v0.9.0")
    advanced = {**router, "advanced": {"feature_set": "router-v0.9", "epp_config": "kind: EndpointPickerConfig"}}
    with pytest.raises(ValueError, match="router-v0.9"):
        llmd_features.check_release(advanced, mode="aggregated", feature_set="router-v1", chart_version="v1.1.0")


def test_min_chart_version(monkeypatch):
    # 첫 기능 목록에는 최소 버전이 있는 칸이 없어서 하나를 만들어 끼운다.
    fs = llmd_features.get("router-v1")
    lb = fs.features["load_balance"]
    field = dataclasses.replace(lb.fields[0], min_chart_version="v1.1.0")
    patched = dataclasses.replace(fs, features={**fs.features, "load_balance": dataclasses.replace(lb, fields=(field, *lb.fields[1:]))})
    monkeypatch.setitem(llmd_features.FEATURE_SETS, "router-v1", patched)
    router = llmd_features.default_router("aggregated", "router-v1")
    with pytest.raises(ValueError, match="v1.1.0"):
        llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.0.0")
    llmd_features.check_release(router, mode="aggregated", feature_set="router-v1", chart_version="v1.1.0")


def test_version_tuple():
    assert version_tuple("v1.1.0") == (1, 1, 0) and version_tuple("1.0.0-mirror") == (1, 0, 0)
```

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_features.py -q`
Expected: `ModuleNotFoundError: app.services.llmd_features`

- [ ] **Step 3: 묶음과 검사를 구현한다**

`normalize_router` 검사 순서: 알 수 없는 최상위 키 거절, 기능 키가 묶음에 있는지, 모드, `mandatory_in`, conflicts, requires_any, 입력 칸 타입과 범위와 choices와 required, `pd_disagg.decider == "prefix"`이면 engine이 `vllm`인지, `single_epp` 기능이 있으면 `epp.replicas`가 1인지, `advanced`가 있으면 `feature_set`이 `FEATURE_SETS`에 있고 `epp_config`가 `kind: EndpointPickerConfig`인 매핑인지. 오류 메시지는 기능 키나 칸 이름을 포함한다. `extra_values` 검사는 Task 6이 더한다.

오류 문구는 테스트가 찾는 낱말을 담도록 이렇게 쓴다: `"prefix_cache cannot be combined with prefix_affinity"`, `"precise_prefix_cache requires one of prefix_cache, prefix_affinity"`, `"pd_disagg is not available in aggregated mode"`, `"pd_disagg is required in pd mode"`, `"prefix_affinity needs epp.replicas 1"`, `"pd_disagg decider 'prefix' needs vLLM"`, `"Unknown router feature 'nope'"`, 입력 칸 오류는 `"<기능>.<칸>: ..."`.

`check_release`는 기능이 묶음에 있는지, 모드, `advanced.feature_set`이 같은지, 렌더링되는 칸마다 `min_chart_version <= chart_version`인지 본다. 최소 버전 오류 문구에는 필요한 버전을 넣는다.

- [ ] **Step 4: 통과를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_features.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/services/llmd_features backend/tests/test_llmd_features.py
git commit -m "feat(llmd): code-defined router feature sets and recipe router checks"
```

---

### Task 2: 기능에서 EPP 설정 렌더링과 골든 테스트

**Files:**
- Create: `backend/app/services/llmd_features/render.py`
- Test: `backend/tests/test_llmd_features_render.py`

**Interfaces:**
- Consumes: Task 1의 `FEATURE_SETS`, `get`, `default_router`.
- Produces:
  - `render.EPP_CONFIG_FILE: dict[str, str] = {"pd": "pd-config.yaml", "aggregated": "epp-config.yaml"}`
  - `render.render_epp_config(router: dict, *, mode: str, feature_set: str, served_model: str | None = None) -> str`. `advanced`가 있으면 `advanced["epp_config"]`를 그대로 돌려준다. `served_model`이 None이면 `"{{model_name}}"`를 넣는다.
  - `llmd_features.render_epp_config`로 다시 내보낸다.

렌더링 규칙:
- 플러그인 순서는 decider, profile handler, prefill-filter, decode-filter, producer와 source, filter, scorer, picker다. P/D 기본 조합이 지금 템플릿과 글자까지 같아야 하므로 이 순서를 지킨다.
- 파라미터와 가중치는 값이 `omit_when`과 같으면 쓰지 않는다.
- 일반 모드는 `default` 프로필 하나다. picker를 넣지 않는다. 로더가 넣는다.
- P/D는 `prefill`과 `decode` 프로필이다. `pd_disagg` 외 기능은 prefill에 들어가고 prefill과 decode 끝에 `max-score-picker`가 붙는다.
- `precise_prefix_cache`가 켜지면 `token-producer`, `endpoint-notification-source`, `precise-prefix-cache-producer`를 넣고 `dataLayer.sources`를 단다. 함께 켠 기능의 scorer, filter, `inflight-load-producer`에 `prefixMatchInfoProducerName: precise-prefix-cache-producer`를 넣고 `approx-prefix-cache-producer`는 빼거나 쓰지 않는다.
- YAML은 `pd_router.dump_values`와 같은 덤퍼 설정으로 쓴다. 키 순서는 apiVersion, kind, plugins, dataLayer, schedulingProfiles다.

- [ ] **Step 1: 골든 테스트를 쓴다**

```python
import yaml
from app.services import llmd_features
from app.services.llmd_manifests import pd_epp_config

AGG_V1 = """apiVersion: llm-d.ai/v1
kind: EndpointPickerConfig
plugins:
- type: queue-scorer
- type: kv-cache-utilization-scorer
- type: prefix-cache-scorer
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: queue-scorer
    weight: 2
  - pluginRef: kv-cache-utilization-scorer
    weight: 2
  - pluginRef: prefix-cache-scorer
    weight: 3
"""


def _render(mode, fs, router=None, **kw):
    router = router or llmd_features.default_router(mode, fs)
    return llmd_features.render_epp_config(router, mode=mode, feature_set=fs, **kw)


def test_pd_default_equals_todays_template_on_v09():
    assert _render("pd", "router-v0.9") == pd_epp_config(peak_prefill_throughput=33821, prefix_tokens_to_match=131072)


def test_pd_default_on_v1_only_changes_api_version():
    expected = pd_epp_config(peak_prefill_throughput=33821, prefix_tokens_to_match=131072)
    assert _render("pd", "router-v1") == expected.replace("llm-d.ai/v1alpha1", "llm-d.ai/v1", 1)


def test_aggregated_default_matches_chart_default_plugins():
    assert _render("aggregated", "router-v1") == AGG_V1
    assert _render("aggregated", "router-v0.9") == AGG_V1.replace("llm-d.ai/v1", "llm-d.ai/v1alpha1", 1)


def test_no_hit_lru_adds_scorer_with_weight_2():
    router = llmd_features.default_router("aggregated", "router-v1")
    router["features"]["prefix_cache"]["no_hit_lru"] = True
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router))
    assert {"type": "no-hit-lru-scorer"} in cfg["plugins"]
    assert {"pluginRef": "no-hit-lru-scorer", "weight": 2} in cfg["schedulingProfiles"][0]["plugins"]


def test_precise_with_affinity_points_everything_at_precise_producer():
    router = {"features": {
        "load_balance": {}, "prefix_affinity": {"peak_prefill_throughput": 15926}, "precise_prefix_cache": {"block_size": 64},
    }}
    router = llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")
    cfg = yaml.safe_load(_render("aggregated", "router-v1", router, served_model="qwen"))
    by_type = {p["type"]: p.get("parameters", {}) for p in cfg["plugins"]}
    assert "approx-prefix-cache-producer" not in by_type
    assert by_type["token-producer"] == {"modelName": "qwen", "vllm": {"endpointDiscovery": {"attemptTimeout": "2s"}}}
    assert by_type["precise-prefix-cache-producer"]["tokenProcessorConfig"] == {"blockSizeTokens": 64}
    assert by_type["precise-prefix-cache-producer"]["kvEventsConfig"] == {
        "engineType": "vllm", "topicFilter": "kv@", "discoverPods": True,
        "podDiscoveryConfig": {"socketPort": 5556, "replaySocketPort": 5559},
    }
    for t in ("inflight-load-producer", "prefix-cache-affinity-filter"):
        assert by_type[t]["prefixMatchInfoProducerName"] == "precise-prefix-cache-producer"
    assert cfg["dataLayer"] == {"sources": [
        {"pluginRef": "endpoint-notification-source", "extractors": [{"pluginRef": "precise-prefix-cache-producer"}]},
    ]}


def test_prefix_decider_and_decode_weight():
    router = llmd_features.default_router("pd", "router-v1")
    router["features"]["pd_disagg"].update(decider="prefix", non_cached_tokens=256, decode_weight=2)
    cfg = yaml.safe_load(_render("pd", "router-v1", router))
    types = [p["type"] for p in cfg["plugins"]]
    assert types[0] == "prefix-based-pd-decider" and "always-disagg-pd-decider" not in types
    assert cfg["plugins"][0]["parameters"] == {"nonCachedTokens": 256}
    decode = next(p for p in cfg["schedulingProfiles"] if p["name"] == "decode")
    assert {"pluginRef": "active-request-scorer", "weight": 2} in decode["plugins"]


def test_advanced_replaces_whole_config():
    router = llmd_features.default_router("aggregated", "router-v1")
    router["advanced"] = {"feature_set": "router-v1", "epp_config": "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\n"}
    assert _render("aggregated", "router-v1", router) == router["advanced"]["epp_config"]
```

`prefix-based-pd-decider`의 파라미터 이름은 카탈로그 노트 표에서 확인하고, 노트와 다르면 노트를 따른다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_features_render.py -q`
Expected: `AttributeError: module 'app.services.llmd_features' has no attribute 'render_epp_config'`

- [ ] **Step 3: `render_epp_config`를 구현한다**

기능마다 `contribute(values, ctx) -> list[Plugin], list[ProfileEntry]` 함수를 묶음 파일에 두고, `render.py`는 순서대로 모아 YAML로 쓴다. 두 묶음이 같은 기능 함수를 공유하고 `router-v1`만 `precise_prefix_cache`를 더한다.

- [ ] **Step 4: 통과를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_features.py tests/test_llmd_features_render.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/services/llmd_features backend/tests/test_llmd_features_render.py
git commit -m "feat(llmd): render EndpointPickerConfig from features with golden tests"
```

---

### Task 3: 기능이 요구하는 vLLM 쪽 값

**Files:**
- Create: `backend/app/services/llmd_features/serving.py`
- Test: `backend/tests/test_llmd_features_serving.py`

**Interfaces:**
- Consumes: Task 1의 `FEATURE_SETS`.
- Produces: `llmd_features.apply_serving_requirements(recipe, router: dict) -> None`. `recipe`는 `engine`, `engine_args`, `vllm_extra_args`, `runtime` 속성을 가진 객체다. 값을 채우거나 `ValueError`를 낸다.

`precise_prefix_cache`가 켜져 있을 때만 동작한다. 고급 편집 중이어도 `router["features"]`를 기준으로 한다.
- engine이 `vllm`이 아니면 `ValueError("precise_prefix_cache needs vLLM")`.
- `runtime.kv_events`가 없으면 `{"endpoint": "tcp://*:5556", "replay_endpoint": "tcp://*:5559"}`로 채운다. 있으면 endpoint 포트가 5556, replay_endpoint가 비어 있거나 5559인지 본다. 다르면 `ValueError`.
- `runtime.extra_ports`에 `kv-events: 5556`, `kv-replay: 5559`가 없으면 더한다.
- `engine_args["block-size"]`가 없으면 `block_size`로 채운다. `engine_args`나 `vllm_extra_args`에 다른 `--block-size`가 있으면 `ValueError("--block-size must match precise_prefix_cache block_size 64")`.
- `engine_args["enable-scale-out"] = True`.
- 기능이 꺼져 있으면 아무것도 지우지 않는다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
from types import SimpleNamespace
from app.services import llmd_features, serving_engines


def _recipe(**kw):
    return SimpleNamespace(engine="vllm", engine_args=None, vllm_extra_args=None, runtime=None, model_path="/m", **kw)


def _precise():
    r = {"features": {"load_balance": {}, "prefix_cache": {}, "precise_prefix_cache": {"block_size": 64}}}
    return llmd_features.normalize_router(r, mode="aggregated", engine="vllm", feature_set="router-v1")


def test_precise_fills_kv_events_ports_and_flags():
    rec = _recipe()
    llmd_features.apply_serving_requirements(rec, _precise())
    assert rec.runtime["kv_events"] == {"endpoint": "tcp://*:5556", "replay_endpoint": "tcp://*:5559"}
    assert rec.runtime["extra_ports"] == {"kv-events": 5556, "kv-replay": 5559}
    assert rec.engine_args == {"block-size": 64, "enable-scale-out": True}


@pytest.mark.parametrize("kw", [
    {"engine": "sglang"},
    {"engine_args": {"block-size": 16}},
    {"vllm_extra_args": ["--block-size=32"]},
    {"runtime": {"kv_events": {"endpoint": "tcp://*:6000"}}},
])
def test_precise_rejects_conflicts(kw):
    with pytest.raises(ValueError):
        llmd_features.apply_serving_requirements(_recipe(**kw), _precise())


def test_turning_precise_off_keeps_values_and_saves_again():
    rec = _recipe()
    llmd_features.apply_serving_requirements(rec, _precise())
    off = llmd_features.default_router("aggregated", "router-v1")
    llmd_features.apply_serving_requirements(rec, off)
    assert rec.engine_args["block-size"] == 64 and rec.runtime["kv_events"]
```

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_features_serving.py -q`
Expected: `AttributeError: ... apply_serving_requirements`

- [ ] **Step 3: 구현한다.** `--block-size` 읽기는 `serving_engines.flag_value`를 쓴다.

- [ ] **Step 4: 통과를 확인한다.** 같은 명령, 모두 PASS.

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/services/llmd_features/serving.py backend/tests/test_llmd_features_serving.py
git commit -m "feat(llmd): apply vLLM-side requirements of router features to recipes"
```

---

### Task 4: 릴리스 표, 새 열, 시드 릴리스

**Files:**
- Create: `backend/app/db/models/custom_llmd_release.py`, `backend/migrations/versions/073_llmd_releases.py`
- Modify: `backend/app/db/models/__init__.py`, `backend/migrations/env.py` import 목록, `custom_serving_recipe.py`, `custom_model_deployment.py`, `custom_llmd_stack.py`, `custom_recipe_validation.py`
- Test: `backend/tests/test_llmd_release_schema.py`

**Interfaces:**
- Produces:
  - `CustomLlmdRelease` 표 `custom_llmd_release`. 열은 스펙 표 그대로다. `sidecar_args`는 JSONB 목록이다. `envoy_repository`와 `sidecar_repository`는 레지스트리를 포함한 전체 저장소 주소다. 부분 고유 색인 `uq_llmd_release_default ON (is_default) WHERE is_default`.
  - `custom_serving_recipe.router` JSONB null 허용.
  - `custom_model_deployment.router` JSONB null 허용, `llmd_release_id` UUID FK RESTRICT null 허용, `llmd_image_tags` JSONB null 허용, `router_cutover_pending` boolean not null default false.
  - `custom_llmd_stack.llmd_release_id` UUID FK RESTRICT null 허용.
  - `custom_recipe_validation.llmd_release_id` UUID FK RESTRICT null 허용.
  - 마이그레이션 안의 순수 함수 `seed_rows(env: Mapping[str, str]) -> list[dict]`.

시드 세 개. `env`는 `os.environ`이고 기본값은 `backend/app/config.py`의 값을 복사한다.

| name | chart_version | feature_set | epp_tag | envoy | sidecar | sidecar_args | is_default |
|---|---|---|---|---|---|---|---|
| `env-<APP_LLMD_CHART_VERSION>` | 환경 변수, 기본 `v0.9.0` | 차트 버전 1.0 미만이면 `router-v0.9`, 아니면 `router-v1` | `APP_LLMD_EPP_IMAGE_TAG`, 기본 `v0.9.0` | `docker.io/envoyproxy/envoy` `distroless-v1.33.2` | `<APP_LLMD_SIDECAR_IMAGE_REGISTRY>/<..._REPOSITORY>` 태그 `APP_LLMD_SIDECAR_IMAGE_TAG`, 기본 `main` | 지금의 `SIDECAR_ARGS` | false |
| `v1.0.0` | `v1.0.0` | `router-v1` | `v1.0.0` | `docker.io/envoyproxy/envoy` `distroless-v1.33.2` | 같은 저장소, 태그 `v1.0.0` | `router-v1` 기본 | false |
| `v1.1.0` | `v1.1.0` | `router-v1` | `v1.1.0` | `docker.io/envoyproxy/envoy` `distroless-v1.40.2` | 같은 저장소, 태그 `v1.1.0` | `router-v1` 기본 | true |

세 릴리스 모두 chart_repo와 chart_name은 `APP_LLMD_CHART_REPO`, `APP_LLMD_CHART_NAME`, EPP registry와 repository는 `APP_LLMD_EPP_IMAGE_REGISTRY`, `APP_LLMD_EPP_IMAGE_REPOSITORY`를 따른다. created_by는 `migration`이다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
import importlib.util
from pathlib import Path

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_model_deployment import CustomModelDeployment

MIGRATION = Path(__file__).parents[1] / "migrations/versions/073_llmd_releases.py"


def _migration():
    spec = importlib.util.spec_from_file_location("m073", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_columns_exist():
    cols = CustomModelDeployment.__table__.c
    assert {"router", "llmd_release_id", "llmd_image_tags", "router_cutover_pending"} <= set(cols.keys())
    assert "sidecar_args" in CustomLlmdRelease.__table__.c


def test_seed_rows_defaults():
    rows = {r["name"]: r for r in _migration().seed_rows({})}
    assert set(rows) == {"env-v0.9.0", "v1.0.0", "v1.1.0"}
    assert [r["name"] for r in rows.values() if r["is_default"]] == ["v1.1.0"]
    assert rows["env-v0.9.0"]["feature_set"] == "router-v0.9"
    assert rows["env-v0.9.0"]["sidecar_tag"] == "main"
    assert rows["env-v0.9.0"]["sidecar_args"] == ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]
    assert rows["v1.1.0"]["envoy_tag"] == "distroless-v1.40.2" and rows["v1.0.0"]["envoy_tag"] == "distroless-v1.33.2"
    assert rows["v1.1.0"]["sidecar_args"][-1] == "--secure-serving=false"


def test_seed_rows_follow_mirror_env():
    env = {"APP_LLMD_CHART_REPO": "oci://mirror/charts", "APP_LLMD_EPP_IMAGE_REGISTRY": "mirror",
           "APP_LLMD_SIDECAR_IMAGE_REGISTRY": "mirror", "APP_LLMD_CHART_VERSION": "v1.0.0"}
    rows = {r["name"]: r for r in _migration().seed_rows(env)}
    assert rows["env-v1.0.0"]["feature_set"] == "router-v1"
    assert all(r["chart_repo"] == "oci://mirror/charts" and r["epp_registry"] == "mirror" for r in rows.values())
    assert rows["v1.1.0"]["sidecar_repository"].startswith("mirror/")
```

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_release_schema.py -q`
Expected: `ModuleNotFoundError: app.db.models.custom_llmd_release`

- [ ] **Step 3: 모델과 마이그레이션 073을 만든다.** `down_revision = "072_deployment_litellm_wanted"`. downgrade는 열과 표를 지운다.

- [ ] **Step 4: 단위 테스트와 실제 Postgres를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_release_schema.py -q`
Expected: PASS

그다음 메모리 `verification-baselines`의 pgserver 방법으로 빈 Postgres를 띄우고 `APP_DATABASE_URL=<socket URI>`로 `alembic upgrade head`, `alembic downgrade -1`, `alembic upgrade head`를 돌린다. 기대 결과는 세 명령 모두 오류 없이 끝나고 `select name, is_default from custom_llmd_release`가 세 줄이다. 끝나면 서버를 `cleanup_mode='stop'`으로 멈춘다.

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/db/models backend/migrations backend/tests/test_llmd_release_schema.py
git commit -m "feat(llmd): llm-d release table, router columns and seeded releases"
```

---

### Task 5: 릴리스 서비스와 관리 API, 기능 묶음 API

**Files:**
- Create: `backend/app/services/llmd_releases.py`, `backend/app/api/llmd_releases.py`
- Modify: `backend/app/main.py`에 라우터 등록
- Test: `backend/tests/test_llmd_releases_api.py`

**Interfaces:**
- Consumes: Task 1 `llmd_features.get`, `feature_sets_payload`. Task 4 모델.
- Produces:
  - `llmd_releases.MOVING_TAGS = frozenset({"main", "latest"})`
  - `async def default_release(db) -> CustomLlmdRelease`. 없으면 503.
  - `async def resolve(db, release_id: str | uuid.UUID | None, *, for_new: bool) -> CustomLlmdRelease`. None이면 기본. 없는 id는 400. 보관되었고 `for_new`면 400 `"llm-d release 'x' is archived"`.
  - `def image_tags(release, overrides: dict | None, *, pd: bool) -> dict[str, str]`. 키는 `epp`, `envoy`가 있는 릴리스면 `envoy`, `pd`면 `sidecar`. 빈 값은 릴리스 태그를 쓴다. `pd`가 아닌데 `sidecar`를 주면 `ValueError`.
  - `def images(release, tags: dict) -> dict`. `{"epp": {"registry", "repository", "tag"}, "envoy": "repo:tag" 또는 None, "sidecar": "repo:tag"}`.
  - `def moving_tags(tags: dict) -> list[str]`. 움직이는 태그를 쓴 키 목록.
  - `async def usage_counts(db) -> dict[uuid.UUID, int]`. 배포 행 기준.
  - `async def sidecar_for(db, dep) -> tuple[str | None, list[str] | None]`. P/D이고 릴리스가 있으면 (이미지, 인자), 아니면 (None, None).
  - `def serialize(release, used: int) -> dict`. 열 전부와 `used_by`, `warnings`.
  - API 경로: `GET /api/admin/llmd/releases`, `POST /api/admin/llmd/releases` 201, `PUT /api/admin/llmd/releases/{id}`, `POST /api/admin/llmd/releases/{id}/default`, `POST /api/admin/llmd/releases/{id}/archive` 본문 `{"archived": bool}`, `GET /api/admin/llmd/feature-sets`. 모두 `require_super_user`.
  - 요청 모델 `ReleaseInput`: name 1자 이상 128자 이하, chart_repo, chart_name, chart_version, feature_set, epp_registry, epp_repository, epp_tag, envoy_repository와 envoy_tag는 둘 다 있거나 둘 다 없음, sidecar_repository, sidecar_tag, sidecar_args `list[str] | None`, description. 공백만 있는 태그는 422. sidecar_args가 None이면 묶음 기본값.

규칙: 배포가 하나라도 쓰는 릴리스의 PUT은 name과 description만 바꾼다. 다른 열을 바꾸려 하면 409 `"Release is in use; register a new release to change chart or images"`. 기본 지정은 다른 릴리스의 기본을 같은 트랜잭션에서 내린다. 기본 릴리스와 보관된 릴리스는 기본이나 보관 상태로 서로 바꿀 수 없다. 기본 릴리스 보관은 400, 보관된 릴리스를 기본으로 지정하는 것도 400.

- [ ] **Step 1: 실패하는 테스트를 쓴다.** `mock_db`를 쓰는 기존 API 테스트 형식을 따른다. `tests/test_llmd.py`의 픽스처 사용법을 참고한다.

```python
async def test_create_release_fills_sidecar_args_and_warns_on_main(admin_client, db_releases):
    r = await admin_client.post("/api/admin/llmd/releases", json={**BODY, "sidecar_tag": "main", "sidecar_args": None})
    assert r.status_code == 201
    assert r.json()["sidecar_args"][-1] == "--secure-serving=false"
    assert r.json()["warnings"] == ["sidecar"]

async def test_blank_tag_and_unknown_feature_set_rejected(admin_client):
    assert (await admin_client.post("/api/admin/llmd/releases", json={**BODY, "epp_tag": " "})).status_code == 422
    assert (await admin_client.post("/api/admin/llmd/releases", json={**BODY, "feature_set": "x"})).status_code == 422

async def test_in_use_release_only_renames(admin_client, used_release):
    ok = await admin_client.put(f"/api/admin/llmd/releases/{used_release.id}", json={**_as_body(used_release), "name": "renamed"})
    assert ok.status_code == 200
    bad = await admin_client.put(f"/api/admin/llmd/releases/{used_release.id}", json={**_as_body(used_release), "epp_tag": "v9"})
    assert bad.status_code == 409

async def test_default_cannot_be_archived(admin_client, default_release):
    r = await admin_client.post(f"/api/admin/llmd/releases/{default_release.id}/archive", json={"archived": True})
    assert r.status_code == 400

async def test_set_default_moves_flag(admin_client, two_releases):
    a, b = two_releases
    assert (await admin_client.post(f"/api/admin/llmd/releases/{b.id}/default")).status_code == 200
    assert (a.is_default, b.is_default) == (False, True)

async def test_feature_sets(admin_client):
    body = (await admin_client.get("/api/admin/llmd/feature-sets")).json()
    names = {s["name"] for s in body}
    assert names == {"router-v0.9", "router-v1"}
    v1 = next(s for s in body if s["name"] == "router-v1")
    assert {f["key"] for f in v1["features"]} >= {"precise_prefix_cache", "pd_disagg"}

def test_image_tags_and_resolve_rules():
    rel = _release(epp_tag="v1.1.0", envoy_tag="distroless-v1.40.2", sidecar_tag="v1.1.0")
    assert llmd_releases.image_tags(rel, {"epp": " "}, pd=False) == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}
    with pytest.raises(ValueError):
        llmd_releases.image_tags(rel, {"sidecar": "x"}, pd=False)
    assert llmd_releases.moving_tags({"epp": "latest", "sidecar": "v1"}) == ["epp"]
```

`BODY`, `db_releases`, `used_release`, `default_release`, `two_releases`는 테스트 파일 안의 픽스처다. `mock_db.execute`와 `mock_db.get`이 돌려줄 행을 정한다. 보관된 릴리스로 `resolve(for_new=True)`가 400이고 `for_new=False`면 그 릴리스를 돌려주는 테스트도 넣는다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_releases_api.py -q`
Expected: 404 또는 import 오류

- [ ] **Step 3: 서비스와 API를 구현하고 `main.py`에 등록한다**

- [ ] **Step 4: 통과를 확인한다.** 같은 명령, 모두 PASS.

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/services/llmd_releases.py backend/app/api/llmd_releases.py backend/app/main.py backend/tests/test_llmd_releases_api.py
git commit -m "feat(llmd): admin API for llm-d releases and feature sets"
```

---

### Task 6: 라우터 values 렌더러와 router-render API

**Files:**
- Create: `backend/app/services/llmd_render.py`
- Modify: `backend/app/services/llmd_features/__init__.py`의 `normalize_router`에 extra_values 검사 추가, `backend/app/api/serving_recipes.py`에서 `/router-defaults`와 `RouterDefaultsBody`를 지우고 `/router-render` 추가
- Test: `backend/tests/test_llmd_render.py`

**Interfaces:**
- Consumes: Task 2 `render_epp_config`, `EPP_CONFIG_FILE`. Task 5 `images`, `image_tags`.
- Produces:
  - `llmd_render.OWNED_PATHS: tuple[str, ...]`. 값은 `router.modelServers.matchLabels`, `router.modelServers.targetPorts`, `router.modelServers.type`, `router.inferencePool.create`, `router.epp.image`, `router.proxy.image`, `router.proxy.presets.envoy.image`, `router.proxy.configMap.name`, `router.epp.flags.endpoint-selector`, `router.epp.flags.endpoint-target-ports`, `router.epp.flags.pool-name`, `router.epp.flags.pool-namespace`, `router.epp.pluginsConfigFile`, `router.epp.pluginsCustomConfig`.
  - `def parse_extra_values(text: str | None, model_label: str = "model") -> dict`. `pd_serving.parse_router_values`를 쓴다. 비었으면 `{}`.
  - `def check_extra_values(extra: dict) -> None`. 소유 경로 자체나, 그 경로의 앞부분을 매핑이 아닌 값으로 덮으면 `ValueError("extra_values cannot set router.epp.image; the portal owns it")`.
  - `def router_values(*, router: dict, mode: str, release, tags: dict, model_name: str, engine: str, port: int, served_model: str | None) -> dict`
  - `def render_preview(router: dict, *, mode: str, engine: str, release, tags: dict | None = None) -> dict`. `{"values_yaml": str, "epp_config_yaml": str, "feature_set": str, "release_id": str, "warnings": list[str]}`. model_name은 `"model"`, port는 8000.
  - API `POST /api/admin/serving-recipes/router-render`. 본문 `{"router": dict | None, "serving_mode": str, "engine": str, "llmd_release_id": str | None}`. 응답은 `render_preview` 결과. `ValueError`는 400.

`router_values` 단계는 스펙 순서 그대로다.
1. 묶음 뼈대. 일반 모드는 지금 `aggregated_router.defaults()`의 epp와 proxy 블록에서 이미지를 뺀 것이다. `ha_mode`가 False인 묶음은 `haMode`를 넣지 않는다. P/D는 지금 `default_llmd_values(serving_mode="pd")`의 모양이다.
2. 레시피 `router.epp`의 replicas와 resources, `router.proxy`의 resources.
3. `router.epp.pluginsConfigFile = EPP_CONFIG_FILE[mode]`, `pluginsCustomConfig = {그 파일: render_epp_config(...)}`.
4. EPP 이미지, Envoy가 있으면 `router.proxy.presets.envoy.image`. P/D도 Envoy 이미지를 넣는다.
5. `parse_extra_values(router["extra_values"], model_label(model_name))`를 deep_merge.
6. `modelServers`의 matchLabels `{LABEL_LLMD_MODEL: model_label(model_name)}`, targetPorts `[{"number": port}]`, type engine. `inferencePool.create = False`. EPP와 Envoy 이미지를 다시 덮는다.

Envoy ConfigMap 이름은 Argo 릴리스 이름을 아는 `aggregated_router.stack_for`가 이 결과에 `_scope_envoy_config`로 넣는다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
def test_router_values_aggregated_v11(release_v11):
    router = llmd_features.default_router("aggregated", "router-v1")
    v = llmd_render.router_values(router=router, mode="aggregated", release=release_v11,
                                  tags=llmd_releases.image_tags(release_v11, None, pd=False),
                                  model_name="Qwen/Qwen3", engine="vllm", port=8100, served_model="qwen")
    r = v["router"]
    assert r["epp"]["image"] == {"registry": "ghcr.io", "repository": "llm-d/llm-d-router-endpoint-picker", "tag": "v1.1.0", "pullPolicy": "IfNotPresent"}
    assert r["proxy"]["presets"]["envoy"]["image"] == "docker.io/envoyproxy/envoy:distroless-v1.40.2"
    assert r["modelServers"] == {"type": "vllm", "matchLabels": {LABEL_LLMD_MODEL: model_label("Qwen/Qwen3")}, "targetPorts": [{"number": 8100}]}
    assert r["inferencePool"] == {"create": False} and r["epp"]["haMode"] == "all-active"
    assert r["epp"]["pluginsConfigFile"] == "epp-config.yaml"


def test_v10_and_v11_differ_only_in_images(release_v10, release_v11):
    def render(rel):
        return llmd_render.router_values(router=llmd_features.default_router("pd", "router-v1"), mode="pd", release=rel,
                                         tags=llmd_releases.image_tags(rel, None, pd=True), model_name="m",
                                         engine="vllm", port=8000, served_model="m")
    a, b = render(release_v10), render(release_v11)
    assert a["router"]["epp"]["pluginsCustomConfig"] == b["router"]["epp"]["pluginsCustomConfig"]
    assert a["router"]["epp"]["image"]["tag"] != b["router"]["epp"]["image"]["tag"]


def test_deploy_tags_override_release(release_v11):
    tags = llmd_releases.image_tags(release_v11, {"epp": "v1.1.1"}, pd=False)
    v = llmd_render.router_values(router=llmd_features.default_router("aggregated", "router-v1"), mode="aggregated",
                                  release=release_v11, tags=tags, model_name="m", engine="vllm", port=8000, served_model="m")
    assert v["router"]["epp"]["image"]["tag"] == "v1.1.1"


def test_extra_values_merge_and_cannot_beat_owned_keys(release_v11):
    router = llmd_features.default_router("aggregated", "router-v1")
    router["extra_values"] = "router:\n  epp:\n    tolerations: [{key: gpu}]\n"
    v = llmd_render.router_values(router=router, mode="aggregated", release=release_v11, tags={"epp": "v1.1.0", "envoy": "x"},
                                  model_name="m", engine="vllm", port=8000, served_model="m")
    assert v["router"]["epp"]["tolerations"] == [{"key": "gpu"}]


@pytest.mark.parametrize("extra", [
    "router: {epp: {image: {tag: x}}}",
    "router: {modelServers: {matchLabels: {a: b}}}",
    "router: {modelServers: x}",
    "router: {epp: {pluginsCustomConfig: {a: b}}}",
    "router: {epp: {flags: {pool-name: x}}}",
])
def test_owned_paths_rejected(extra):
    router = {**llmd_features.default_router("aggregated", "router-v1"), "extra_values": extra}
    with pytest.raises(ValueError, match="owns"):
        llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")


def test_extra_values_must_be_a_mapping():
    router = {**llmd_features.default_router("aggregated", "router-v1"), "extra_values": "- a\n- b"}
    with pytest.raises(ValueError, match="mapping"):
        llmd_features.normalize_router(router, mode="aggregated", engine="vllm", feature_set="router-v1")


async def test_router_render_api(admin_client, default_release_v11):
    r = await admin_client.post("/api/admin/serving-recipes/router-render",
                                json={"router": None, "serving_mode": "pd", "engine": "vllm"})
    assert r.status_code == 200
    body = r.json()
    assert body["feature_set"] == "router-v1" and "pd-config.yaml" in body["values_yaml"]
    assert body["epp_config_yaml"].startswith("apiVersion: llm-d.ai/v1\n")
    bad = await admin_client.post("/api/admin/serving-recipes/router-render",
                                  json={"router": {"features": {"nope": {}}}, "serving_mode": "pd", "engine": "vllm"})
    assert bad.status_code == 400
```

`release_v10`, `release_v11`은 시드 값을 가진 `CustomLlmdRelease` 객체를 만드는 픽스처다. `default_release_v11`은 `llmd_releases.default_release`를 monkeypatch한다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_render.py -q`
Expected: `ModuleNotFoundError: app.services.llmd_render`

- [ ] **Step 3: 렌더러와 API를 구현한다.** `/router-defaults`를 쓰던 테스트는 이 Task에서 `/router-render`로 바꾸거나 지운다.

- [ ] **Step 4: 통과를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_render.py tests/test_llmd_features.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/services/llmd_render.py backend/app/services/llmd_features backend/app/api/serving_recipes.py backend/tests
git commit -m "feat(llmd): render router values from release, features and extra values"
```

---

### Task 7: 레시피 router 열 저장 규칙

**Files:**
- Modify: `backend/app/api/serving_recipes.py` (`RecipeBody`, create, update, `_serialize`, `/preview`), `backend/app/services/pd_serving.py` (`PdRouter`, `PdConfig`), `backend/app/services/recipe_reapply.py` (`RECIPE_FIELDS`), `backend/app/services/aggregated_router.py` (`RouterOption`, `validate_config` 삭제)
- Test: `backend/tests/test_recipe_router.py`, 기존 `test_serving_recipes.py`, `test_pd_api.py`, `test_recipe_preview.py`에서 `aggregated_router`와 옛 `pd_config.router` 키를 쓰는 곳을 고친다

**Interfaces:**
- Consumes: Task 1 `normalize_router`, Task 3 `apply_serving_requirements`, Task 5 `default_release`, Task 6 `render_preview`.
- Produces:
  - `RecipeBody.router: dict | None = None`. `aggregated_router` 필드는 없다.
  - `async def _normalize_recipe_router(db, body: RecipeBody) -> None` in `serving_recipes.py`. 기본 릴리스의 묶음으로 `normalize_router`, 그다음 `apply_serving_requirements(body, body.router)`. `ValueError`는 400.
  - `_serialize` 결과에 `"router"`가 있고 `"aggregated_router"`가 없다.
  - `PdRouter`는 `ingress_class`만 갖고 `model_config = ConfigDict(extra="forbid")`. `PdConfig.sidecar_image`는 없다. 디코드 `sidecar` 스펙의 `image` 키도 없앤다.
  - `recipe_reapply.RECIPE_FIELDS`에 `"router"`.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
async def test_saving_recipe_without_router_stores_mode_default(admin_client, default_release_v11, saved):
    r = await admin_client.post("/api/admin/serving-recipes", json={**RECIPE, "serving_mode": "aggregated"})
    assert r.status_code == 201
    assert r.json()["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    assert "aggregated_router" not in r.json()


async def test_pd_recipe_forces_pd_disagg(admin_client, default_release_v11):
    body = {**PD_RECIPE, "router": {"features": {"prefix_affinity": {"peak_prefill_throughput": 1}}}}
    assert (await admin_client.post("/api/admin/serving-recipes", json=body)).status_code == 400


async def test_precise_recipe_gets_kv_events(admin_client, default_release_v11):
    body = {**RECIPE, "router": {"features": {"load_balance": {}, "prefix_cache": {}, "precise_prefix_cache": {}}}}
    r = await admin_client.post("/api/admin/serving-recipes", json=body)
    assert r.status_code == 201
    assert r.json()["runtime"]["kv_events"]["endpoint"] == "tcp://*:5556"
    assert r.json()["engine_args"]["block-size"] == 64


async def test_old_router_keys_are_rejected(admin_client, default_release_v11):
    body = {**PD_RECIPE, "pd_config": {**PD_RECIPE["pd_config"], "router": {"values_yaml": "router: {}"}}}
    assert (await admin_client.post("/api/admin/serving-recipes", json=body)).status_code in (400, 422)
    assert (await admin_client.post("/api/admin/serving-recipes", json={**RECIPE, "aggregated_router": {}})).status_code == 422


async def test_advanced_keeps_feature_rules(admin_client, default_release_v11):
    router = {"features": {"load_balance": {}, "prefix_affinity": {"peak_prefill_throughput": 1}},
              "epp": {"replicas": 2},
              "advanced": {"feature_set": "router-v1", "epp_config": "kind: EndpointPickerConfig"}}
    assert (await admin_client.post("/api/admin/serving-recipes", json={**RECIPE, "router": router})).status_code == 400


def test_reapply_copies_router():
    assert "router" in recipe_reapply.RECIPE_FIELDS
```

`RecipeBody`에 `model_config = ConfigDict(extra="forbid")`가 없으면 `aggregated_router`를 보낸 요청이 조용히 통과한다. 이 Task에서 `RecipeBody`도 `extra="forbid"`로 바꾸고, 그 때문에 깨지는 기존 테스트 본문을 고친다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_recipe_router.py -q`
Expected: FAIL

- [ ] **Step 3: 구현한다.** 레시피 `/preview`의 `router_images`는 기본 릴리스와 `render_preview`에서 계산한다.

- [ ] **Step 4: 관련 테스트를 모두 돌린다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_recipe_router.py tests/test_serving_recipes.py tests/test_pd_api.py tests/test_recipe_preview.py tests/test_pd_serving.py tests/test_kv_events.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app backend/tests
git commit -m "feat(recipes): store the router as features on the recipe"
```

---

### Task 8: 배포 흐름. 일반 배포는 항상 라우터, 릴리스와 태그 선택

**Files:**
- Modify: `backend/app/api/model_deployments.py` (`CreateDeploymentRequest`, `_inherit_recipe_router`를 `_resolve_router`로 교체, `prepare_deployment`, `create_deployment`, `preview_deployment_registration`, `_attach_router`, `_serialize`, `build_all` 호출부), `backend/app/services/aggregated_router.py`, `backend/app/services/pd_router.py`, `backend/app/services/pd_serving.py` (`sidecar_container`, `sidecar_image_for`), `backend/app/services/model_deployment_manifests.py` (`build_all`), `backend/app/services/llmd_manifests.py` (`DEFAULT_*` 상수 사용처), `backend/app/services/llmd_stacks.py` (`apply_stack`)
- Test: `backend/tests/test_deploy_llmd_release.py`, 기존 `test_aggregated_router.py`, `test_pd_api.py`, `test_storage_recipes_deployments.py`를 새 요청 형태로 고친다

**Interfaces:**
- Consumes: Task 5 `resolve`, `image_tags`, `images`, `sidecar_for`. Task 6 `router_values`. Task 1 `check_release`, `default_router`.
- Produces:
  - `CreateDeploymentRequest.router: dict | None = None`, `llmd_release_id: str | None = None`, `llmd_image_tags: dict[str, str] | None = None`. `aggregated_router` 없음.
  - `async def _resolve_router(db, body) -> tuple[dict, CustomLlmdRelease, dict]` in `model_deployments.py`. 레시피가 있으면 레시피의 `router`, 없으면 `body.router`, 그것도 없으면 `default_router(mode, release.feature_set)`. `resolve(for_new=True)`, `image_tags`, `check_release`, `normalize_router`. `ValueError`는 400.
  - `aggregated_router.enabled(dep) -> bool`: P/D가 아니고 `llmd_release_id`가 있을 때 True.
  - `aggregated_router.stack_for(dep, release, *, validate_targets=True) -> CustomLlmdStack`. values는 `llmd_render.router_values`, 차트와 epp 열은 릴리스에서, `stack.llmd_release_id = release.id`.
  - `async def aggregated_router.prepare(db, dep, *, rerender: bool = False) -> CustomLlmdStack`. 릴리스는 `dep.llmd_release_id`로 읽는다. `rerender=False`인 기존 스택은 지금처럼 `router.modelServers`만 고친다. `rerender=True`는 helm_values, values_snapshot, 차트, epp 열, `llmd_release_id`를 새 렌더링으로 바꾼다.
  - `llmd_stacks.apply_stack(db, stack, *, verb: str = "apply", ingress: bool = True) -> None`. `ingress=False`면 Application만 적용하고 라우터 Ingress와 direct 쌍은 만들지 않는다.
  - `async def aggregated_router.sync(db, dep, *, reserved=None, ingress: bool = True)`. `ingress`를 `apply_stack`에 넘긴다.
  - `async def pd_router.stack_values(db, dep) -> tuple[dict, CustomLlmdRelease]`. `_attach_router`와 검증이 쓴다. `pd_router.router_values`, `rendered_router_values`, `router_chart`, `default_values_yaml`, `epp_image`는 지운다.
  - `build_all(dep, *, sidecar_image: str | None = None, sidecar_args: list[str] | None = None, owner: str = OWNER) -> list[dict]`. 일반 배포의 모델 Ingress는 `not aggregated_router.enabled(dep) or dep.router_cutover_pending`일 때만 만든다.
  - `pd_serving.sidecar_container(image: str, spec: dict | None = None, default_args: list[str] | None = None) -> dict`. 레시피의 `decode.sidecar.args`가 있으면 그것, 없으면 `default_args`, 그것도 없으면 `SIDECAR_ARGS`.
  - 배포 직렬화에 `router`, `llmd_release_id`, `llmd_image_tags`, `router_cutover_pending`. 릴리스 이름은 직렬화하지 않는다. `_serialize`가 동기 함수라서 관계를 읽지 않고, 화면이 `useLlmdReleases` 목록으로 이름을 찾는다.
  - `aggregated_router.DEFAULT_CHART_VERSION`, `DEFAULT_ENVOY_IMAGE`, `defaults()`는 지운다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
async def test_aggregated_deploy_always_gets_router(admin_client, default_release_v11, k8s_mock):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": None})
    assert r.status_code == 201
    dep = r.json()
    assert dep["llmd_release_id"] == str(default_release_v11.id)
    assert dep["llmd_image_tags"] == {"epp": "v1.1.0", "envoy": "distroless-v1.40.2"}
    assert dep["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    applied = k8s_mock.create_or_patch.await_args.args[1]
    assert not any(o["kind"] == "Ingress" for o in applied)


async def test_recipe_router_wins_over_body(admin_client, default_release_v11, recipe_with_no_hit_lru):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(recipe_with_no_hit_lru.id),
                                                                "router": {"features": {"load_balance": {}}}})
    assert r.json()["router"]["features"]["prefix_cache"]["no_hit_lru"] is True


@pytest.mark.parametrize("release_fixture,status", [("archived_release", 400), ("release_v09", 400)])
async def test_incompatible_release_rejected(admin_client, request, release_fixture, status, precise_recipe):
    rel = request.getfixturevalue(release_fixture)
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(precise_recipe.id),
                                                                "llmd_release_id": str(rel.id)})
    assert r.status_code == status


async def test_advanced_feature_set_mismatch_rejected(admin_client, release_v09, advanced_v1_recipe):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "recipe_id": str(advanced_v1_recipe.id),
                                                                "llmd_release_id": str(release_v09.id)})
    assert r.status_code == 400 and "router-v1" in r.text


async def test_pd_sidecar_from_release(admin_client, env_release_v09, k8s_mock):
    r = await admin_client.post("/api/model-deployments", json={**PD_DEPLOY, "llmd_release_id": str(env_release_v09.id),
                                                                "llmd_image_tags": {"sidecar": "v0.9.1"}})
    assert r.status_code == 201
    decode = next(o for o in k8s_mock.create_or_patch.await_args.args[1] if o["metadata"]["name"].endswith("decode"))
    sidecar = next(c for c in decode["spec"]["template"]["spec"]["initContainers"] if c["name"] == "routing-proxy")
    assert sidecar["image"].endswith(":v0.9.1")
    assert sidecar["args"] == ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]


async def test_sidecar_tag_on_aggregated_rejected(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments", json={**DEPLOY, "llmd_image_tags": {"sidecar": "x"}})
    assert r.status_code in (400, 422)


async def test_registration_preview_routes_through_router(admin_client, default_release_v11):
    r = await admin_client.post("/api/model-deployments/registration-preview", json=DEPLOY)
    assert r.json()["routing"]["mode"] == "llm-d"
```

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_deploy_llmd_release.py -q`
Expected: FAIL

- [ ] **Step 3: 구현한다.** `settings.llmd_sidecar_image`를 `build_all`에 넘기던 호출부를 `await llmd_releases.sidecar_for(db, dep)`로 모두 바꾼다. `grep -rn "llmd_sidecar_image\|aggregated_router\b" backend/app`이 설정 정의와 마이그레이션 말고는 아무것도 찾지 않아야 한다.

- [ ] **Step 4: 관련 테스트를 모두 돌린다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_deploy_llmd_release.py tests/test_aggregated_router.py tests/test_pd_api.py tests/test_pd_serving.py tests/test_storage_recipes_deployments.py tests/test_deployment_registration_api.py tests/test_llmd_manifests.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app backend/tests
git commit -m "feat(deploy): every deployment gets an llm-d router from a chosen release"
```

---

### Task 9: 배포 수정과 레시피 다시 적용의 다시 렌더링

**Files:**
- Modify: `backend/app/api/model_deployments.py` (`UpdateDeploymentRequest`, `_apply_update`, `reapply_recipe`, `recipe-diff`, `/router/retry`)
- Test: `backend/tests/test_deployment_router_rerender.py`

**Interfaces:**
- Consumes: Task 8 `prepare(rerender=)`, `pd_router.stack_values`, `_resolve_router` 일부.
- Produces:
  - `UpdateDeploymentRequest.llmd_release_id: str | None`, `llmd_image_tags: dict[str, str] | None`.
  - `def _router_needs_rerender(dep, updates: dict) -> bool`. `llmd_release_id`나 `llmd_image_tags`가 바뀌었거나 `router`가 바뀌었을 때 True.
  - 다시 렌더링하면 일반은 `prepare(rerender=True)`와 `sync`, P/D는 `pd_router.stack_values`로 스택의 helm_values와 values_snapshot과 차트와 epp 열을 바꾸고 `apply_stack`.
  - 릴리스를 바꿀 때만 `resolve(for_new=True)`. 같은 릴리스면 보관되었어도 통과.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
async def test_plain_edit_keeps_stack_values(admin_client, routed_dep, stack_of):
    before = copy.deepcopy(stack_of(routed_dep).values_snapshot)
    r = await admin_client.put(f"/api/model-deployments/{routed_dep.id}", json={"replicas": 2})
    assert r.status_code == 200
    after = stack_of(routed_dep).values_snapshot
    assert {k: v for k, v in after["router"].items() if k != "modelServers"} == \
           {k: v for k, v in before["router"].items() if k != "modelServers"}


async def test_tag_change_rerenders(admin_client, routed_dep, stack_of):
    r = await admin_client.put(f"/api/model-deployments/{routed_dep.id}", json={"llmd_image_tags": {"epp": "v1.1.1"}})
    assert r.status_code == 200
    assert stack_of(routed_dep).values_snapshot["router"]["epp"]["image"]["tag"] == "v1.1.1"


async def test_release_change_rerenders_chart(admin_client, routed_dep, release_v10, stack_of):
    await admin_client.put(f"/api/model-deployments/{routed_dep.id}", json={"llmd_release_id": str(release_v10.id)})
    assert stack_of(routed_dep).chart_version == "v1.0.0"


async def test_edit_on_archived_release_still_works(admin_client, dep_on_archived_release):
    r = await admin_client.put(f"/api/model-deployments/{dep_on_archived_release.id}", json={"replicas": 3})
    assert r.status_code == 200


async def test_switch_to_archived_release_rejected(admin_client, routed_dep, archived_release):
    r = await admin_client.put(f"/api/model-deployments/{routed_dep.id}", json={"llmd_release_id": str(archived_release.id)})
    assert r.status_code == 400


async def test_reapply_with_new_features_rerenders(admin_client, routed_dep, recipe_now_no_hit_lru, stack_of):
    r = await admin_client.post(f"/api/model-deployments/{routed_dep.id}/reapply", json={})
    assert r.status_code == 200
    assert "no-hit-lru-scorer" in stack_of(routed_dep).values_snapshot["router"]["epp"]["pluginsCustomConfig"]["epp-config.yaml"]
```

`routed_dep`, `stack_of` 등은 `tests/test_aggregated_router.py`와 `tests/test_deployment_reapply.py`의 `_row`, `_recipe` 도우미를 써서 만든다. 다시 적용의 본문 모양은 기존 `test_deployment_reapply.py`를 따른다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_deployment_router_rerender.py -q`
Expected: FAIL

- [ ] **Step 3: 구현한다**

- [ ] **Step 4: 관련 테스트를 돌린다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_deployment_router_rerender.py tests/test_deployment_reapply.py tests/test_aggregated_router.py tests/test_live_changes_apply.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app backend/tests
git commit -m "feat(deploy): re-render the router only on release, tag or recipe changes"
```

---

### Task 10: 팀 운영자, MCP, 레시피 검증

**Files:**
- Modify: `backend/app/api/serving_access.py`, `backend/app/mcp/serving.py`, `backend/app/api/recipe_deployment.py` (`deploy_body`), `backend/app/services/validation_protocol.py` (`ValidationCreate`), `backend/app/api/recipe_validations.py` (`create_validation`), `backend/app/services/validation_runtime.py`, `backend/app/services/recipe_validation_marks.py`
- Test: `backend/tests/test_llmd_release_flows.py`, 기존 `test_serving_access.py`, `test_mcp_tools.py`, `test_recipe_validations.py`, `test_validation_runtime_stability.py`를 고친다

**Interfaces:**
- Consumes: Task 5 `resolve`, `default_release`. Task 8 `prepare`, `pd_router.stack_values`.
- Produces:
  - `ValidationCreate.llmd_release_id: str | None = None`. 생성 시 `resolve(for_new=True)`로 확인하고 `CustomRecipeValidation.llmd_release_id`에 저장한다.
  - 검증 후보 배포 행은 그 릴리스와 릴리스 태그, 레시피 스냅샷의 `router`를 가진다. 일반 후보도 항상 `aggregated_router.prepare` 후 `validation_private = True`.
  - `validation_marks`가 돌려주는 마크 dict에 `"llmd_release_id"`.
  - `deploy_body`, 팀 운영자 배포, MCP 배포는 `llmd_release_id`를 보내지 않고 `aggregated_router`도 보내지 않는다. 서버가 기본 릴리스를 쓴다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
def test_deploy_body_has_no_legacy_router(recipe):
    body = recipe_deployment.deploy_body(recipe, **DEPLOY_ARGS)
    assert "aggregated_router" not in body and "llmd_release_id" not in body


async def test_team_operator_deploy_uses_default_release(operator_client, default_release_v11, team_recipe):
    r = await operator_client.post(TEAM_DEPLOY_URL, json=TEAM_DEPLOY)
    assert r.json()["llmd_release_id"] == str(default_release_v11.id)


async def test_validation_records_release_and_creates_private_router(admin_client, release_v10, validation_body, db_capture):
    r = await admin_client.post("/api/admin/recipe-validations", json={**validation_body, "llmd_release_id": str(release_v10.id)})
    assert r.status_code == 201
    assert db_capture.validation.llmd_release_id == release_v10.id


async def test_validation_mark_carries_release(db_with_passed_validation):
    marks = await validation_marks(db_with_passed_validation.db, [db_with_passed_validation.recipe])
    assert marks[db_with_passed_validation.recipe.id]["llmd_release_id"] == str(db_with_passed_validation.release.id)


async def test_aggregated_candidate_gets_private_router(candidate_runtime):
    dep = await candidate_runtime.materialize(aggregated=True)
    assert dep.router_stack_id is not None and candidate_runtime.stack.validation_private is True
```

검증 API 경로와 MCP 도구 이름은 기존 테스트 파일에서 그대로 가져온다. `prefix_cache` 실험이 라우터를 거치지 않는 `validation_runtime`의 분기는 바꾸지 않고, 기존 테스트가 그대로 통과하는 것으로 확인한다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_release_flows.py -q`
Expected: FAIL

- [ ] **Step 3: 구현한다**

- [ ] **Step 4: 관련 테스트를 돌린다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_release_flows.py tests/test_serving_access.py tests/test_mcp_tools.py tests/test_mcp_serving_recovery.py tests/test_recipe_validations.py tests/test_validation_runtime_stability.py tests/test_self_serving_bench.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app backend/tests
git commit -m "feat(llmd): default release for operator and MCP deploys, release on validations"
```

---

### Task 11: 기존 라우터 설정을 옮기는 마이그레이션

**Files:**
- Create: `backend/migrations/versions/074_llmd_router_backfill.py`
- Test: `backend/tests/test_llmd_router_migration.py`

**Interfaces:**
- Consumes: Task 4의 표와 시드.
- Produces, 모두 마이그레이션 파일 안의 순수 함수:
  - `_AGG_DEFAULT_VALUES: dict`. 지금 `aggregated_router.defaults()` 결과를 이미지를 뺀 채 고정한 사본.
  - `_PD_DEFAULT_VALUES: dict`와 `_PD_TEMPLATE: str`. 지금 `default_llmd_values(serving_mode="pd")`와 `PD_EPP_CONFIG_TEMPLATE`의 사본.
  - `convert_router(mode: str, aggregated_router: dict | None, pd_router: dict | None) -> tuple[dict, dict]`. (새 `router`, 고정값 dict). 고정값 키는 `chart_repo`, `chart_name`, `chart_version`, `epp_registry`, `epp_repository`, `epp_tag`, `envoy_image`.
  - `sidecar_pin(pd_config: dict | None) -> str | None`. `pd_config.sidecar_image`나 `pd_config.decode.sidecar.image`.
  - `strip_legacy(pd_config: dict | None) -> dict | None`. `router`에서 `ingress_class` 말고 모두 지우고 `sidecar_image`와 `decode.sidecar.image`를 지운다.
  - `release_key(pins: dict, sidecar: str | None, env: Mapping[str, str]) -> tuple`. 시드 릴리스와 비교할 열 묶음.
  - `stack_release_key(stack_row: dict, dep_pd_config: dict | None, env) -> tuple`. 스택의 차트 열과 `values_snapshot` 안의 EPP와 Envoy 이미지로 만든 키. 차트 열이 비어 있으면 환경 변수 값이다.

`convert_router` 규칙은 스펙 "기존 데이터 옮기기" 3번 그대로다.
- 일반 모드이고 `aggregated_router`가 None이거나 values_yaml이 없으면 일반 기본 기능.
- P/D이고 values_yaml이 없으면 `pd_disagg`와 `prefix_affinity`. `peak_prefill_throughput`, `prefix_tokens_to_match`를 옮기고 `epp_replicas`는 `router.epp.replicas`.
- values_yaml이 있으면 `{{model_name}}`을 `model`로 바꿔 파싱한다. 이미지 키를 고정값으로 빼고, `router.epp.replicas`와 `resources`, `router.proxy.resources`는 `router.epp`, `router.proxy`로 옮긴다. P/D는 `pluginsCustomConfig`의 설정을 `_PD_TEMPLATE`로 만든 설정과 비교해 피크와 토큰 값만 다르면 기능 값으로 옮긴다. 일반은 `pluginsConfigFile`이 없으면 기본 기능이다. 그 밖의 플러그인 설정은 `advanced = {"feature_set": 고정값 차트 버전으로 정한 묶음, "epp_config": 그 YAML}`. 나머지 키는 기본값 사본과 비교해 다른 것만, 포털 소유 키를 빼고 `extra_values` YAML로 쓴다.

마이그레이션 순서:
1. 백업 표 `custom_llmd_router_backup(table_name text, row_id uuid, aggregated_router jsonb, pd_config jsonb, primary key(table_name, row_id))`에 레시피와 배포의 옛 값을 넣는다.
2. 레시피마다 `convert_router`. 고정값이나 사이드카 고정값이 시드와 다르면 `migrated-<n>` 이름, 보관 안 됨, 기본 아님, 설명 `Pins migrated from recipes and deployments`인 릴리스를 만들어 재사용한다. 레시피에는 릴리스 열이 없으므로 레시피의 고정값 릴리스는 만들기만 한다.
3. 배포마다 `router`를 채운다. 라우터 스택이 있는 배포는 `stack_release_key`로 릴리스를 찾거나 만들어 `llmd_release_id`에 넣고 실제 태그를 `llmd_image_tags`에 넣는다. P/D 배포의 사이드카 태그는 `sidecar_pin` 또는 환경 변수 사이드카다. 라우터가 없는 일반 배포는 `llmd_release_id`를 비운다.
4. 스택의 `llmd_release_id`. 배포가 가진 스택은 그 배포의 릴리스, 독립 스택은 차트 버전과 EPP 태그가 같은 릴리스, 없으면 비운다.
5. `strip_legacy`로 `pd_config`를 정리하고 레시피와 배포의 `aggregated_router` 열을 지운다.

downgrade는 `aggregated_router` 열을 다시 만들고 백업 표에서 `aggregated_router`와 `pd_config`를 되돌린 뒤 `router`, `llmd_release_id`, `llmd_image_tags`, 스택 `llmd_release_id`를 비우고, `created_by = 'migration'`이고 이름이 `migrated-`로 시작하는 릴리스와 백업 표를 지운다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
m = _load("074_llmd_router_backfill.py")


def test_aggregated_without_router_gets_default_features():
    router, pins = m.convert_router("aggregated", None, None)
    assert router["features"].keys() == {"load_balance", "prefix_cache"} and pins == {}


def test_old_structured_pd_fields():
    router, pins = m.convert_router("pd", None, {"peak_prefill_throughput": 20000, "prefix_tokens_to_match": 4096, "epp_replicas": 1})
    assert router["features"]["prefix_affinity"]["peak_prefill_throughput"] == 20000
    assert router["features"]["prefix_affinity"]["max_prefix_tokens_to_match"] == 4096
    assert router["epp"]["replicas"] == 1 and router["advanced"] is None


def test_default_like_values_yaml_becomes_features():
    text = DEFAULT_PD_VALUES_YAML  # 지금 pd_router.default_values_yaml()로 만든 문자열을 테스트 파일에 고정
    router, _ = m.convert_router("pd", None, {"values_yaml": text})
    assert router["advanced"] is None and router["extra_values"] is None


def test_edited_plugins_go_to_advanced():
    text = DEFAULT_PD_VALUES_YAML.replace("token-load-scorer", "queue-scorer")
    router, _ = m.convert_router("pd", None, {"values_yaml": text})
    assert router["advanced"]["feature_set"] == "router-v0.9" and "queue-scorer" in router["advanced"]["epp_config"]


def test_non_plugin_keys_go_to_extra_values():
    values = yaml.safe_load(DEFAULT_AGG_VALUES_YAML)
    values["router"]["epp"]["tolerations"] = [{"key": "gpu"}]
    router, _ = m.convert_router("aggregated", {"values_yaml": yaml.safe_dump(values)}, None)
    assert router["advanced"] is None
    assert yaml.safe_load(router["extra_values"]) == {"router": {"epp": {"tolerations": [{"key": "gpu"}]}}}


def test_pins_are_collected_and_removed():
    text = "router:\n  epp:\n    image: {registry: mirror, repository: epp, tag: v1.0.0}\n  proxy:\n    presets: {envoy: {image: mirror/envoy:v1.33.2}}\n"
    router, pins = m.convert_router("aggregated", {"values_yaml": text, "chart_version": "v1.0.0"}, None)
    assert pins == {"chart_version": "v1.0.0", "epp_registry": "mirror", "epp_repository": "epp", "epp_tag": "v1.0.0",
                    "envoy_image": "mirror/envoy:v1.33.2"}
    assert router["extra_values"] is None


def test_strip_legacy_keeps_ingress_class():
    pd = {"router": {"ingress_class": "nginx", "values_yaml": "x", "epp_tag": "v"}, "sidecar_image": "s",
          "decode": {"sidecar": {"image": "s", "args": ["--a"]}}}
    assert m.strip_legacy(pd) == {"router": {"ingress_class": "nginx"}, "decode": {"sidecar": {"args": ["--a"]}}}


def test_pd_manifests_unchanged_on_env_release(pd_row):
    before = build_all(pd_row, sidecar_image="ghcr.io/llm-d/llm-d-router-disagg-sidecar:main")
    env = {r["name"]: r for r in _load("073_llmd_releases.py").seed_rows({})}["env-v0.9.0"]
    after = build_all(pd_row, sidecar_image=f"{env['sidecar_repository']}:{env['sidecar_tag']}", sidecar_args=env["sidecar_args"])
    assert before == after
```

`DEFAULT_PD_VALUES_YAML`과 `DEFAULT_AGG_VALUES_YAML`은 커밋 `b0bfdae`의 `/api/admin/serving-recipes/router-defaults`가 각 모드에 돌려주던 `values_yaml`이다. 그 함수들은 Task 8에서 지워지므로, `git archive b0bfdae backend | tar -x -C <스크래치 폴더>`로 꺼낸 사본에서 같은 가상환경으로 함수를 불러 출력하고 테스트 파일에 문자열로 고정한다.

`test_pd_manifests_unchanged_on_env_release`의 `before`는 Task 8 전의 `build_all` 동작과 같아야 한다. Task 8의 `sidecar_args`가 None일 때 `SIDECAR_ARGS`를 쓰므로 그 상태가 마이그레이션 전 동작이다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_router_migration.py -q`
Expected: `FileNotFoundError` 또는 `AttributeError`

- [ ] **Step 3: 마이그레이션 074를 구현한다.** `down_revision = "073_llmd_releases"`.

- [ ] **Step 4: 단위 테스트와 실제 Postgres를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd_router_migration.py -q`
Expected: 모두 PASS

그다음 pgserver 임시 Postgres에서 `alembic upgrade 072_deployment_litellm_wanted`, 아래 여섯 행을 SQL로 넣기, `alembic upgrade head`, 결과 확인, `alembic downgrade 072_deployment_litellm_wanted`, 옛 값이 되돌아왔는지 확인, `alembic upgrade head` 순서로 돌린다.
- 라우터 없는 일반 레시피, 기본값 values_yaml인 P/D 레시피, 플러그인을 고친 P/D 레시피, 미러 이미지 고정값이 있는 일반 레시피.
- 라우터 스택이 있는 일반 배포와 그 스택, 라우터 없는 일반 배포.

기대 결과: 고정값 레시피 때문에 `migrated-1` 릴리스가 생긴다. 라우터 없는 배포의 `llmd_release_id`는 null이다. downgrade 뒤 `aggregated_router`와 `pd_config`가 넣은 값과 같다. 로컬 DB `litellm_portal_main`에는 실행하지 않는다.

- [ ] **Step 5: 커밋한다**

```bash
git add backend/migrations/versions/074_llmd_router_backfill.py backend/tests/test_llmd_router_migration.py
git commit -m "feat(llmd): migrate recipe and deployment routers to features and releases"
```

---

### Task 12: llm-d 전환과 Ingress 교체

**Files:**
- Modify: `backend/app/api/model_deployments.py` (전환 엔드포인트, `_apply_update`의 전환 연결, 삭제 경로), `backend/app/jobs/reconcile_deployments.py`
- Test: `backend/tests/test_router_convert.py`

**Interfaces:**
- Consumes: Task 8 `prepare(rerender=True)`, `sync(ingress=False)`, `apply_stack(ingress=)`, `build_all`의 Ingress 규칙. Task 5 `resolve`, `image_tags`.
- Produces:
  - `POST /api/model-deployments/{id}/router/convert`. 본문 `{"llmd_release_id": str | None, "llmd_image_tags": dict | None}`. P/D면 400, 이미 라우터가 있거나 전환 중이면 409, 레시피 기능에 `serving_change`가 있으면 400 `"This recipe's router needs serving changes; reapply the recipe to move this deployment to llm-d"`. 성공하면 router 복사, 릴리스와 태그 기록, `router_cutover_pending = True`, `prepare(rerender=True)`와 `sync(ingress=False)`. 응답은 직렬화된 배포.
  - `async def _convert_core(db, dep, release_id, tags, user) -> list[str]` in `model_deployments.py`. 엔드포인트와 `_apply_update`가 함께 쓴다. 경고 목록을 돌려준다.
  - `async def _cutover_router(db, dep) -> None` in `reconcile_deployments.py`. `router_cutover_pending`이고 `router_apply_error`가 없고 스택이 Synced이면서 Healthy일 때만 동작한다. 모델 Ingress를 `k8s.delete(ns, {"ingress": <모델 Ingress 이름>})`로 지우고 `create_or_patch(ns, [llmd_stacks.ingress_for(stack)])`. 만들기에 실패하면 `build_ingress(dep)`를 다시 만들고 `router_apply_error`에 오류를 쓰고 `RouterCutoverFailed` 이벤트를 남긴다. 성공하면 `router_cutover_pending = False`와 `RouterCutover` 이벤트.
  - `/router/retry`는 `router_apply_error`를 지워서 다음 주기에 교체를 다시 시도하게 한다.
  - `_apply_update`: 일반 배포이고 `llmd_release_id`가 없으면 매니페스트 적용 뒤 `_convert_core`를 부른다. 레시피에 `serving_change` 기능이 있으면 전환하지 않고 응답 `warnings`에 위의 안내 문구를 넣는다. 레시피가 없으면 일반 기본 기능을 쓴다.
  - 전환 중인 배포를 삭제하면 스택, 라우터 Ingress, 모델 Ingress를 모두 지운다.

- [ ] **Step 1: 실패하는 테스트를 쓴다**

```python
async def test_convert_creates_stack_without_touching_ingress(admin_client, legacy_dep, k8s_mock, argo_mock):
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/router/convert", json={})
    assert r.status_code == 200 and r.json()["router_cutover_pending"] is True
    argo_mock.apply_application.assert_awaited()
    assert not any(o["kind"] == "Ingress" for call in k8s_mock.create_or_patch.await_args_list for o in call.args[1])


async def test_convert_twice_conflicts(admin_client, legacy_dep):
    await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/router/convert", json={})
    assert (await admin_client.post(f"/api/model-deployments/{legacy_dep.id}/router/convert", json={})).status_code == 409


async def test_convert_refused_for_precise_recipe(admin_client, legacy_dep_with_precise_recipe):
    r = await admin_client.post(f"/api/model-deployments/{legacy_dep_with_precise_recipe.id}/router/convert", json={})
    assert r.status_code == 400 and "reapply" in r.text


async def test_convert_refused_for_pd(admin_client, pd_dep):
    assert (await admin_client.post(f"/api/model-deployments/{pd_dep.id}/router/convert", json={})).status_code == 400


async def test_cutover_waits_for_healthy(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = {"sync_status": "OutOfSync", "health_status": "Progressing"}
    await reconcile_deployments._cutover_router(db, pending_dep)
    k8s_mock.delete.assert_not_awaited()
    assert pending_dep.router_cutover_pending is True


async def test_cutover_swaps_ingress(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = {"sync_status": "Synced", "health_status": "Healthy"}
    await reconcile_deployments._cutover_router(db, pending_dep)
    k8s_mock.delete.assert_awaited_once()
    assert pending_dep.router_cutover_pending is False


async def test_cutover_failure_restores_model_ingress(db, pending_dep, k8s_mock, live_status):
    live_status.return_value = {"sync_status": "Synced", "health_status": "Healthy"}
    k8s_mock.create_or_patch.side_effect = [RuntimeError("boom"), None]
    await reconcile_deployments._cutover_router(db, pending_dep)
    restored = k8s_mock.create_or_patch.await_args_list[-1].args[1]
    assert restored[0]["kind"] == "Ingress" and restored[0]["metadata"]["name"] == build_ingress(pending_dep)["metadata"]["name"]
    assert pending_dep.router_apply_error and pending_dep.router_cutover_pending is True


async def test_edit_save_of_recipeless_legacy_dep_converts(admin_client, legacy_dep_without_recipe, default_release_v11):
    r = await admin_client.put(f"/api/model-deployments/{legacy_dep_without_recipe.id}", json={"replicas": 2})
    assert r.status_code == 200
    body = r.json()
    assert body["router_cutover_pending"] is True and body["llmd_release_id"] == str(default_release_v11.id)
    assert body["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    applied = k8s_mock.create_or_patch.await_args_list[0].args[1]
    assert any(o["kind"] == "Ingress" for o in applied)  # 리컨실러가 바꾸기 전까지 모델 Ingress가 남는다


async def test_delete_during_cutover_removes_both_ingresses(admin_client, pending_dep, k8s_mock):
    r = await admin_client.delete(f"/api/model-deployments/{pending_dep.id}")
    assert r.status_code in (200, 204)
    names = {n for call in k8s_mock.delete.await_args_list for n in call.args[1].values()}
    assert build_ingress(pending_dep)["metadata"]["name"] in names
```

`test_edit_save_of_recipeless_legacy_dep_converts`의 인자에 `k8s_mock`을 더한다. 삭제 경로가 라우터 Ingress를 지우는 방식은 지금 `delete_stack(require_ingress_cleanup=...)`를 따른다.

- [ ] **Step 2: 실패를 확인한다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_router_convert.py -q`
Expected: FAIL

- [ ] **Step 3: 구현한다.** 리컨실러 주기에서 `_cutover_router`를 부르는 자리는 지금 `_router_target`을 부르는 곳 근처로 하고, 클러스터 조회는 `router_cutover_pending`인 배포에만 한다.

- [ ] **Step 4: 관련 테스트를 돌린다**

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_router_convert.py tests/test_reconcile_resilience.py tests/test_deployment_delete_registration.py tests/test_aggregated_router.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app backend/tests/test_router_convert.py
git commit -m "feat(deploy): convert router-less deployments to llm-d with a two-step ingress cutover"
```

---

### Task 13: 프런트엔드 타입과 훅

**Files:**
- Modify: `frontend/src/types/index.ts`, `frontend/src/hooks/use-api.ts`
- Create: `frontend/src/lib/llmd-router.ts`
- Test: `frontend/tests/llmd-router.test.mjs`

**Interfaces:**
- Consumes: Task 5, 6, 8, 12의 API 모양.
- Produces:
  - 타입 `LlmdRelease`, `LlmdReleaseInput`, `LlmdFeatureSet`, `LlmdFeature`, `LlmdInputField`, `RecipeRouter`, `RouterRenderResult`. `ServingRecipe.router`, `CreateDeploymentBody.llmd_release_id`, `llmd_image_tags`, 배포 타입의 `router`, `llmd_release_id`, `llmd_image_tags`, `router_cutover_pending`. 스택 타입의 `llmd_release_id`, `features`. `AggregatedRouterConfig`, `PdRouterConfig`의 values와 차트와 이미지 필드는 지운다.
  - 훅 `useLlmdReleases()`, `useCreateLlmdRelease()`, `useUpdateLlmdRelease()`, `useSetDefaultLlmdRelease()`, `useArchiveLlmdRelease()`, `useLlmdFeatureSets()`, `useRouterRender()` mutation, `useConvertDeploymentRouter(id)`. `useRouterDefaults`와 `useConvertRouterValues`는 지운다. 쿼리 키는 `["llmd-releases"]`, `["llmd-feature-sets"]`.
  - 순수 도우미 `llmd-router.ts`: `isMovingTag(tag: string): boolean`, `toggleFeature(router: RecipeRouter, key: string, set: LlmdFeatureSet, mode: "aggregated" | "pd"): RecipeRouter`, `incompatibleFeatures(router: RecipeRouter, set: LlmdFeatureSet, mode, chartVersion: string): string[]`, `defaultRouter(set: LlmdFeatureSet, mode): RecipeRouter`.
  - `toggleFeature`는 conflicts인 기능을 끄고, P/D의 `pd_disagg`는 끄지 않고, 고급 편집 중이면 그대로 돌려준다.

- [ ] **Step 1: 실패하는 테스트를 쓴다.** 기존 `tests/*.test.mjs`의 TS 불러오기 방식을 따른다.

```js
test("moving tags", () => {
  assert.equal(isMovingTag("main"), true);
  assert.equal(isMovingTag("v1.1.0"), false);
});
test("prefix_cache and prefix_affinity exclude each other", () => {
  const r = toggleFeature(defaultRouter(SET_V1, "aggregated"), "prefix_affinity", SET_V1, "aggregated");
  assert.ok(!("prefix_cache" in r.features) && "prefix_affinity" in r.features);
});
test("pd_disagg cannot be turned off in pd", () => {
  const r = toggleFeature(defaultRouter(SET_V1, "pd"), "pd_disagg", SET_V1, "pd");
  assert.ok("pd_disagg" in r.features);
});
test("advanced locks toggles", () => {
  const base = { ...defaultRouter(SET_V1, "aggregated"), advanced: { feature_set: "router-v1", epp_config: "x" } };
  assert.deepEqual(toggleFeature(base, "load_balance", SET_V1, "aggregated"), base);
});
test("incompatible features for an older set", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), features: { load_balance: {}, prefix_cache: {}, precise_prefix_cache: {} } };
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated", "v0.9.0"), ["precise_prefix_cache"]);
});
```

`SET_V1`, `SET_V09`는 Task 5의 `/feature-sets` 응답 모양으로 테스트 파일에 적은 고정 데이터다.

- [ ] **Step 2: 실패를 확인한다**

Run: `cd frontend && node --test tests/llmd-router.test.mjs`
Expected: 모듈을 찾지 못해 FAIL

- [ ] **Step 3: 타입, 훅, 도우미를 구현한다**

- [ ] **Step 4: 확인한다**

Run: `cd frontend && node --test tests/llmd-router.test.mjs && npx tsc --noEmit -p .`
Expected: 테스트 PASS. tsc는 이 Task에서 지운 타입을 쓰는 화면 때문에 오류가 날 수 있고, 그 화면은 Task 14부터 16에서 고친다. 오류가 그 파일들에만 있는지 확인한다.

- [ ] **Step 5: 커밋한다**

```bash
git add frontend/src/types/index.ts frontend/src/hooks/use-api.ts frontend/src/lib/llmd-router.ts frontend/tests/llmd-router.test.mjs
git commit -m "feat(frontend): llm-d release and router feature types, hooks and helpers"
```

---

### Task 14: 관리자 llm-d 페이지의 릴리스 탭과 독립 스택의 릴리스 선택

**Files:**
- Create: `frontend/src/components/llmd-releases-tab.tsx`, `frontend/src/components/llmd-release-picker.tsx`
- Modify: `frontend/src/app/(app)/admin/llmd/page.tsx`, `frontend/src/app/(app)/admin/llmd/new/page.tsx`, `frontend/src/app/(app)/admin/llmd/[id]/page.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`, `backend/app/api/llmd.py`

**Interfaces:**
- Consumes: Task 13 훅과 `isMovingTag`.
- Produces:
  - `LlmdReleasePicker` props: `{ value: string | null; onChange(id: string | null): void; tags: Record<string, string>; onTagsChange(tags: Record<string, string>): void; showSidecar: boolean; showTags?: boolean; preferredReleaseId?: string | null; preferredLabel?: string }`. 보관된 릴리스는 고를 수 없다. 기본 릴리스가 처음 선택된다. `preferredReleaseId`가 있으면 그것을 먼저 고르고 `preferredLabel`을 붙인다. 움직이는 태그면 경고 문구를 보여 준다.
  - 독립 스택 생성 API `backend/app/api/llmd.py`의 create와 update 본문에 `llmd_release_id`를 더하고, 주면 차트와 EPP 열을 그 릴리스에서 채우고 스택에 기록한다. values.yaml 편집기는 그대로 둔다.
  - 스택 직렬화에 `llmd_release_id`와 `features: list[str]`. `features`는 그 스택을 만든 배포의 `router.features` 키이고, 독립 스택은 빈 목록이다.
  - llm-d 페이지는 `스택`과 `릴리스` 탭을 가진다. 스택 목록에 릴리스 이름과 켠 기능을 보여 준다. 릴리스 이름은 `useLlmdReleases` 목록에서 찾는다.

- [ ] **Step 1: 백엔드 독립 스택 테스트를 먼저 쓴다**

```python
async def test_standalone_stack_takes_chart_from_release(admin_client, release_v11, argo_ok):
    r = await admin_client.post("/api/admin/llmd-stacks", json={**STACK, "llmd_release_id": str(release_v11.id)})
    assert r.status_code == 201
    assert r.json()["chart_version"] == "v1.1.0" and r.json()["llmd_release_id"] == str(release_v11.id)
```

Run: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest tests/test_llmd.py -q`
Expected: 새 테스트 FAIL

- [ ] **Step 2: 백엔드를 고치고 통과를 확인한다.** 같은 명령, 모두 PASS.

- [ ] **Step 3: 화면을 만든다.** 릴리스 탭은 목록 표, 등록과 수정 대화상자, 기본 지정 버튼, 보관 토글을 가진다. 쓰이는 릴리스의 수정 대화상자는 이름과 설명만 열어 둔다. 문구는 `llmd.releases.*` 아래에 둔다.

- [ ] **Step 4: 정적 검사를 돌린다**

Run: `cd frontend && npx tsc --noEmit -p . && npx eslint src/components/llmd-releases-tab.tsx src/components/llmd-release-picker.tsx "src/app/(app)/admin/llmd"`
Expected: 이 Task 파일에 오류 없음

- [ ] **Step 5: 커밋한다**

```bash
git add frontend backend/app/api/llmd.py backend/tests/test_llmd.py
git commit -m "feat(llmd): releases tab and release picker for standalone stacks"
```

---

### Task 15: 레시피 폼의 라우터 탭

**Files:**
- Create: `frontend/src/components/recipe-router-tab.tsx`
- Modify: `frontend/src/components/serving-recipe-form.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`
- Delete: `frontend/src/components/pd-router-panel.tsx`

**Interfaces:**
- Consumes: Task 13 `useLlmdFeatureSets`, `useLlmdReleases`, `useRouterRender`, `toggleFeature`, `defaultRouter`.
- Produces: `RecipeRouterTab` props `{ value: RecipeRouter | null; onChange(router: RecipeRouter): void; mode: "aggregated" | "pd"; engine: string }`.

화면 동작:
- 기본 릴리스의 기능 정의 묶음으로 기능 체크 목록과 입력 칸을 그린다. 입력 칸은 `kind`에 따라 숫자, 체크, 선택이다.
- EPP 복제 수와 자원, Envoy 자원 칸.
- 고급 편집 버튼은 `useRouterRender`로 지금 기능의 `epp_config_yaml`을 받아 편집기에 채우고 `advanced = {feature_set: 기본 릴리스 묶음, epp_config}`로 저장한다. 고급 편집 중에는 기능 체크가 잠기고 표시가 붙고, 되돌리기 버튼이 `advanced`를 null로 만든다.
- 추가 values 편집기.
- 미리보기 버튼을 누르면 `useRouterRender` 결과의 values.yaml을 읽기 전용으로 보여 준다. 화면을 열 때 자동으로 부르지 않는다.
- `precise_prefix_cache`를 켜면 vLLM 0.30 이상이 필요하다는 안내와 저장 때 KV 이벤트와 `--block-size`가 채워진다는 안내를 보여 준다.
- 일반 모드의 라우터 체크 칸, 예전 values.yaml 변환 버튼, `useConvertRouterValues` 사용처는 없앤다. ko.json의 kvEvents 안내 가운데 라우터 YAML을 직접 맞추라는 문장은 기능으로 맞춰진다는 문장으로 바꾼다.

- [ ] **Step 1: 구현한다**

- [ ] **Step 2: 정적 검사를 돌린다**

Run: `cd frontend && npx tsc --noEmit -p . && npx eslint src/components/recipe-router-tab.tsx src/components/serving-recipe-form.tsx`
Expected: 오류 없음

- [ ] **Step 3: 커밋한다**

```bash
git add frontend
git commit -m "feat(recipes): router tab with features, advanced edit and extra values"
```

---

### Task 16: 배포 대화상자, 배포 상세와 목록, 검증 시작

**Files:**
- Modify: `frontend/src/components/deploy-from-recipe-dialog.tsx`, `frontend/src/app/(app)/admin/deployments/[id]/page.tsx`, `frontend/src/app/(app)/admin/deployments/page.tsx`, `frontend/src/app/(app)/admin/benchmarks/validations/new/page.tsx`, `frontend/src/app/(app)/admin/recipes/page.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`

**Interfaces:**
- Consumes: Task 13 훅과 `incompatibleFeatures`, Task 14 `LlmdReleasePicker`.
- Produces:
  - 배포 대화상자: `LlmdReleasePicker`에 `preferredReleaseId={recipe.validation?.llmd_release_id}`와 검증된 릴리스 문구. 레시피 기능 목록을 읽기 전용으로 보여 준다. `incompatibleFeatures`가 비어 있지 않으면 배포 버튼을 막고 이유를 보여 준다. 고급 편집 레시피는 묶음이 다른 릴리스를 막는다. 본문에 `llmd_release_id`, `llmd_image_tags`를 넣고 `aggregated_router`는 넣지 않는다.
  - 배포 상세의 라우터 칸: 릴리스 이름, 태그, 켠 기능. `llmd_release_id`가 없고 P/D가 아니면 llm-d 없음 표시와 전환 버튼. 버튼은 `LlmdReleasePicker`를 담은 작은 창을 열고 확인하면 `useConvertDeploymentRouter`. `router_cutover_pending`이면 전환 중 표시. 수정 폼에 릴리스와 태그 칸.
  - 배포 목록: 라우터를 쓰는 배포에 릴리스 이름.
  - 검증 시작 화면: `LlmdReleasePicker`를 `showTags={false}`로 두고 본문에 `llmd_release_id`.

- [ ] **Step 1: 구현한다**

- [ ] **Step 2: 정적 검사와 빌드를 돌린다**

Run: `cd frontend && npx tsc --noEmit -p . && npx eslint src/components/deploy-from-recipe-dialog.tsx "src/app/(app)/admin/deployments" "src/app/(app)/admin/benchmarks/validations/new/page.tsx" && npx next build --webpack`
Expected: tsc 오류 없음, 바뀐 파일에 eslint 오류 없음, 빌드 성공. 워크트리의 `node_modules`가 심볼릭 링크라서 `--webpack`을 쓴다.

- [ ] **Step 3: 커밋한다**

```bash
git add frontend
git commit -m "feat(deploy): release and tag selection, router card and convert button"
```

---

### Task 17: 전체 확인과 문서

**Files:**
- Modify: `backend/app/config.py`의 `llmd_chart_*`, `llmd_epp_image_*`, `llmd_sidecar_image_*` 주석

- [ ] **Step 1: 설정 주석을 고친다.** 이 값들은 마이그레이션 073이 첫 릴리스를 만들 때만 쓰이고, 그 뒤 버전은 관리자 llm-d 페이지의 릴리스 탭에서 정한다고 적는다. `settings.llmd_sidecar_image` 프로퍼티를 쓰는 곳이 남지 않았으면 지운다.

- [ ] **Step 2: 백엔드 전체 테스트를 돌린다**

Run: `cd backend && APP_DATABASE_URL="postgresql+asyncpg://llmproxy:x@127.0.0.1:5433/litellm" /Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest -q -p no:cacheprovider --deselect tests/test_keys.py --deselect tests/test_teams.py --deselect tests/test_team_requests.py --deselect tests/test_me.py --deselect tests/e2e/test_budget_search.py`
Expected: 실패 0. 실패가 있으면 같은 명령을 `origin/main`의 `git archive` 사본에서 돌려 새로 생긴 실패인지 가린다.

- [ ] **Step 3: 프런트엔드 전체 검사를 돌린다**

Run: `cd frontend && node --test tests/*.test.mjs && npx tsc --noEmit -p . && npx next build --webpack`
Expected: 모두 성공

- [ ] **Step 4: Playwright로 화면을 확인한다.** `npx next dev --webpack -p 3100`, 가짜 `litellm_session` 쿠키, `**/api/proxy/**` 목 응답으로 아래를 본다. 경로 앞부분 `/api/proxy`를 `/api`로 바꿔 맞춘다.
- 릴리스 탭에서 `main` 사이드카 태그 경고가 보이고 기본 릴리스의 보관 토글이 막혀 있다.
- 레시피 라우터 탭에서 `prefix_affinity`를 켜면 `prefix_cache`가 꺼지고, 고급 편집 중에는 체크가 잠긴다. 화면을 열기만 했을 때 `/router-render` 요청이 없다.
- 배포 대화상자에서 `router-v0.9` 릴리스를 고르면 `precise_prefix_cache` 레시피의 배포 버튼이 막힌다.
- 배포 상세에서 llm-d 없음 배포에 전환 버튼이 보이고, 페이지를 열기만 했을 때 전환 요청이 없다.

스크린샷은 스크래치패드로 옮기고 메인 체크아웃에 남은 파일은 지운다.

- [ ] **Step 5: 커밋한다**

```bash
git add backend/app/config.py
git commit -m "docs(config): llm-d env settings only seed the first releases"
```
