# 포털 관리자 MCP (Claude Code 연결)

포털 super user가 Claude Code(VS Code 확장 또는 CLI)에서 포털의 레시피를 관리하고 배포를 진단·복구할 수 있게
백엔드가 MCP 서버를 `/mcp`로 제공합니다. 로그인은 Keycloak OAuth(authorization code + PKCE)로
하고, 설정 파일에는 키·비밀번호·토큰을 넣지 않습니다. Claude Code가 토큰을 직접 보관하고(macOS는
키체인, Linux·Remote-SSH 등은 `~/.claude/.credentials.json`) 스스로 갱신합니다.

> 백엔드 Helm chart의 `ingress.mcp`(`portal-mcp.example.com`)는 별도 서비스인 예산 조회 MCP(`mcp/`)이고,
> 이 문서의 MCP와는 다릅니다. 이 MCP는 백엔드 호스트의 `/mcp`입니다.

- **super user만** 결과를 받습니다. 그 외 사용자는 모든 도구에서 `super user only`만 받습니다.
- 활성화하면 super user가 레시피를 저장하고 실제 Kubernetes 배포를 생성·갱신할 수 있습니다.
- 기본값은 꺼져 있습니다(`APP_MCP_ENABLED=false`).

## 1. Keycloak 클라이언트 준비 (운영)

어떤 클라이언트를 쓸지는 운영자가 정합니다(기존 클라이언트든 새 클라이언트든, public이든
confidential이든). 포털은 설정으로 받은 클라이언트 id와 audience만 확인합니다. 고른 클라이언트는
다음을 만족해야 합니다.

- [ ] **MCP 전용 클라이언트**일 것. 포털 REST API는 이 클라이언트로 발급된 토큰(`azp`)을 MCP 설정이 꺼져
      있어도 401로 거절합니다. 그래서 다른 앱이 이 클라이언트 토큰으로 포털 API를 부르고 있다면 그 앱이 깨집니다.
      특히 포털 로그인 클라이언트(`APP_KEYCLOAK_CLIENT_ID`, 기본 `litellm-portal`)와 같으면 백엔드가 시작하지 않습니다.
- [ ] Standard flow 켜기, PKCE `S256` 필수. Implicit flow, direct access grants는 필요 없습니다.
- [ ] Valid redirect URI: `http://localhost:8765/callback` (Claude Code를 `--callback-port 8765`로 고정).
- [ ] **offline token 금지**: Client scopes에서 `offline_access`를 optional scope에서 제거합니다.
      로그인은 Keycloak SSO 세션 동안만 유지되고, 세션이 끝나면 브라우저로 다시 로그인합니다.
- [ ] realm의 **Revoke Refresh Token 끄기**(Realm settings → Tokens). 끌 수 없으면 Refresh Token Max Reuse를
      1 이상으로 둡니다. 켜져 있고 재사용이 0이면, 같은 저장 토큰을 가진 Claude Code 프로세스 둘이 차례로
      갱신하는 순간 Keycloak이 그 로그인 전체를 끊습니다. 값 1은 프로세스 둘까지 견딥니다.
- [ ] Audience 매퍼 추가: Mapper type `Audience`, Included Custom Audience = `APP_MCP_TOKEN_AUDIENCE`
      값(기본 `portal-mcp`), Add to access token 켜기.
- [ ] 토큰에 포털 로그인과 같은 정보가 실리게 하기: default client scopes에 `basic`(`sub`), `profile`,
      `roles`, Full scope allowed 켜기, 포털 클라이언트와 같은 `preferred_username` 매퍼, 그리고 포털에서
      super user 판정에 쓰는 신호(realm role, `litellm-portal` client role 매퍼, 또는 `APP_ADMIN_GROUPS`용
      groups 매퍼)를 똑같이 붙입니다.

로컬 realm 파일(`deploy/keycloak/litellm-realm.json`, `deploy/helm/litellm-platform/files/litellm-realm.json`)에는
이 조건을 만족하는 샘플 public 클라이언트 `portal-mcp`가 들어 있습니다. 운영 realm에는 자동으로
들어가지 않으니 위 체크리스트대로 직접 만들어야 합니다.

## 2. 백엔드 설정

| env | 기본값 | 설명 |
|---|---|---|
| `APP_MCP_ENABLED` | `false` | `true`일 때만 `/mcp`를 엽니다. |
| `APP_MCP_PUBLIC_URL` | (빈 값) | 외부에서 접근하는 MCP URL. 켤 때 필수이며 경로가 정확히 `/mcp`여야 합니다. 예: `https://portal-api.example.com/mcp` |
| `APP_MCP_CLIENT_ID` | `portal-mcp` | 위에서 고른 Keycloak 클라이언트 id(토큰의 `azp`). |
| `APP_MCP_TOKEN_AUDIENCE` | `portal-mcp` | 그 클라이언트의 audience 매퍼가 넣는 값(토큰의 `aud`). |

- kustomize: `deploy/kustomize/overlays/{dev,stg,prd}/kustomization.yaml`의 backend 설정.
- Helm: `deploy/helm/litellm-platform/values.yaml`의 `backend.env`.
- 백엔드 호스트(`ingress.backend.host`, 경로 `/`)로 들어오는 `/mcp`와
  `/.well-known/oauth-protected-resource/mcp`가 그대로 백엔드에 닿아야 합니다. 별도 ingress 설정은 필요 없습니다.
- 여러 replica에서 sticky session 없이 동작합니다(stateless).
- 설정이 잘못되면(공개 URL 누락, 경로가 `/mcp`가 아님 등) 백엔드가 시작할 때 바로 실패합니다.
  `APP_MCP_CLIENT_ID`가 포털 로그인 클라이언트와 같으면 MCP가 꺼져 있어도 시작하지 않습니다.

## 3. Claude Code 연결

각 super user가 자기 PC에서 한 번 등록합니다. VS Code 확장도 같은 설정을 씁니다.

```bash
# public 클라이언트
claude mcp add --transport http --client-id portal-mcp --callback-port 8765 \
  portal https://portal-api.example.com/mcp

# confidential 클라이언트: --client-secret 을 붙이면 시크릿을 물어보고 토큰과 같은 곳에 보관합니다
claude mcp add --transport http --client-id <client-id> --client-secret --callback-port 8765 \
  portal https://portal-api.example.com/mcp
```

모든 프로젝트에서 쓰려면 `--scope user`를 추가합니다.

로그인:

- Claude Code 안에서 `/mcp` → `portal` → 로그인. 브라우저에 Keycloak 로그인 화면이 열립니다.
- 터미널에서는 `claude mcp login portal`.
- 브라우저가 `localhost:8765`로 돌아오지 못하는 환경(예: 포트 포워딩 없는 VS Code Remote-SSH)에서는
  `claude mcp login portal --no-browser`로 URL을 받아 로그인한 뒤, 브라우저 주소창의 callback URL을
  붙여 넣습니다.

로컬(compose)에서는 compose가 MCP를 켜 둡니다(`APP_MCP_ENABLED` 기본 `true`).

```bash
# 백엔드 이미지에 mcp SDK와 새 코드를 넣으려면 --build 가 필요합니다
docker compose up -d --build backend
# Keycloak은 realm이 이미 있으면 import를 건너뜁니다. 샘플 클라이언트 portal-mcp를 넣으려면
# 컨테이너를 새로 만듭니다(계정 sub가 바뀌므로 로컬은 APP_KEYCLOAK_SUB_PINNING=off 가 기본입니다)
docker compose up -d --force-recreate keycloak

claude mcp add --transport http --client-id portal-mcp --callback-port 8765 \
  portal http://localhost:8002/mcp
```

그다음 `/mcp`에서 `admin001`로 로그인합니다.

## 4. 도구

포털 UI와 같은 데이터를 조회하는 도구는 다음과 같습니다.

| 도구 | 내용 |
|---|---|
| `whoami` | 이 세션이 어떤 포털 사용자로 동작하는지(사용자 id, 역할) |
| `list_clusters` | 배포 대상 Kubernetes 클러스터 (kubeconfig는 포함하지 않음) |
| `list_gpu_types` | GPU 종류별로 제공하는 클러스터, resource key, VRAM |
| `list_gpu_profiles(cluster_id)` | 한 클러스터의 GPU 프로필 |
| `list_storages` / `get_storage(storage_id)` | 모델 스토리지와 클러스터별 바인딩, 사용처 |
| `list_recipes` / `get_recipe(recipe_id)` | 서빙 레시피 (모델 경로, 이미지, 엔진 인자, GPU, env 등) |
| `list_deployments` / `get_deployment(deployment_id)` | 모델 배포와 상태, llm-d 스택 |
| `get_deployment_events(deployment_id, limit)` | 배포의 상태 이벤트 (최신순, 최대 500) |
| `serving_overview` | 모델별 레시피 → 배포 → 벤치마크 → 카탈로그 진행 현황 |

레시피 편집과 배포 복구에는 다음 도구를 사용합니다.

| 도구 | 동작 |
|---|---|
| `preview_recipe`, `create_recipe` | 레시피 YAML과 경고를 미리 보거나 검증한 레시피를 저장합니다. |
| `update_recipe(recipe_id, patch)` | 저장된 레시피를 부분 수정하고 수정본과 경고를 반환합니다. 중첩 객체는 키별로 병합하고 배열은 통째로 교체합니다. `null`은 해당 키를 제거하며 필수 필드는 검증합니다. |
| `deploy_from_recipe` | 저장한 레시피 ID와 배포별 설정을 받아 배포 ID와 각 Kubernetes Deployment의 UID·generation이 담긴 `rollout`을 반환합니다. PD의 replica는 `prefill_replicas`, `decode_replicas`로 각각 지정합니다. |
| `get_rollout_status` | 배포 ID와 방금 받은 `rollout`으로 이번 변경이 반영됐는지 확인합니다. 다른 변경이 먼저 적용되면 해당 풀의 상태가 `Superseded`입니다. PD는 라우터의 Argo CD 상태도 확인합니다. |
| `get_deployment_diagnostics` | `aggregated`, `prefill`, `decode`, `router` 중 하나를 지정해 Pod 상태와 이벤트, 컨테이너 현재·직전 로그를 읽습니다. 클러스터 자격 증명에 Pod·로그 조회와 core Event 목록 권한이 필요합니다. |
| `preview_deployment_recipe_patch` | 배포 ID와 JSON Merge Patch를 받아 공유 레시피에서 수정될 필드, 해당 배포에서 달라지는 YAML과 `preview_id`를 반환합니다. 배열은 교체하고 `null`은 키를 지웁니다. |
| `apply_deployment_recipe_patch` | 같은 배포 ID, 패치, `preview_id`로 적용합니다. 적용 시점에 대상과 변경 내용을 다시 확인하고, 연결된 공유 레시피를 갱신하고 지정한 배포 하나에만 재적용합니다. 다른 배포의 미리보기이거나 변경 내용이 달라졌으면 409를 반환합니다. |
| `scale_deployment(deployment_id, replicas, role)` | 실행 중인 배포의 replica 수를 바꿉니다. 화면의 replica "적용" 버튼과 같은 동작이며, 레시피는 바꾸지 않습니다. PD 배포는 `role`에 `prefill` 또는 `decode`를 지정해 그 풀만 바꾸고, 일반 배포는 `role`을 비웁니다. `0`이면 Pod만 내리고 배포는 남습니다. 이전 개수와 새 개수를 반환합니다. 검증 작업이 만든 배포와, `replace` 롤아웃에서 1개로 줄이는 경우는 거부합니다. 바꾼 뒤에는 `rollout` 없이 `get_rollout_status`로 준비 상태를 봅니다. |
| `delete_deployment(deployment_id, confirm_model_name)` | 배포를 삭제합니다. Kubernetes 객체, 이 배포가 만든 llm-d 라우터, LiteLLM 항목, 포털 행이 모두 지워지며 되돌릴 수 없습니다. 잘못된 id로 지우는 일을 막기 위해 `get_deployment`에서 읽은 배포의 `model_name`을 그대로 `confirm_model_name`에 넣어야 합니다. 검증 작업이 만든 배포는 거부합니다. |
| `preview_model_registration(deployment_id, model_name)` | LiteLLM에 등록하면 보낼 내용을 보여 줍니다. 호출 이름, provider 모델, 주소, 준비 여부, 같은 이름의 다른 연결 수, 저장된 가격이 들어 있습니다. `api_base_candidates`에는 기본 주소(저장된 주소가 없으면 https)와 같은 주소의 다른 scheme이 들어 있습니다. 아무 곳에도 요청을 보내지 않습니다. |
| `test_model_connection(deployment_id, api_base, allow_plain_http)` | Ready인 배포에 LiteLLM이 자기 네트워크에서 https와 http로 각각 짧은 chat 요청을 보내 성공 여부나 오류를 알려 줍니다. 등록은 하지 않습니다. 서빙 API 키는 배포 자신의 호스트(인그레스, 라우터, 저장된 주소)에만 보내고, 다른 호스트는 키 없이 시험합니다. 키가 있는 서빙의 http 후보는 `allow_plain_http=true`일 때만 시험합니다(사용자 동의 필요). 요청을 보내므로 읽기 전용 도구로 표시하지 않았습니다. |
| `register_model(deployment_id, input_cost_per_million_tokens, output_cost_per_million_tokens, cache_read_cost_per_million_tokens, model_name, api_base)` | 배포를 LiteLLM에 등록합니다. 가격 세 개(USD / 1M 토큰: 입력, 출력, 캐시 입력)는 필수입니다. `api_base`는 기본 주소를 바꿀 때만 넣습니다(예: 사내망에서 http를 쓰는 경우). 가격과 주소는 배포에 저장되어 이후 재등록(설정 변경 뒤나 포털 화면에서의 등록)에도 그대로 쓰입니다. 아직 Ready가 아니면 요청만 기록하고, Ready가 되면 등록됩니다. 이미 등록돼 있으면 새 항목을 만든 뒤 이전 항목을 지웁니다. |
| `unregister_model(deployment_id)` | LiteLLM 항목을 지워 더는 호출되지 않게 하거나, 대기 중인 등록 요청을 취소합니다. 배포는 계속 실행되고 저장된 가격과 주소도 남습니다. |
| `list_model_prices` | LiteLLM의 모든 모델 항목의 기본 가격(USD / 1M 토큰)과, 포털 배포라면 그 모델 경로·GPU 종류와 개수·서빙 방식을 보여 줍니다. 비슷한 모델을 참고해 가격을 정할 때 씁니다. 자격 증명은 반환하지 않습니다. |
| `smoke_test_deployment` | 준비된 배포의 고유 LiteLLM 등록 ID로 짧은 chat completion을 수행하고 실제 응답을 처리한 모델 ID까지 확인합니다. |
| `list_model_access_groups` | Model Access Group(모델의 `model_info.access_groups` 라벨) 목록입니다. 그룹마다 모델과, 개인 권한에 그 그룹을 가진 사용자 수가 나옵니다. 모델마다 그룹에 넣을 수 있는지(LiteLLM DB에 등록된 모델만 가능, config.yaml 모델은 불가)도 나옵니다. |
| `add_model_to_model_access_group(model_name, group, create_if_missing)` | 모델(호출 이름)을 Model Access Group에 넣습니다. models 목록에 그 그룹 이름을 가진 팀·키·사용자가 이 모델을 호출할 수 있게 됩니다. 그룹이 없으면 거부하고, `create_if_missing=true`일 때만 새로 만듭니다. 관리자 Access Group 화면과 같은 규칙을 씁니다. |
| `remove_model_from_model_access_group(model_name, group)` | 모델을 Model Access Group에서 뺍니다. 그룹에는 모델이 하나 이상 남아야 하고(비우려면 그룹을 지웁니다), config.yaml 모델은 뺄 수 없습니다. |
| `list_unified_access_groups` | Access Group(LiteLLM의 `AccessGroupTable`, 팀·키에 id로 붙는 그룹) 목록입니다. 그룹마다 모델과 붙어 있는 팀이 나옵니다. |
| `add_model_to_unified_access_group(access_group, model_name)` | 모델을 Access Group에 넣습니다. `access_group`은 id나 이름이며, 같은 이름이 여럿이면 id를 달라고 거부합니다. 그 그룹이 붙은 팀은 자기 models 목록에 없는 모델도 호출할 수 있게 됩니다. 그룹의 MCP 서버, 에이전트, 팀, 키는 건드리지 않습니다. |
| `remove_model_from_unified_access_group(access_group, model_name)` | 모델을 Access Group에서 뺍니다. |
| `grant_model_to_user(user_id, model_name, allow_pregrant)` | 한 사용자의 개인 권한(LiteLLM 사용자 `models`)에 모델이나 Model Access Group을 더합니다. LiteLLM은 이 권한을 팀이 없는 개인 키에만 적용하고, 팀 키는 팀 권한을 따릅니다. 모든 모델 권한을 가진 사용자는 그대로 둡니다. 포털에 로그인한 적이 없는 사용자는 거부하고, `allow_pregrant=true`일 때만 미리 권한을 줍니다(첫 로그인 때 기본 팀 배치는 그대로 됩니다). |
| `revoke_model_from_user(user_id, model_name)` | 사용자 개인 권한에서 모델이나 그룹을 뺍니다. 남는 것이 없으면 "개인 권한 없음"이 됩니다(LiteLLM에서 모든 모델을 뜻하는 빈 목록은 쓰지 않습니다). 이미 만든 개인 키는 지우지 않습니다. 모든 모델 권한을 가진 사용자에게서는 한 모델만 뺄 수 없으니 먼저 개인 권한을 직접 선택으로 바꿔야 합니다. |
| `get_model_access(model_name)` | 누가 이 모델을 호출할 수 있는지 보여 줍니다. 모델의 Model Access Group, 개인 권한으로 닿는 사용자와 그 경로, models 목록으로 닿는 팀, 이 모델이 든 Access Group과 그 팀이 나옵니다. |

예를 들어 `list_recipes`에서 찾은 ID로 `update_recipe`에 `{"engine_args":{"max-model-len":8192}}`를 보내면 해당 인자만 바뀝니다. 새 배포와 명시적으로 레시피를 재적용하는 배포가 수정본을 사용합니다.

예를 들어 decode가 알 수 없는 엔진 인자로 재시작한다면 직전 로그에서 인자명을 확인하고
`{"pd_config":{"decode":{"engine_args":{"해당-인자":null}}}}`로 해당 배포의 변경을 미리 봅니다.
diff에서 decode 변경을 확인한 뒤 같은 배포에 적용합니다. 같은 레시피를 쓰는 다른 배포는 현재 설정으로 계속 실행합니다. 해당 배포에서 레시피를 명시적으로 재적용하거나 이 레시피로 새 배포를 만들면 수정본을 사용합니다.
추가 복구가 필요하면 같은 배포 ID로 다시 미리 보고 적용합니다. 공유 라우터 설정은 복구 도구로 변경할 수 없습니다. 새 풀들이 Ready이고 라우터가 Synced/Healthy가 되면
`smoke_test_deployment`를 호출합니다. 이 검증은 LiteLLM 등록, chat completions 지원 및 프록시의
`x-litellm-model-id` 응답 헤더를 사용합니다. 로그에 GPU 할당 대기 등 외부 원인이 보이면 그 상태와 근거를 보고합니다.

모델 등록은 다음 순서로 합니다. `preview_model_registration`으로 보낼 내용을 확인하고 `test_model_connection`으로 주소를 시험합니다.
기본 주소는 `https://<인그레스 호스트>/v1`(PD는 라우터 주소)입니다. 사내망에서 인그레스에 TLS가 없거나 LiteLLM이 믿지 않는
인증서를 쓰면 https 후보는 실패합니다. 서빙에 API 키가 있으면 http 후보는 그 키를 평문으로 보내게 되므로, MCP 클라이언트가
사용자에게 알리고 동의를 받은 뒤 `allow_plain_http=true`로 다시 시험합니다. http가 되면 역시 동의를 받은 뒤에만 그 주소를
`register_model`의 `api_base`로 넘깁니다. 연결 시험은 백엔드가 아니라 LiteLLM이 직접 보내므로 실제 호출과 같은 경로를 시험합니다.

가격은 사용자에게 받거나, `list_model_prices`에서 비슷한 모델(같은 계열, 비슷한 크기, 같은 GPU 구성)의 가격을 참고해
제안하고 사용자가 받아들인 값으로 등록합니다. 세 가격은 모두 `litellm_params`로 보냅니다. LiteLLM 1.102.0부터는
`model_info`로 보낸 가격을 저장하지 않습니다.

이미 등록된 모델을 다시 등록하면 새 항목이 이전 항목의 가격과 Model Access Group을 그대로 받습니다. 등록을 해제하면 두 값을
배포에 보관했다가 다음 등록 때 씁니다. LiteLLM에 직접 넣은 그 밖의 설정은 옮기지 않습니다.

등록한 모델을 누가 쓸 수 있게 할지는 세 가지 방법이 있고, LiteLLM에서 서로 다른 장치입니다.
Model Access Group은 모델에 붙는 라벨이고, 팀·키·사용자의 models 목록에 그룹 이름을 넣어 줍니다(포털의 관리자 Access Group 화면이 관리합니다).
Access Group(unified)은 LiteLLM의 `/v1/access_group`으로 관리하는 별도 그룹으로, 팀·키에 id로 붙고 팀 자신의 models가 거부한 모델을 이 그룹에서 다시 찾습니다(포털은 지금 보여 주기만 합니다).
개인 권한은 한 사용자의 개인 키에만 적용됩니다. 사용자가 그냥 "Access Group"이라고 하면 MCP 클라이언트가 어느 쪽인지 묻도록 서버 지침에 적었습니다.
바꾼 뒤에는 `get_model_access`로 결과를 확인합니다.

## 5. 토큰과 보안

- MCP 토큰은 MCP에서만 받습니다. 같은 토큰을 포털 REST API에 `Authorization: Bearer`로 보내면 401입니다.
  반대로 포털 로그인 토큰은 MCP에서 401입니다. 구분은 `aud`와 `azp`(발급 클라이언트)로 합니다.
- MCP는 받은 토큰을 다른 서비스로 전달하지 않습니다. 도구는 백엔드 안에서 그 사용자로 실행됩니다.
- offline token을 쓰지 않으므로 SSO 세션이 끝나면(로컬 realm 기준 2시간 미사용 또는 최대 12시간)
  다시 로그인해야 합니다. Claude Code는 401을 받으면 재로그인을 안내합니다.
- MCP 로그인은 브라우저의 SSO 세션에 합류합니다. 포털에 로그인해 둔 브라우저로 MCP에 로그인하면
  비밀번호를 다시 묻지 않고 같은 세션을 씁니다. 그래서 최대 수명은 MCP에 로그인한 시각이 아니라 그
  브라우저 세션이 시작된 시각부터 세고, 그 브라우저에서 포털을 로그아웃하면 MCP 로그인도 함께 끝납니다.

## 6. 문제 해결

| 증상 | 확인할 것 |
|---|---|
| 로그인 후에도 계속 401 | 클라이언트의 audience 매퍼 값이 `APP_MCP_TOKEN_AUDIENCE`와 같은지, `APP_MCP_CLIENT_ID`가 그 클라이언트 id인지, `APP_KEYCLOAK_BASE_URL`이 토큰의 `iss`와 같은 주소인지. 토큰에 실제로 실린 값은 백엔드 로그의 `admin-mcp token rejected:` 줄에 `aud`, `azp`, `iss`로 남습니다. |
| 도구 호출이 실패함 | 백엔드 로그의 `admin-mcp call failed:` 줄을 봅니다. 한 줄에 `tool`(도구), `user`(포털 사용자 id), `kind`(오류 종류), `reason`(사유)이 남습니다. `kind`는 `http_<상태 코드>`, `kubernetes_<상태 코드>`, `k8s_not_configured`, `invalid_argument`, `refused`, `unexpected` 중 하나이고, `unexpected`이면 바로 아래에 traceback이 이어집니다. Kubernetes 오류의 `reason`에는 호출자에게 보이지 않는 클러스터의 메시지까지 들어갑니다. 토큰과 도구 인자 값은 로그에 남기지 않습니다. |
| `super user only` | 그 사용자가 포털에서 super user인지(포털 로그인 시 판정과 같은 role/group 신호가 토큰에 실리는지) |
| `Your account needs to be verified. Contact an administrator.` | 사용자 id가 다른 Keycloak 계정에 고정되어 있음(`APP_KEYCLOAK_SUB_PINNING`) |
| Keycloak `Invalid parameter: redirect_uri` | 클라이언트 redirect URI가 `http://localhost:8765/callback`인지, `--callback-port 8765`로 등록했는지 |
| Claude Code가 `Protected resource ... does not match ...` 오류 | `APP_MCP_PUBLIC_URL`이 `claude mcp add`에 넣은 URL과 정확히 같은지(스킴·호스트·포트·`/mcp`) |
| Keycloak `Client not found` (로컬) | Keycloak 컨테이너를 `--force-recreate`로 새로 만들었는지 |
| 쓰는 도중 로그인이 끊기고 다시 로그인하라고 함 | Keycloak 서버 로그에서 `type="REFRESH_TOKEN_ERROR"`이고 `clientId`가 MCP 클라이언트인 줄의 `reason`을 봅니다(문구는 Keycloak 26.3 기준). `Token is not active`: SSO 세션이 만료됐습니다. 최대 수명은 브라우저 세션이 시작된 시각부터 셉니다(5장). `Session not active`: 그 브라우저에서 로그아웃했거나 세션이 종료됐습니다. `Maximum allowed refresh token reuse exceeded` 또는 `Session doesn't have required client`: Revoke Refresh Token 때문입니다(1장). |
| `/mcp`가 401인데 백엔드 로그에 `admin-mcp token rejected`가 없음 | 토큰 없이 온 요청입니다. 로그인이 끊긴 뒤이거나 아직 로그인하지 않은 Claude Code이고, 백엔드가 토큰을 거절한 것은 아닙니다. 거절한 경우에는 `admin-mcp token rejected:` 줄에 이유(`reason`)와 토큰에 적힌 `claimed_user`, `sub`, `azp`, `aud`, `iss`, `exp`, `alg`가 남습니다. 이 값들은 서명을 확인하지 않고 읽은 것이므로 누가 호출했는지의 증거가 아니라 설정과 비교하는 용도입니다. |

## 레시피 자동 생성·반복 최적화

모델만 지정해 초안부터 만들고 성공한 후보도 계속 개선하려면 MCP 클라이언트에서
`get_recipe_search_guide`를 먼저 읽고 `conditions.search`가 있는 검증 작업을 시작합니다.
포털에서 만든 작업은 상세의 `MCP 실행 요청 복사`를 Claude Code/Codex에 전달합니다.
클라이언트가 레시피를 작성하고, 포털 워커가 고정된 한도 안에서 실행·측정·선정·최종 공개를 담당합니다.
연결이 끊기면 새 작업을 만들지 말고 같은 ID로 `get_recipe_search_context`를 호출합니다.

[실행 조건, 종료 기준, 폐쇄망 준비와 검증 방법](recipe-validation.md#레시피-자동-생성과-반복-최적화)을 참고하세요.
