# 게이트웨이의 모델별 한도

추론 게이트웨이가 사용자, 팀의 사용자, 키, 팀마다 모델별 RPM과 TPM을 셉니다. 한도는 포털에서 정하고
횟수는 Redis에 셉니다. Redis 주소를 넣지 않으면 기능이 꺼지고 게이트웨이는 요청을 그대로 넘깁니다.

## 켜기 전에 확인할 것

사용자가 LiteLLM 주소로 직접 부를 수 있으면 이 한도는 걸리지 않습니다. LiteLLM은 이 저장소 밖에서
배포되므로, 게이트웨이와 백엔드만 LiteLLM에 닿는지 운영 환경에서 먼저 확인하세요.

## 켜기

게이트웨이에 아래 값이 모두 있어야 동작합니다.

| 값 | 설명 |
|---|---|
| `APP_REDIS_URL` | 횟수를 셀 Redis. 비우면 기능이 꺼집니다 |
| `APP_BACKEND_BASE_URL` | 한도를 물어볼 포털 백엔드 |
| `APP_BACKEND_API_KEY` | 백엔드의 `APP_EXTERNAL_API_KEY`와 같은 값 |

쿠버네티스에서는 `deploy/kustomize/overlays/<환경>/kustomization.yaml`에서 세 가지를 바꿉니다.

1. `components`의 `gateway-redis` 주석을 풉니다. 이미 쓰는 Redis가 있으면 건너뜁니다.
2. 폐쇄망이면 `redis:7-alpine`을 내부 레지스트리에 넣고 `images`에 그 주소를 적습니다.

   ```yaml
   images:
     - name: redis
       newName: registry.example.com/library/redis
       newTag: 7-alpine
   ```

3. `gateway-config`의 `APP_REDIS_URL`에 주소를 넣습니다. 운영에서 위의 Redis를 쓰면
   `redis://prd-gateway-redis:6379/0`입니다.

ConfigMap 이름이 바뀌지 않으므로, 값을 바꾼 뒤에는 게이트웨이를 다시 시작해야 합니다. `docker-compose.yml`에는
Redis와 그 주소가 들어 있으므로 `.env`에 `APP_EXTERNAL_API_KEY`만 정하면 켜집니다. 규칙을 만들기 전에는 아무 요청도
막지 않습니다.

함께 배포되는 Redis에는 비밀번호가 없고, NetworkPolicy가 게이트웨이 파드만 들어오게 합니다. 네트워크 플러그인이
NetworkPolicy를 지원하지 않으면 같은 클러스터의 다른 파드가 횟수를 지울 수 있습니다. 비밀번호가 있는 Redis를 쓰면
`redis://:<비밀번호>@<주소>:6379/0`을 `gateway-config` 대신 `gateway-secrets`에 넣고 `gateway-config`의 줄은 지우세요.

횟수는 2분 뒤에 지워지므로 디스크에
저장하지 않습니다. Redis Cluster는 지원하지 않습니다.

## 한도 정하기

- 모델 상세의 **한도** 탭에서 기본 한도와 예외를 정합니다.
- 사용자 상세 화면의 아래쪽과 팀 상세의 **예산·한도** 탭에서 그 대상에 적용되는 한도를 보고 예외를 만듭니다. 키의 예외는 사용자 상세에서만 만듭니다.
- 키의 기본 한도는 외부 시스템용 키처럼 포털 사용자가 없는 키에도 걸립니다. 이런 키의 예외는 화면에서 만들 수 없습니다.
- 사용자는 한도를 대상마다 한 곳에서 봅니다. 모델 전체의 TPM과 RPM이 맨 위에, 모델별 값이 그 아래에 나옵니다.
  키와 팀의 모델별 한도가 LiteLLM과 게이트웨이에 모두 있으면 작은 값을 보여줍니다.

  | 한도 | 보이는 곳 |
  |---|---|
  | 개인 | **개인** 화면의 **개요** 탭 |
  | 팀, 팀의 사용자 | 팀 화면의 **개요** 탭 |
  | 키 | **내 전체 키** 화면, **개인** 화면과 팀 화면의 **내 키** 탭 |

개인 키와 팀 키는 따로 셉니다. 개인 키에는 개인과 키 한도가, 팀 키에는 팀, 팀의 사용자, 키 한도가 걸립니다.

예를 들어 A 모델의 기본 한도가 개인 100, 팀의 사용자 60, 키 30 RPM이면 키 하나로는 1분에 30번까지 부를 수 있습니다.
한 사람이 한 팀에서 만든 키는 모두 합쳐 60번, 개인 키는 모두 합쳐 100번까지입니다. 팀 키를 써도 개인 키의 100번은 줄지 않습니다.

LiteLLM에 정한 사용자 전체 TPM과 RPM은 다릅니다. LiteLLM은 이 한도에 팀 키도 함께 셉니다.

- 적용되는 한도를 모두 지켜야 통과합니다. 막힌 요청은 어느 횟수에도 더하지 않습니다.
- 예외는 기본 한도를 통째로 대신합니다. 예외의 빈칸은 무제한입니다.
- 바꾼 값은 30초 안에 반영됩니다.
- LiteLLM에 있는 한도도 계속 걸리고, 작은 값이 먼저 막습니다.

## 세는 방법

- 매 분 0초에 새로 셉니다. 분이 바뀌는 순간에는 짧은 시간에 한도의 두 배까지 부를 수 있습니다.
- TPM은 입력과 출력의 합입니다. 시작할 때 예상치를 잡아 두고 응답이 끝나면 실제 값으로 고칩니다.
- 실패한 요청은 RPM에는 세고 토큰은 돌려줍니다. 토큰 수가 없는 응답에는 RPM만 적용됩니다.
- 요청에 적은 모델 이름으로 셉니다. LiteLLM에 별칭이 있으면 별칭에도 규칙을 만들어야 합니다. 배포 ID, 배포의 `litellm_params.model`, Claude Code가 쓰는 `claude-router-…`와 `[1m]`이 붙은 이름은 원래 모델로 셉니다. 한 배포 이름을 여러 모델이 같이 쓰면 그 모델들의 한도를 모두 지켜야 합니다.
- 한 요청에 여러 모델을 적거나 `fallbacks`에 다른 모델을 적으면 적힌 모델마다 셉니다. 한 요청에는 모델을 16개까지 적을 수 있습니다.
- `/v1/batches`로 나중에 처리되는 요청은 세지 않습니다. `/v1/responses`의 `background: true` 요청은 RPM에는 세고, 토큰은 예상치만 셉니다.
- 토큰 수만 물어보는 `/v1/messages/count_tokens`와 `/v1/responses/input_tokens`는 세지 않습니다.
- LiteLLM의 `litellm_key_header_name`으로 정한 헤더의 키는 게이트웨이가 알지 못해 세지 않습니다.

막히면 429와 `Retry-After`로 답하고, 어떤 한도에 걸렸는지 적습니다.

```
Rate limit reached for model A: 100 requests per minute per user (personal keys). Try again in 23 seconds.
```

## 문제가 생겼을 때

한도 때문에 호출이 멈추지 않도록, Redis나 백엔드에 닿지 못하면 요청을 통과시키고 게이트웨이 로그에 남깁니다.

| 게이트웨이 로그 | 뜻 |
|---|---|
| `Redis cannot count rate limits, letting requests through` | Redis에 닿지 못해 한도 없이 통과했습니다 |
| `Could not read the rate limits, using the last known ones` | 백엔드가 답하지 않아 10분 안에 받은 한도를 쓰고 있습니다 |
| `Could not read the rate limits, letting requests through` | 백엔드가 답하지 않고 기억한 한도도 없어 통과했습니다 |

기능을 끄려면 `APP_REDIS_URL`을 비우고 게이트웨이를 다시 시작합니다. 정해 둔 한도는 지워지지 않습니다.
