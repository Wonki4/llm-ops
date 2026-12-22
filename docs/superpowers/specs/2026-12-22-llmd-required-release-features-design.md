# 모든 배포에 llm-d 라우터를 붙이고 EPP를 기능 단위로 관리한다

## 배경

모델마다 쓰려는 라우팅 기능이 다르고, 기능에 따라 EPP 플러그인과 설정값이 달라진다. 운영자는
이것을 모델별로 섬세하게 정하고 싶은데 지금 포털은 그렇게 할 수 없다.

- 라우터 설정은 레시피에 values.yaml 문자열 하나로 저장된다. 배포할 때 기본값과 합쳐져 스택의
  `values_snapshot`에 통째로 들어간다. 포털이 아는 키는 `router.modelServers`의 matchLabels와
  targetPorts, EPP 이미지, Envoy ConfigMap 이름 정도다. 어떤 모델에 어떤 기능이 켜져 있는지 볼 수
  없고, 기능 하나만 골라 고칠 수 없다.
- P/D 배포의 EPP 설정은 `llmd_manifests.PD_EPP_CONFIG_TEMPLATE` 하나로 고정되어 있다. 화면에서
  바꿀 수 있는 값은 peakPrefillThroughput과 maxPrefixTokensToMatch 두 개뿐이다.
- 일반 배포는 포털이 EPP 플러그인 설정을 만들지 않고 차트 기본값에 맡긴다.
- vLLM의 KV 이벤트 발행은 레시피의 `runtime.kv_events`로 켜지만, 그 이벤트를 받는 EPP 설정은
  사람이 YAML에 따로 쓴다. 화면 안내문이 엔진의 KV 블록 크기를 라우터 설정과 직접 맞추라고 한다.
  서빙과 라우터가 짝을 맞춰야 하는 기능을 포털이 묶어 주지 않는다.
- llm-d는 P/D 배포에만 항상 붙는다. 일반 배포는 레시피의 `aggregated_router`가 있을 때만 붙고,
  없으면 모델 Service 앞에 Ingress를 바로 둔다.
- 버전이 세 군데에 흩어져 있고 서로 맞지 않는다. P/D와 관리자 llm-d 화면은 환경 변수 기본값인
  차트 v0.9.0과 EPP v0.9.0을 쓴다. 일반 배포 라우터는 `aggregated_router.py`의 상수인 차트
  v1.0.0, EPP v1.0.0, Envoy `distroless-v1.33.2`를 쓴다. P/D 디코드 사이드카는 환경 변수의 `main`
  태그라서 배포 시점마다 다른 이미지가 들어갈 수 있다. 배포 대화상자에는 버전을 넣는 칸이 없다.

## 목표

1. 포털이 만드는 모든 배포에 llm-d 라우터 스택이 붙는다. 일반 배포, P/D 배포, 팀 운영자 배포, MCP
   배포, 레시피 검증 후보가 모두 해당한다. 라우터 없이 배포하는 선택지는 없어진다.
2. 레시피는 라우터를 기능 단위로 정한다. 기능을 켜고 기능별 값을 넣으면 포털이 EPP 플러그인,
   스케줄링 프로필, 필요한 vLLM 설정을 함께 만든다. EPP 복제 수와 자원, Envoy 자원처럼 플러그인이
   아닌 values 항목도 레시피의 입력 칸이 된다.
3. 레시피에는 고급 편집이 있다. 기능 선택으로 만든 EPP 설정을 출발점으로 플러그인과 프로필을 직접
   고칠 수 있다.
4. 관리자가 llm-d 릴리스를 등록한다. 릴리스 하나는 차트 저장소, 이름, 버전, 기능 정의 묶음,
   EPP, Envoy, 사이드카 기본 이미지를 가진다. 릴리스 하나가 기본으로 표시된다.
5. 배포할 때 릴리스를 고르고 이미지 태그를 정한다. 레시피에 켠 기능이 고른 릴리스에 없으면 배포
   전에 막는다.
6. 배포와 스택이 쓴 릴리스, 실제 이미지 태그, 켠 기능을 기록한다. 어떤 모델에 어떤 기능과 버전이
   들어가 있는지 목록에서 볼 수 있다.
7. llm-d 없이 운영 중인 기존 배포는 그대로 동작한다. 관리자가 상세 화면의 전환 버튼을 누르거나
   배포를 수정하거나 레시피를 다시 적용할 때 라우터로 옮겨진다.
8. 기존 레시피의 라우터 설정은 잃지 않고 새 형태로 옮겨진다.

## 비목표

- 배포마다 기능을 바꾸는 일. 기능은 레시피에서만 정한다. 배포 대화상자는 기능을 보여 주기만 한다.
- 기능 정의를 DB 데이터로 두고 화면에서 편집하는 일. 기능 정의는 코드에 둔다.
- 업그레이드할 때 기존 배포를 한꺼번에 llm-d로 옮기는 일.
- 기존 배포의 릴리스를 한꺼번에 올리는 도구. 릴리스는 배포마다 수정 화면에서 바꾼다.
- 포털 밖 서빙 앞에 세우는 관리자 llm-d 화면의 독립 스택을 기능 단위로 바꾸는 일. 이 화면은
  지금처럼 values.yaml 편집기를 쓴다.
- LiteLLM 등록 방식 변경. 일반 배포는 라우터가 같은 호스트와 경로를 이어받으므로 api_base가 그대로다.

## 하지 말아야 할 것

- 화면을 열기만 했는데 클러스터 작업이나 느린 클러스터 조회가 시작되는 것. 전환과 적용은 저장이나
  명시적 버튼에서만 시작한다.
- 관리자가 고르지 않았는데 운영 중인 트래픽 경로가 바뀌는 것. 마이그레이션은 기존 배포의
  클러스터 객체를 건드리지 않는다.
- 공개 레지스트리 주소가 코드에 박혀 바꿀 방법이 없는 것. 폐쇄망에서는 모든 이미지와 차트를
  내부 미러로 바꿀 수 있어야 한다.
- 기존 레시피에 사람이 써 둔 values가 옮기는 과정에서 사라지는 것.
- `main`이나 `latest` 같은 움직이는 태그가 아무 표시 없이 배포에 들어가는 것.

## 제약

- 폐쇄망이다. 외부 CDN이나 외부 런타임 의존을 두지 않는다. 차트와 이미지는 내부 레지스트리로
  미러링해서 쓴다.
- 스택은 ArgoCD Application으로 배포되고, Ingress는 포털이 직접 관리한다. 이 구조는 유지한다.
- 차트 버전마다 values 키와 EPP 플러그인 이름이 다르다. 기능 정의는 차트 버전 계열마다 따로 있다.
- CI는 GitGuardian 검사뿐이다. 테스트 근거는 로컬에서 만든다.

## 접근 방법

기능 정의를 어디에 두고 누가 쓰느냐로 세 가지를 검토했다. 세 가지 모두 릴리스는 DB에 두고,
레시피는 켠 기능과 값을 구조화해서 저장하고, 스택과 배포는 쓴 릴리스와 태그와 기능을 기록한다.

1. **기능 정의를 코드에 둔다.** 기능 정의는 포털 코드에 차트 버전 계열별로 들어간다. 릴리스는
   차트 버전, 이미지, 쓸 기능 정의 묶음의 이름만 가진다. KV 이벤트처럼 서빙과 라우터를 함께
   맞추는 로직을 코드로 쓰고 테스트로 지킬 수 있다. 새 플러그인을 기능으로 쓰려면 포털을 새로
   배포해야 하고, 그 전에는 고급 편집으로 쓴다.
2. **기능 정의도 DB 데이터로 둔다.** 릴리스마다 기능 목록을 데이터로 저장하고 관리자가 화면에서
   고친다. 포털 배포 없이 새 플러그인에 대응할 수 있지만, 짝 맞추기 로직을 데이터로 적을 규칙
   문법이 필요하고, 잘못 고친 정의가 테스트 없이 그 릴리스의 모든 배포에 적용된다.
3. **섞어서 둔다.** 검증된 기본 정의는 코드로 싣고 관리자가 복사해서 데이터로 고친다. 두 장점을
   모두 갖지만 경로가 둘이라 만들고 유지할 것이 가장 많다.

사용자는 1번을 골랐다. 이 포털은 변경을 자주 배포하고, 기능의 핵심이 서빙과 라우터를 함께 맞추는
로직이라 코드로 두고 테스트하는 편이 안전하다. 정의가 아직 없는 플러그인은 고급 편집이 맡는다.

새 차트 버전이 나왔을 때의 일은 이렇게 나뉜다.

- 플러그인 이름과 파라미터가 그대로면 코드를 고치지 않는다. 관리자가 새 릴리스를 등록하고 기존
  기능 정의 묶음을 고른다.
- 새 플러그인을 새 기능으로 쓰려면 기능 정의와 테스트를 추가하고 포털을 배포한다.
- 플러그인 이름이나 파라미터가 바뀌었으면 그 버전 계열의 기능 정의 묶음을 새로 추가한다. 이전
  묶음을 쓰는 릴리스와 배포는 영향을 받지 않는다.

## 설계

### 용어

- **릴리스**: 관리자가 등록한 llm-d 버전 묶음. 차트, 기능 정의 묶음 이름, 기본 이미지를 가진다.
- **기능 정의 묶음**: 코드에 있는 한 차트 버전 계열의 기능 목록. 예를 들어 `router-v1`.
- **기능**: 사용자가 켜고 끄는 라우팅 동작. 플러그인 여러 개, 프로필 안의 위치와 가중치, 입력 칸,
  필요한 vLLM 설정으로 이루어진다.
- **고급 편집**: 레시피에서 EPP 설정 YAML을 직접 쓰는 모드. 기능 체크를 잠근다.
- **추가 values**: 기능과 관계없는 차트 값을 레시피에 덧붙이는 YAML. 기능 체크를 잠그지 않는다.

### llm-d 릴리스

새 표 `custom_llmd_release`를 둔다.

| 열 | 뜻 |
|---|---|
| id | uuid |
| name | 화면에 보이는 이름, 고유 |
| chart_repo, chart_name, chart_version | ArgoCD Application의 source |
| feature_set | 코드에 있는 기능 정의 묶음 이름. 저장할 때 코드에 있는 이름인지 검사한다 |
| epp_registry, epp_repository, epp_tag | EPP 이미지. 차트가 세 값을 따로 받는다 |
| envoy_repository, envoy_tag | Envoy 프록시 이미지. 그 묶음이 Envoy를 쓰지 않으면 비운다 |
| sidecar_repository, sidecar_tag | P/D 디코드 파드의 라우팅 사이드카 이미지 |
| sidecar_args | 사이드카 인자 목록. 릴리스를 만들 때 기능 정의 묶음의 기본 인자로 채워지고 고칠 수 있다. 사이드카 인자 이름은 사이드카 이미지 버전을 따르므로 릴리스가 가진다 |
| is_default | 기본 릴리스. 하나만 참일 수 있다 |
| archived | 보관된 릴리스는 새 배포에서 고를 수 없다. 이미 쓰는 배포는 계속 동작한다 |
| description, created_by, updated_by, created_at, updated_at | |

- 배포 하나라도 쓰는 릴리스는 이름, 설명, 기본 표시, 보관만 바꿀 수 있다. 차트나 이미지를 바꾸려면
  새 릴리스를 등록한다. 릴리스는 고정된 묶음이어야 같은 릴리스로 만든 배포가 같은 것을 받는다.
- 태그가 비어 있으면 저장할 수 없다. `main`, `latest`처럼 움직이는 태그는 저장은 되지만 화면에
  경고가 붙는다.
- 화면은 관리자 llm-d 페이지의 새 탭 **릴리스**에 둔다. 목록에는 이름, 차트 버전, 기능 정의 묶음,
  이미지, 기본 표시, 쓰는 배포 수가 나온다.

### 기능 정의

새 패키지 `backend/app/services/llmd_features/`에 둔다. 기능 정의 묶음 하나는 한 차트 버전 계열에
대해 다음을 정한다.

- 기능 목록. 기능마다 키, 화면 이름의 번역 키, 쓸 수 있는 서빙 모드, 입력 칸 목록, 함께 켜야
  하는 기능과 함께 켤 수 없는 기능.
- 입력 칸마다 이름, 타입, 기본값, 범위, 최소 차트 버전.
- 기능이 EndpointPickerConfig에 넣는 플러그인과 파라미터, 스케줄링 프로필 안의 위치와 가중치.
- 기능이 vLLM 쪽에 요구하는 것. 예를 들어 KV 이벤트 기능은 서빙 쪽 KV 이벤트 발행을 켜고, 블록
  크기를 EPP 설정과 같은 값으로 맞춘다.
- 이 묶음이 렌더링하는 values의 뼈대. `router.epp`, `router.proxy`, `router.inferencePool` 같은
  차트 버전별 키 구성.
- EndpointPickerConfig의 apiVersion, 그리고 새 릴리스에 채워 줄 P/D 디코드 사이드카 기본 인자.
- 서빙 모드별 기본 기능 묶음. 기능을 정한 적이 없는 레시피에 쓴다.

기능 정의는 순수 함수로 렌더링하고, 묶음마다 대표 조합의 렌더링 결과를 테스트로 고정한다.

### 차트 버전 계열의 차이

llm-d-router 소스와 공식 가이드를 v0.9.0, v1.0.0, v1.1.0 태그에서 읽은 결과다. 자세한 표와 출처는
그룹 공유 노트 `llmd-epp-plugin-catalog.md`에 있다.

| | `router-v0.9` 묶음 | `router-v1` 묶음, v1.0.0과 v1.1.0 |
|---|---|---|
| EndpointPickerConfig apiVersion | `llm-d.ai/v1alpha1`만 읽는다 | `llm-d.ai/v1`. v1alpha1도 경고와 함께 읽는다 |
| 알 수 없는 플러그인 파라미터 | 시작 실패 | 시작 실패 |
| Alpha 플러그인 | 구분 없음 | `--allow-experimental-plugins` 없으면 시작 실패 |
| 사이드카 인자 | `--vllm-port=8200`, `--secure-proxy=false` | `--secure-serving=false`. 모델 서버 포트 기본값이 8200 |
| 정밀 프리픽스 캐시의 render | 별도 render 서비스가 필요하다 | vLLM `--enable-scale-out`이 모델 서버에서 render한다 |
| `router.epp.haMode`, `pluginsConfig`, `imagePullSecrets` | 없음 | 있음 |
| 차트의 Envoy 이미지 | `distroless-v1.33.2` | v1.0.0은 `distroless-v1.33.2`, v1.1.0은 `distroless-v1.40.2` |

v1.0.0과 v1.1.0의 차이:

- apiVersion은 둘 다 `llm-d.ai/v1`이다. 첫 기능 목록의 플러그인은 v1.1.0에서 지워지거나 이름이
  바뀌지 않았고 안정성 등급도 같다. v1.0.0 설정은 v1.1.0에서 그대로 읽힌다.
- 반대는 성립하지 않는다. v1.1.0에 새로 생긴 파라미터를 v1.0.0 EPP에 주면 시작하지 못한다. 그래서
  기능의 입력 칸마다 최소 차트 버전을 두고, 고른 릴리스가 그보다 낮으면 배포 전에 막는다. 첫 기능
  목록은 v1.1.0에서만 있는 파라미터를 쓰지 않는다.
- 차트 values에는 선택 키만 늘었고 새 필수 키는 없다.
- 사이드카 인자는 같다. NIXL P/D는 EPP와 사이드카 버전이 섞여도 동작하는 것으로 코드에서 읽힌다.
- Envoy는 릴리스마다 그 차트가 고정한 이미지를 쓴다. v1.33.2는 fail-open 상태에서 본문이 빈 요청을
  넘길 수 있는 문제가 있었고 v1.40.2에서 고쳐졌다. 지금 코드의 `distroless-v1.33.2` 상수는 없애고,
  이미 그 이미지로 도는 배포를 기록하는 v1.0.0 릴리스 데이터에만 남긴다.
- v1.1.0 정밀 프리픽스 캐시 가이드는 tokenizer 풀을 따로 띄우지만, 모델 서버에서 render하는
  `endpointDiscovery` 방식도 두 버전이 모두 받는다. 포털은 후자를 쓴다.
- v1.1.0 가이드는 vLLM v0.34.0과 짝을 이룬다. v1.0.0 가이드는 v0.31.0이다.

- 지금 포털의 사이드카 인자 `SIDECAR_ARGS`에는 `--vllm-port`가 없다. v0.9.0 사이드카라면 기본값
  8001로 가는데 디코드 vLLM은 8200에 있다. 지금은 `main` 태그 사이드카가 v1 기본값을 써서 동작하는
  것으로 보인다. 그래서 사이드카 인자는 기능 정의 묶음이 아니라 릴리스가 가진다. 묶음은 새 릴리스에
  채울 기본값만 준다. `router-v0.9`의 기본값은 `--vllm-port=8200 --secure-proxy=false`를 포함하고,
  `router-v1`의 기본값은 `--secure-serving=false`를 쓴다.
- 레시피 `decode.sidecar.args`를 직접 쓴 경우는 지금처럼 그 값을 쓴다. 비어 있으면 릴리스의 인자를 쓴다.
- 첫 기능 목록의 플러그인은 v1.0.0에서 모두 Stable이나 Beta다. 실험 플래그가 필요한 기능은 아직 없다.
  나중에 Alpha 플러그인을 쓰는 기능을 더하면 그 기능을 켰을 때만 묶음이 플래그를 넣는다.
- 지금 P/D 템플릿은 llm-d v1.0.0 P/D 가이드의 설정과 같고, v1alpha1로 쓰여 있어 v0.9.0에서도 읽힌다.

### 첫 기능 목록

| 키 | 이름 | 서빙 모드 | 플러그인 | 입력 칸과 기본값 | vLLM 쪽 | 묶음 |
|---|---|---|---|---|---|---|
| `load_balance` | 부하 분산 | 둘 다 | queue-scorer, kv-cache-utilization-scorer | 가중치 각 2 | 없음 | v0.9, v1 |
| `prefix_cache` | 프리픽스 캐시 점수 | 둘 다 | prefix-cache-scorer. 선택하면 no-hit-lru-scorer | 가중치 3, no-hit-lru 사용 여부와 가중치 2 | 없음 | v0.9, v1 |
| `prefix_affinity` | 프리픽스 캐시 고정과 토큰 부하 | 둘 다 | approx-prefix-cache-producer, inflight-load-producer, prefix-cache-affinity-filter, token-load-scorer | peakPrefillThroughput 필수, maxPrefixTokensToMatch 131072, affinityThreshold 0.8 | 없음 | v0.9, v1 |
| `precise_prefix_cache` | KV 이벤트 정밀 캐시 | 일반 | token-producer, endpoint-notification-source, precise-prefix-cache-producer와 dataLayer 연결 | 블록 크기 64 | KV 이벤트 발행, `--block-size`, `--enable-scale-out`, 포트 5556과 5559 | v1 |
| `pd_disagg` | P/D 분리 | P/D 필수 | always-disagg-pd-decider 또는 prefix-based-pd-decider, disagg-profile-handler, prefill-filter, decode-filter, active-request-scorer, max-score-picker | 결정 방식 항상 또는 프리픽스 기준, nonCachedTokens, decode active-request 가중치 | 역할 라벨, NIXL kv-transfer-config, 사이드카 | v0.9, v1 |

조합 규칙:

- `prefix_cache`와 `prefix_affinity`는 함께 켤 수 없다. 둘 다 프리픽스 매칭으로 고르는 방식이다.
- `precise_prefix_cache`는 `prefix_cache`나 `prefix_affinity` 하나와 함께 켜야 한다. 켜면 그 기능의
  scorer, filter, inflight-load-producer가 근사 producer 대신 precise producer를 가리킨다.
- `prefix_affinity`와 `pd_disagg`는 EPP 안의 진행 중 부하 상태를 쓰므로 EPP 복제 수가 1이어야 한다.
  레시피에서 복제 수를 2 이상으로 넣으면 저장할 때 막는다.
- `precise_prefix_cache`를 켜면 서빙 쪽 KV 이벤트 발행이 켜지고, 블록 크기는 EPP와 vLLM에 같은 값으로
  들어간다. 엔진 인자에 다른 `--block-size`가 있으면 저장할 때 막는다. vLLM 0.30 이상이 필요하다는
  안내를 화면에 보여 준다. 포털은 이미지 태그로 vLLM 버전을 검사하지 않는다.
- `pd_disagg`의 프리픽스 기준 결정 방식은 vLLM에서만 고를 수 있다.
- P/D에서는 `pd_disagg` 외의 기능이 prefill 프로필에 들어간다. decode 프로필은 decode-filter,
  active-request-scorer, max-score-picker다. 일반 모드에서는 모든 기능이 default 프로필 하나에 들어간다.

모드별 기본 기능은 지금 동작과 같게 둔다.

- 일반: `load_balance`와 `prefix_cache`. 지금 일반 배포 라우터가 쓰는 차트 기본 설정과 같은
  플러그인과 가중치다.
- P/D: `pd_disagg`와 `prefix_affinity`. peakPrefillThroughput 33821, maxPrefixTokensToMatch 131072로
  지금 P/D 템플릿과 같다.

이 두 조합의 렌더링 결과가 지금 포털이 만드는 EPP 설정과 같다는 것을 테스트로 고정한다.

첫 버전에 넣지 않는 것은 E/P/D, wide-EP, GPU와 CPU 계층 프리픽스 캐시, 예측 지연과 SLO 라우팅,
LoRA, 세션 고정, flow control이다. 필요하면 고급 편집으로 쓰고, 이후 기능 정의로 더한다.

### 레시피의 라우터 설정

레시피에 새 JSONB 열 `router`를 둔다.

```
features:
  <기능 키>: { <입력 칸>: 값 }
epp:
  replicas: 1
  resources: { requests: {...}, limits: {...} }
proxy:
  resources: { requests: {...}, limits: {...} }
extra_values: null 또는 <values YAML>
advanced: null 또는
  feature_set: <이 설정을 쓸 때 기준이 된 기능 정의 묶음>
  epp_config: <EndpointPickerConfig YAML>
```

- 서빙 모드가 P/D이면 P/D 분리 기능이 항상 켜져 있고 끌 수 없다. 일반 모드에서는 켤 수 없다.
- 레시피를 저장할 때 기능 키, 입력 값, 함께 켜기와 함께 못 켜기 조건을 기본 릴리스의 기능 정의
  묶음으로 검사한다. 다른 릴리스와의 호환은 배포할 때 검사한다.
- 지금의 `aggregated_router` 열과 `pd_config.router` 안의 values, 차트, 이미지 관련 키는 이 열로
  옮기고 지운다. `pd_config.router.ingress_class`는 values가 아니므로 그대로 둔다.
- 배포는 다른 레시피 필드처럼 배포할 때의 `router`를 자기 행에 복사해 둔다.

### 고급 편집

- 고급 편집을 열면 지금 기능 선택으로 만든 EPP 설정 YAML이 출발점으로 채워진다.
- 저장하면 `advanced.epp_config`가 기능 선택으로 만든 EPP 설정을 통째로 대신한다. 기능 체크는
  잠기고 화면에 직접 편집 중이라는 표시가 붙는다. 되돌리기 버튼을 누르면 `advanced`를 비우고 기능
  선택으로 돌아간다.
- 잠긴 기능은 기록으로 남고 계속 효력이 있다. vLLM 쪽 요구 사항인 KV 이벤트, `--block-size`,
  `--enable-scale-out`과 EPP 복제 수 같은 저장 규칙은 잠긴 기능을 기준으로 그대로 적용된다. 바뀌는
  것은 EPP 설정 YAML 하나뿐이다.
- `advanced.feature_set`은 고급 편집을 연 시점의 기본 릴리스 묶음이다. 배포할 때 고른 릴리스의
  묶음이 이것과 다르면 막는다. apiVersion과 파라미터가 버전 계열마다 달라서, 다른 계열로 쓴 EPP
  설정은 EPP가 시작하지 못한다.
- 손으로 고친 플러그인 목록과 기능에서 만든 목록을 자동으로 합치지 않는다. 결과를 예측하기 어렵기
  때문이다.

### 추가 values

- `extra_values`는 고급 편집과 따로 있고, 써도 기능 체크가 잠기지 않는다. EPP의 tolerations,
  affinity, imagePullSecrets처럼 기능과 관계없는 차트 값을 넣는 곳이다.
- 렌더링의 거의 마지막에 values 위에 덮어쓴다. 포털이 가진 키는 덮어쓸 수 없고, 시도하면 저장할 때
  400으로 거절한다.

### values 렌더링

배포 하나의 라우터 values는 이 순서로 만든다.

1. 릴리스의 기능 정의 묶음이 주는 뼈대.
2. 레시피 `router.epp`, `router.proxy`의 값.
3. 기능들이 만든 EndpointPickerConfig. 고급 편집이면 `advanced.epp_config`.
4. 릴리스 이미지와 배포 때 정한 태그.
5. `extra_values`.
6. 포털이 가진 키. 마지막에 넣어서 어떤 단계도 이기지 못한다.

포털이 가진 키는 `router.modelServers`의 matchLabels, targetPorts, type, `router.inferencePool.create`,
EPP와 Envoy와 사이드카 이미지, Envoy ConfigMap 이름, EPP flags 가운데 endpoint 선택에 쓰이는 것이다.

렌더링 결과는 지금처럼 스택의 `helm_values`와 `values_snapshot`에 들어간다. 레시피 미리보기와
배포 미리보기는 같은 렌더링 함수를 쓴다.

### 배포 흐름

- 배포 요청에서 `aggregated_router`를 없애고 `llmd_release_id`와 `llmd_image_tags`를 더한다.
  릴리스를 비우면 기본 릴리스, 태그를 비우면 릴리스의 태그를 쓴다.
- 레시피로 배포하면 서버가 레시피의 `router`를 쓴다. 요청 본문의 `router`는 무시한다.
- 서버는 배포 전에 릴리스가 보관되지 않았는지, 레시피의 기능이 릴리스의 기능 정의 묶음에 모두
  있는지, 기능이 서빙 모드와 맞는지 검사하고 맞지 않으면 400을 돌려준다.
- 일반 배포는 지금의 `aggregated_router.prepare`와 `sync` 흐름을 항상 탄다. P/D 배포는 지금의
  `_attach_router` 흐름을 탄다. 둘 다 새 렌더링 함수로 values를 만든다. 슈퍼 유저가 기존 스택에
  P/D를 연결하는 기능은 그대로 둔다.
- 배포 행에 `llmd_release_id`와 실제 태그를 기록한다. 스택 행에도 `llmd_release_id`를 기록한다.
- 배포 수정 화면에서 릴리스와 태그를 바꿀 수 있다. 바꾸면 values를 다시 렌더링해 스택에 적용한다.
  기능은 레시피 다시 적용으로만 바뀐다.
- 라우터 values를 처음부터 다시 렌더링하는 때는 새 배포, 릴리스나 태그 변경, 레시피 다시 적용,
  llm-d 전환뿐이다. 그 밖의 수정과 복구는 지금 `aggregated_router.prepare`처럼 `router.modelServers`만
  고치고 스택의 차트, 이미지, values를 그대로 둔다. P/D 라우터를 일반 수정에서 다시 맞추지 않는 지금
  동작도 그대로다. 그래서 업그레이드 뒤 관계없는 수정 한 번이 옮겨 온 스택의 values를 바꾸지 않는다.
- 팀 운영자 배포와 MCP 배포는 기본 릴리스와 그 태그를 쓴다.
- 디코드 사이드카 이미지는 `settings.llmd_sidecar_image` 대신 배포의 릴리스와 태그에서 온다.

### 레시피 검증

검증 후보도 항상 private 라우터를 만든다. 검증을 시작할 때 릴리스를 고르고 기본 릴리스가 미리
선택되어 있다. 검증 시도에 릴리스를 기록한다. 배포 대화상자는 레시피의 마지막 검증이 쓴 릴리스가
있으면 그 릴리스를 미리 고르고 검증된 릴리스라고 표시한다. `prefix_cache` 실험이 라우터를 거치지
않는 동작은 그대로 둔다.

### 기존 데이터 옮기기

마이그레이션 하나에서 다음을 한다. 클러스터 객체는 건드리지 않는다.

1. `custom_llmd_release`를 만들고 릴리스 세 개를 등록한다. 앞의 두 개는 이미 돌아가는 배포를
   기록하기 위한 것이고, 새 배포의 기본은 세 번째인 v1.1.0 계열이다.
   - 환경 변수 `APP_LLMD_CHART_*`, `APP_LLMD_EPP_IMAGE_*`, `APP_LLMD_SIDECAR_IMAGE_*`로 v0.9.0 계열
     릴리스.
   - 지금 `aggregated_router.py` 상수인 차트 v1.0.0, EPP v1.0.0, Envoy `distroless-v1.33.2`로 v1.0.0
     계열 릴리스. EPP 레지스트리는 환경 변수를 따른다. Envoy는 환경 변수가 없어서 지금 상수 그대로
     `docker.io/envoyproxy/envoy`로 둔다. 폐쇄망에서는 관리자가 미러 주소로 새 릴리스를 등록한다.
   - v1.0.0 계열 릴리스의 사이드카 태그는 `v1.0.0`, 사이드카 인자는 `router-v1` 기본값이다.
   - v0.9.0 계열 릴리스는 환경 변수의 사이드카 태그를 그대로 쓰므로 기본 설정이면 `main`이고 경고가
     붙는다. 사이드카 인자는 지금의 `SIDECAR_ARGS` 그대로다. 이 릴리스로 옮겨지는 기존 P/D 배포는
     다시 렌더링해도 디코드 파드가 지금과 같다.
   - 기본 릴리스인 v1.1.0 계열 릴리스. 차트 `llm-d-router-standalone` v1.1.0, EPP v1.1.0, 사이드카
     v1.1.0, Envoy는 v1.1.0 차트가 고정한 `distroless-v1.40.2`다. 기능 정의 묶음은 `router-v1`,
     사이드카 인자는 `router-v1` 기본값이다. 차트 저장소와 EPP, 사이드카 레지스트리는 환경 변수를
     따른다. 관리자는 릴리스 탭에서 기본을 바꿀 수 있다.
   - 레시피의 기능 입력 칸 값과 지금 P/D 템플릿은 v1.1.0 P/D 가이드 설정과 같다. v1.1.0 가이드의
     optimized-baseline과 pd-disaggregation 라우터 values는 v1.0.0과 바이트 단위로 같다.
2. 레시피와 배포에 남아 있는 차트나 이미지 고정값을 모아서, 세 릴리스와 다른 조합마다 보관되지
   않은 릴리스를 하나씩 더 만든다. 이름에 옮겨 온 고정값이라는 표시를 붙인다. 고정값은
   `aggregated_router`와 `pd_config.router`의 chart와 epp 키, `pd_config.sidecar_image`,
   `pd_config.decode.sidecar.image`, 그리고 values_yaml 안의 `router.epp.image`,
   `router.proxy.image`, `router.proxy.presets.envoy.image`다. 일반 레시피 폼에는 이미지 칸이 없어서
   폐쇄망 미러 주소가 values_yaml에만 있을 수 있다. 옮긴 뒤 레시피와 배포에서 이 키들을 지운다.
   옮겨 온 릴리스의 기능 정의 묶음은 차트 버전으로 정한다. 1.0 미만은 `router-v0.9`, 1.0 이상은
   `router-v1`이다.
3. 레시피의 라우터 설정을 새 `router` 열로 옮긴다.
   - 라우터가 없던 일반 레시피, values_yaml이 없는 `aggregated_router`: 일반 모드 기본 기능.
   - 예전 구조 필드만 있는 P/D 레시피: P/D 분리와 프리픽스 캐시 고정 기능으로 바꾸고 값을 옮긴다.
     `epp_replicas`는 `router.epp.replicas`로 간다.
   - values_yaml이 있는 레시피는 먼저 기본값과 비교한다. 레시피 폼은 모드를 바꾸거나 편집기를 건드릴
     때 기본 values.yaml 전체를 채워 넣기 때문에, 기존 라우터 레시피 대부분은 values_yaml을 가지고
     있지만 내용은 기본값이다. 그래서 값을 파싱해서 포털이 만들어 주던 기본값과 비교한다. 비교에서
     기능 입력 칸, `router.epp`의 replicas와 resources, `router.proxy`의 resources, 고정값으로 옮긴
     이미지는 빼고, 그 값들은 기능 입력 칸과 `router.epp`, `router.proxy`로 옮긴다. 나머지가 기본값과
     같으면 모드별 기본 기능이 된다.
   - 기본값과 다른 EPP 플러그인 설정이 있으면 고급 편집으로 옮긴다. `pluginsCustomConfig`의 EPP
     설정은 `advanced.epp_config`로 가고, `advanced.feature_set`은 옮겨 온 릴리스의 묶음이다.
   - 플러그인 설정 밖에서 기본값과 다른 키는 포털이 가진 키를 뺀 채 `extra_values`로 간다. 이 경우
     기능은 잠기지 않는다.
4. 배포 행도 같은 규칙으로 `router`를 채운다. 이미 라우터가 있는 배포는 스택의 `values_snapshot`에
   실제로 들어간 차트와 이미지를 기준으로 맞는 릴리스를 `llmd_release_id`로 기록하고, 실제 태그를
   `llmd_image_tags`로 기록한다. 라우터가 없는 일반 배포는 `llmd_release_id`가 비어 있고, 이것이
   llm-d 없음 상태다.
5. 스택 행에 `llmd_release_id`를 채운다. 관리자 화면에서 만든 독립 스택은 쓰던 차트에 맞는 릴리스를
   기록하거나, 맞는 것이 없으면 비워 둔다.

마이그레이션 뒤로 `APP_LLMD_CHART_*`, `APP_LLMD_EPP_IMAGE_*`, `APP_LLMD_SIDECAR_IMAGE_*`는 처음
릴리스를 만들 때만 쓰인다. 문서에 그렇게 적는다.

### 기존 배포의 llm-d 전환

- 배포 상세 화면의 라우터 칸에 llm-d 없음 표시와 전환 버튼이 생긴다. 버튼은 릴리스와 태그를 고르는
  작은 창을 연다.
- `POST /api/model-deployments/{id}/router/convert`가 레시피의 지금 `router`를 배포에 복사하고 스택을
  만들어 ArgoCD에 적용한다. 레시피가 없거나 지워졌으면 일반 모드 기본 기능을 쓴다. 이 단계에서는
  Ingress를 바꾸지 않고 배포를 전환 중으로 표시한다. 전환 대상은 라우터 없는 일반 배포뿐이다. P/D
  배포는 처음부터 라우터가 있다.
- 레시피의 기능이 서빙 쪽 변경을 요구하면 전환 버튼은 거절하고, 레시피 다시 적용으로 옮기라고
  안내한다. 첫 기능 목록에서는 `precise_prefix_cache`가 해당한다. vLLM 인자와 포트가 바뀌면 모델
  파드를 다시 띄워야 해서 끊김이 Ingress 교체보다 길어지기 때문이다. 레시피 다시 적용은 이미
  파드를 다시 띄우는 흐름이고 차이를 보여 준다.
- 리컨실러가 라우터 Application이 Synced이면서 Healthy가 된 것을 보면 Ingress를 바꾼다. 모델의
  Ingress를 지우고 같은 호스트와 경로로 라우터 Ingress를 만든다. 끊기는 시간은 Ingress 교체 동안으로
  제한한다. 라우터 Ingress를 만들지 못하면 모델 Ingress를 되살리고 오류를 배포에 기록한다.
- 배포 수정이나 레시피 다시 적용을 저장하면 같은 전환이 함께 일어난다.
- LiteLLM 등록은 바꾸지 않는다. 호스트와 경로가 같다.

### 화면

- **관리자 llm-d 페이지**: 스택 탭과 릴리스 탭. 스택 목록에 릴리스와 켠 기능을 보여 준다. 독립
  스택 만들기 화면의 차트와 EPP 칸은 자유 입력 대신 릴리스 선택으로 바뀌고 values.yaml 편집기는
  그대로 둔다.
- **레시피 폼 라우터 탭**: 일반과 P/D 모두 같은 탭을 쓴다. 기능 체크 목록과 기능별 입력 칸, EPP와
  Envoy 설정, 고급 편집, 기본 릴리스로 렌더링한 values.yaml 미리보기가 있다. 일반 모드의 라우터
  체크 칸은 없어진다.
- **배포 대화상자**: 릴리스 선택, 이미지 태그 칸, 레시피의 기능 목록을 읽기 전용으로 보여 준다.
  P/D가 아니면 사이드카 태그 칸은 없다. 호환되지 않는 기능이 있으면 배포 버튼이 막히고 이유가 나온다.
- **배포 상세 화면**: 라우터 칸에 릴리스, 태그, 켠 기능을 보여 준다. llm-d 없는 배포에는 전환 버튼.
- **배포 목록**: 라우터를 쓰는 배포에 릴리스 이름을 보여 준다.

### API

- `GET/POST /api/admin/llmd/releases`, `PUT /api/admin/llmd/releases/{id}`,
  `POST /api/admin/llmd/releases/{id}/default`, `POST /api/admin/llmd/releases/{id}/archive`.
- `GET /api/admin/llmd/feature-sets`: 코드에 있는 기능 정의 묶음과 기능, 입력 칸 목록. 레시피 폼과
  릴리스 폼이 쓴다.
- `POST /api/admin/serving-recipes/router-render`: 레시피 `router`와 릴리스로 values.yaml과 EPP
  설정 YAML을 렌더링한다. 고급 편집의 출발점과 미리보기에 쓴다. 지금의 `/router-defaults`를 대신한다.
- `POST /api/model-deployments/{id}/router/convert`.
- 배포 생성, 미리보기, 수정 요청에 `llmd_release_id`, `llmd_image_tags`.

## 사용자가 정한 것

- llm-d는 모든 배포에 필수다.
- EPP는 기능 단위로 고르고, 플러그인을 직접 고치는 고급 편집을 남긴다.
- 기능은 레시피에서만 정한다.
- 배포할 때 버전은 관리자가 등록한 릴리스에서 고르고, 이미지 태그를 정할 수 있다.
- llm-d 없는 기존 배포는 관리자가 고를 때 옮긴다.
- 기능 정의는 코드에 둔다.
- 새 배포의 기본 릴리스는 v1.1.0 계열이다.

## 내가 정한 것

- 고급 편집은 기능 선택을 통째로 대신하고 기능 체크를 잠근다. 자동으로 합치지 않는다.
- 기능 정의 묶음은 차트 버전 계열마다 따로 두고, 호환 검사는 배포할 때 한다.
- 쓰이는 릴리스는 차트와 이미지를 바꿀 수 없다.
- 배포 대화상자에서는 이미지 태그만 바꾼다. 레지스트리와 저장소는 릴리스에서 온다.
- 릴리스 관리는 관리자 llm-d 페이지의 새 탭에 둔다.
- 환경 변수와 코드 상수의 현재 값은 마이그레이션에서 첫 릴리스 두 개가 된다.
- 레시피와 배포에 남아 있던 차트, 이미지 고정값은 옮겨 온 릴리스로 보존한다.
- values_yaml이 있던 레시피는 고급 편집으로 옮긴다.
- 팀 운영자와 MCP 배포는 기본 릴리스를 쓴다.
- 검증은 릴리스를 기록하고, 배포 대화상자는 검증된 릴리스를 먼저 고른다.
- 첫 기능 목록은 다섯 개다. 모드별 기본 기능은 지금 동작과 같은 조합이다.
- 정밀 프리픽스 캐시는 첫 버전에서 v1 묶음과 일반 모드에만 둔다. v0.9.0은 별도 render 서비스가
  필요하고, P/D와 함께 쓰는 가이드가 없다.
- `router-v1` 묶음 하나로 v1.0.0과 v1.1.0을 함께 다룬다. 입력 칸마다 최소 차트 버전을 두고, 첫
  기능 목록은 v1.1.0에서만 있는 파라미터를 쓰지 않는다.
- 정밀 프리픽스 캐시는 v1.1.0 가이드처럼 tokenizer 풀을 따로 띄우지 않고, v1.0.0 가이드처럼 모델
  서버의 render를 `endpointDiscovery`로 쓴다. 두 버전 모두 받는 형식이고 띄울 Deployment가 하나
  줄어든다.
- 사이드카 인자는 릴리스가 가진다. 사이드카 인자 이름이 사이드카 이미지 버전을 따르기 때문이다.
  v0.9.0 계열 시드 릴리스는 지금 인자 그대로라서 옮겨 온 P/D 배포의 디코드 파드가 바뀌지 않는다.
- 기본값과 같은 values_yaml은 마이그레이션에서 기능으로 바꾼다. 고급 편집으로 가는 것은 실제로
  플러그인을 고친 레시피뿐이다.
- `extra_values`는 고급 편집과 분리하고 기능을 잠그지 않는다.
- 고급 편집 중에도 잠긴 기능이 vLLM 쪽 요구와 저장 규칙을 계속 정한다. 고급 편집은 쓴 시점의
  기능 정의 묶음을 기록하고, 다른 묶음의 릴리스로는 배포하지 않는다.
- values_yaml 안의 이미지 주소도 고정값으로 보고 릴리스로 보존한다. 기존 배포의 릴리스는 스택의
  `values_snapshot`에 실제로 들어간 값으로 맞춘다.
- 일반 수정은 라우터 values를 다시 렌더링하지 않는다.
- 서빙 쪽 변경이 필요한 기능이 있는 레시피의 배포는 전환 버튼 대신 레시피 다시 적용으로 옮긴다.
- 전환은 라우터가 준비된 뒤 리컨실러가 Ingress를 바꾸는 두 단계로 한다.
- 관리자 llm-d 화면의 독립 스택은 values.yaml 편집기를 유지한다.

## 빌더에게 남긴 것

- 기능 정의 패키지의 내부 모양. 데이터 클래스든 함수든 테스트로 렌더링 결과를 고정하면 된다.
- 마이그레이션 번호와 나누는 방식.
- Ingress 교체의 정확한 순서와 실패 복구 방법. 위의 조건을 지키면 된다.
- 화면 문구와 배치.

## 테스트

- 기능 정의 묶음마다 대표 기능 조합의 렌더링 결과를 고정하는 테스트.
- 포털이 가진 키를 `extra_values`가 덮어쓰려 할 때 400.
- 릴리스에 없는 기능으로 배포하면 400. 보관된 릴리스로 배포하면 400.
- 마이그레이션: 예전 구조 필드 P/D 레시피, 기본값과 같은 values_yaml 레시피, 플러그인을 고친
  values_yaml 레시피, 플러그인 밖의 키만 다른 values_yaml 레시피, 라우터 없는 일반 레시피, 고정값이
  있는 레시피 각각이 기대한 `router`와 릴리스로 옮겨지는지.
- 마이그레이션 뒤 v0.9.0 계열 시드 릴리스로 옮긴 P/D 배포의 매니페스트가 마이그레이션 전과 같은지.
- 고급 편집의 기능 정의 묶음과 다른 묶음의 릴리스로 배포하면 400.
- 입력 칸의 최소 차트 버전보다 낮은 릴리스로 배포하면 400.
- 같은 기능 조합을 v1.0.0과 v1.1.0 릴리스로 렌더링하면 EPP 설정은 같고 이미지만 다른지.
- 일반 수정은 스택 values를 바꾸지 않고, 릴리스나 태그를 바꾸면 다시 렌더링하는지.
- 전환: 버튼은 스택만 만들고 Ingress는 그대로, 리컨실러가 준비된 라우터를 본 뒤 Ingress를 바꾸고,
  실패하면 모델 Ingress가 되살아나는지. 서빙 쪽 변경이 필요한 기능이면 전환이 거절되는지.
- 프런트엔드: tsc, eslint, build, 그리고 가짜 세션 쿠키와 목 API로 레시피 라우터 탭, 배포 대화상자,
  릴리스 탭을 Playwright로 확인.
