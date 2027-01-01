# llm-d Feature Structure Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A router feature can add chart values, name the images and the chart version it needs, name its EPP plugins and set the picker; a release can hold more than three images.

**Architecture:** Features stay defined in code (`backend/app/services/llmd_features`). A feature declares its images and its minimum chart version as data and returns chart values from a function; `llmd_render.router_values` merges those values and writes the feature's images from the release. No real feature uses the new parts yet: a feature that exists only in the tests writes the predictor config of chart v1.1.0, and the developer check (`llmd_chart_check`) renders it with the real chart and the real EPP.

**Tech Stack:** Python 3.11, FastAPI, pydantic, SQLAlchemy async, alembic, PyYAML, pytest. `helm` and Docker only for the developer check. No new library.

**Spec:** `docs/superpowers/specs/2027-01-02-llmd-feature-structure-design.md`

## Global Constraints

- The chart values of every router rendered today stay the same to the byte. Task 1 pins 32 of them. A change there restarts deployed routers.
- A feature never writes an image address. Addresses come from the release only.
- A feature's values and a recipe's extra values never override each other silently: the recipe is refused, and the message names the key and the feature.
- No screen change. `feature_sets_payload()` and the release responses only gain keys.
- One migration (one column). No new environment variable.
- API errors in English. Ruff line length 120.
- Run tests from `backend/` with the backend's virtualenv and `APP_DATABASE_URL=postgresql+asyncpg://none:none@127.0.0.1:1/none`. Never run a backend script without `APP_DATABASE_URL`.
- The whole backend suite has 30 known failures on `main` (they need Postgres, or depend on the order of the tests). "No new failure" means the same list as a run before the change.

## Review Focus

- A release row or a deployment written before this change: `extra_images` is `None` on the object, `llmd_image_tags` has no new key. Everything reads that as "no extra image". (Task 3)
- Today's release form sends PUT without `extra_images`: a used release keeps its stored images and answers 200. (Task 3)
- A router with an advanced EPP config and a feature switched on: the feature's chart values and images are still written. (Task 5)
- Extra values that put a non-mapping above a feature's key (`router: {latencyPredictor: null}`): refused like a direct hit. (Task 5)
- A feature value that is a list or an empty mapping counts as one value: extra values may set neither that path nor anything below it. (Task 5)

---

### Task 1: Pin the values of today's routers

**Files:** Create `backend/tests/test_llmd_router_values_pinned.py`, `backend/tests/data/llmd_router_values/router-v1.yaml`, `backend/tests/data/llmd_router_values/router-v0.9.yaml`.

**Interfaces:** Consumes `llmd_chart_check.release_for`, `llmd_chart_check.cases`, `pd_router.dump_values`. Produces the two data files: a mapping of case name to the text `dump_values(case.values)`, in the order of `cases()`. No later task edits them.

- [ ] Write the test:

```python
from app.services import llmd_chart_check as check
from app.services.pd_router import dump_values

DATA = Path(__file__).parent / "data" / "llmd_router_values"
RELEASES = {
    "router-v1": {"chart_version": "v1.1.0", "epp_image": "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.1.0",
                  "envoy_image": "docker.io/envoyproxy/envoy:distroless-v1.40.2"},
    "router-v0.9": {"chart_version": "v0.9.0", "epp_image": "ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.9.0",
                    "envoy_image": "docker.io/envoyproxy/envoy:distroless-v1.33.2"},
}
COUNTS = {"router-v1": 17, "router-v0.9": 15}


@pytest.mark.parametrize("feature_set", sorted(RELEASES))
def test_the_values_of_todays_routers_are_the_pinned_ones(feature_set):
    pinned = yaml.safe_load((DATA / f"{feature_set}.yaml").read_text())
    cases = check.cases(check.release_for(feature_set=feature_set, **RELEASES[feature_set]))
    assert [case.name for case in cases] == list(pinned)
    assert len(pinned) == COUNTS[feature_set]
    for case in cases:
        assert dump_values(case.values) == pinned[case.name], case.name
```

- [ ] Run it: it fails, the data files are missing.
- [ ] Write the two files from the code as it is on `main`, with a throwaway script, before any other task. Not by hand.
- [ ] Run it: it passes. Change one character in one file: it fails. Restore. Commit.

### Task 2: Plugin names, the picker, and what a feature can declare

**Files:** Modify `backend/app/services/llmd_features/model.py`, `render.py`, `__init__.py`; `backend/tests/conftest.py`. Create `backend/tests/llmd_trial.py`, `backend/tests/test_llmd_feature_structure.py`.

**Interfaces, produces:**

```python
# model.py
@dataclass(frozen=True)
class ImageSlot:
    key: str
    label_key: str
    values_path: str  # dotted, where the chart takes the image

@dataclass(frozen=True)
class ValuesCtx:
    mode: str
    engine: str
    epp_replicas: int

# new fields, all with defaults
Feature.min_chart_version: str | None = None
Feature.images: tuple[str, ...] = ()
Feature.chart_values: Callable[[dict, ValuesCtx], dict] | None = None  # compare=False, repr=False, like contribute
FeatureSet.images: dict[str, ImageSlot]  # default_factory=dict

RenderCtx.add_plugin(stage, type_, parameters=None, *, name: str | None = None) -> None
RenderCtx.set_picker(type_: str, parameters: dict | None = None) -> None
```

- A plugin is told apart by `name or type_`. Adding one that is already there is dropped, as today. A named plugin is written with the keys `name`, `type`, `parameters` in that order, and profile entries refer to it by name.
- `set_picker` a second time with another type or other parameters raises `ValueError("two features set different pickers: <first>, <second>")`.
- `render_epp_config`: after the features, the picker is the one a feature set, else `max-score-picker` in `pd`, else none. It becomes a `PICKER` plugin and the last entry of every profile.
- `feature_sets_payload()`: every feature gains `min_chart_version` and `images` (a list); every set gains `images`, a list of `{"key", "label_key"}`.
- `tests/llmd_trial.py`:

```python
TRAINING = ImageSlot("latency_training", "llmd.image.latencyTraining", "router.latencyPredictor.trainingServer.image")
PREDICTION = ImageSlot(
    "latency_prediction", "llmd.image.latencyPrediction", "router.latencyPredictor.predictionServers.image"
)
TRIAL = Feature(
    key="predicted_latency", label_key="llmd.feature.predictedLatency", modes=frozenset({"aggregated"}), fields=(),
    conflicts=("load_balance", "prefix_cache", "prefix_affinity"),
    min_chart_version="v1.1.0", images=("latency_training", "latency_prediction"),
    contribute=_contribute,
    chart_values=lambda inputs, ctx: {"router": {"latencyPredictor": {"enabled": True}}},
)

def trial_set() -> FeatureSet: ...  # ROUTER_V1 with TRIAL and the two slots added, still named "router-v1"
```

  `_contribute` adds, in this order: `predicted-latency-producer` (`PRODUCER`); `prefix-cache-affinity-filter` named `strict-affinity-filter` with `{"affinityThreshold": 0.99, "ttftSource": "latencyPredictor", "maxTTFTPenaltyMs": 5000}` (`FILTER`) and its entry; `slo-headroom-tier-filter` (`FILTER`) and its entry; the same type named `loose-affinity-filter` with `affinityThreshold` 0.8 and its entry; `latency-scorer` (`SCORER`) and its entry; `latency-slo-admitter` (`SCORER`, no entry); then `ctx.set_picker("weighted-random-picker")`.
- `conftest.py`: fixture `llmd_trial(monkeypatch)` puts `trial_set()` into `llmd_features.FEATURE_SETS["router-v1"]` for one test and returns it.

- [ ] Tests in `test_llmd_feature_structure.py`:
  - `test_the_trial_feature_writes_the_predictor_config(llmd_trial)`: `render_epp_config({"features": {"predicted_latency": {}}}, mode="aggregated", feature_set="router-v1")` equals this text. The real EPP v1.1.0 accepts exactly this text.

```yaml
apiVersion: llm-d.ai/v1
kind: EndpointPickerConfig
plugins:
- type: predicted-latency-producer
- name: strict-affinity-filter
  type: prefix-cache-affinity-filter
  parameters:
    affinityThreshold: 0.99
    ttftSource: latencyPredictor
    maxTTFTPenaltyMs: 5000
- type: slo-headroom-tier-filter
- name: loose-affinity-filter
  type: prefix-cache-affinity-filter
  parameters:
    affinityThreshold: 0.8
    ttftSource: latencyPredictor
    maxTTFTPenaltyMs: 5000
- type: latency-scorer
- type: latency-slo-admitter
- type: weighted-random-picker
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: strict-affinity-filter
  - pluginRef: slo-headroom-tier-filter
  - pluginRef: loose-affinity-filter
  - pluginRef: latency-scorer
  - pluginRef: weighted-random-picker
```

  - `test_a_plugin_added_twice_under_one_name_stays_once`: two `add_plugin(..., name="a")` with different parameters leave one plugin, with the first parameters.
  - `test_two_different_pickers_are_refused`: `set_picker("a")` then `set_picker("b")` raises `ValueError` matching `different pickers`; `set_picker("a")` twice does not.
  - `test_the_catalog_tells_what_a_feature_needs(llmd_trial)`: in the payload of `router-v1`, `predicted_latency` has `min_chart_version == "v1.1.0"` and `images == ["latency_training", "latency_prediction"]`; `load_balance` has `None` and `[]`; the set's `images` is `[{"key": "latency_training", "label_key": "llmd.image.latencyTraining"}, {"key": "latency_prediction", "label_key": "llmd.image.latencyPrediction"}]`.
  - `test_every_feature_names_only_images_its_set_declares`: for both real sets and `trial_set()`, `set(feature.images) <= set(fs.images)`.
- [ ] See them fail, implement, green. Task 1 and `tests/test_llmd_features_render.py` stay green. Commit.

### Task 3: A release holds more images

**Files:** Modify `backend/app/db/models/custom_llmd_release.py`, `backend/app/services/llmd_releases.py`, `backend/app/api/llmd_releases.py`, `backend/app/api/model_deployments.py` (`_check_tag_keys`). Create `backend/migrations/versions/088_llmd_release_extra_images.py`. Test: `backend/tests/test_llmd_releases_api.py`, `backend/tests/test_llmd_release_schema.py`.

**Interfaces:** Consumes `FeatureSet.images` and the fixture `llmd_trial`. Produces:

- Column `CustomLlmdRelease.extra_images`: JSONB, not null, default `{}`, server default `'{}'`. Shape `{slot key: {"registry": str, "repository": str, "tag": str}}`. Migration revision `088_llmd_release_extra_images`, down revision `087_prometheus_label_names`.
- Everywhere below, a release object whose `extra_images` is `None` counts as `{}`.
- `llmd_releases.images(release, tags)` gains `"extra"`: the stored mapping, with the tag from `tags` where there is one.
- `llmd_releases.image_tags(release, overrides, *, pd)` gains one entry for each extra image of the release (the override, else its tag). An override for a key that is not `epp`, `envoy`, `sidecar` or an extra image of the release raises `ValueError(f"release '{release.name}' has no image '{key}'")`.
- `llmd_releases.serialize` gains `"extra_images"`, and its `warnings` cover the extra tags.
- `ExtraImage(registry: str, repository: str, tag: str)` and `ReleaseInput.extra_images: dict[str, ExtraImage] | None = None`. Each part is stripped and must not be blank. A key that is not a slot of the feature set is refused with `Unknown image '<key>' for feature set '<name>'`. Both are 422.
- Create stores `None` as `{}`. Update with `None` keeps what is stored. On a used release an update may add keys; changing or removing a stored key answers 409 with `IN_USE_MESSAGE`. On an unused release the mapping is replaced.
- `_check_tag_keys` accepts `IMAGE_TAG_KEYS` plus the slot keys of every feature set.

- [ ] Tests:
  - schema: `"extra_images" in CustomLlmdRelease.__table__.c`; the migration module's `revision` and `down_revision` are the two names above.
  - `test_a_release_is_created_with_its_extra_images(admin_client, llmd_trial)`: both images sent, 201, the response's `extra_images` equals what was sent.
  - `test_an_image_the_feature_set_does_not_declare_is_refused`: with `llmd_trial` a key `nope` is 422; without the fixture `latency_training` is 422; a blank `tag` is 422.
  - `test_the_form_of_today_keeps_the_extra_images(admin_client, llmd_trial)`: a used release with both images, PUT of its body without `extra_images`: 200, still both.
  - `test_a_used_release_takes_a_new_image_and_keeps_the_old`: used, only `latency_training` stored. PUT adding `latency_prediction`: 200. PUT with another tag for `latency_training`: 409 and `IN_USE_MESSAGE`. PUT with `extra_images: {}`: 409.
  - `test_an_unused_release_replaces_its_extra_images`: 200 and the new mapping.
  - `test_a_release_from_before_has_no_extra_image`: a `CustomLlmdRelease` built without the attribute: `images(release, {})["extra"] == {}`, and `image_tags(release, None, pd=False)` has the keys it has today. A deployment's tags from before, `{"epp": "x"}`, on a release with `latency_training` at `v1.1.0`: `images(release, {"epp": "x"})["extra"]["latency_training"]["tag"] == "v1.1.0"`.
  - `test_a_deployment_sets_the_tag_of_an_extra_image`: `image_tags(release, {"latency_training": " v9 "}, pd=False)["latency_training"] == "v9"`, and `images(release, tags)["extra"]["latency_training"]["tag"] == "v9"`; the same override on a release without that image raises `ValueError` matching `has no image 'latency_training'`.
  - `test_a_moving_tag_of_an_extra_image_is_warned_about`: tag `main`, `serialize(release, 0)["warnings"]` contains `latency_training`.
  - `_check_tag_keys({"latency_training": "x"})` passes with `llmd_trial`; `{"nope": "x"}` raises 400.
  - `test_images_shape` and `test_images_keep_an_untagged_reference` gain `"extra": {}` in what they expect.
- [ ] See them fail, implement, green. Task 1 stays green. Commit.

### Task 4: A feature the release cannot take is refused

**Files:** Modify `backend/app/services/llmd_features/__init__.py` (`check_release`), `backend/app/api/model_deployments.py` (both calls of `check_release`). Test: `backend/tests/test_llmd_feature_structure.py`.

**Interfaces:** `check_release(router, *, mode, feature_set, chart_version, release_images: Collection[str] = ()) -> None`. For each switched-on feature, before its inputs:

- `f"{key} needs chart version {feature.min_chart_version} or newer (release is {chart_version})"`
- `f"{key} needs the image '{slot}', which the release does not have"`, for the first missing slot in the feature's order.

Both callers pass `release_images=release.extra_images or {}`.

- [ ] Tests, with `llmd_trial` and `router = {"features": {"predicted_latency": {}}}`:
  - chart `v1.0.0`, both images: `predicted_latency needs chart version v1.1.0 or newer (release is v1.0.0)`.
  - chart `v1.1.0`, no image: `predicted_latency needs the image 'latency_training', which the release does not have`; only `latency_training`: the message names `latency_prediction`; both: no error.
  - The default router on a release without images: no error.
  - `model_deployments._checked_router(router, mode="aggregated", engine="vllm", release=release)` raises the same message for a release without images and returns the router for one with both.
- [ ] See them fail, implement, green. Commit.

### Task 5: A feature's chart values reach the router values

**Files:** Create `backend/app/services/llmd_features/values.py`. Modify `backend/app/services/llmd_features/__init__.py` (`normalize_router`), `backend/app/services/llmd_render.py`. Test: `backend/tests/test_llmd_feature_structure.py`, `backend/tests/test_llmd_render.py`.

**Interfaces:** Consumes `Feature.chart_values`, `ValuesCtx`, `Feature.images`, `FeatureSet.images`, `llmd_releases.images(...)["extra"]`, the `check_release` message of Task 4. Produces:

```python
# llmd_features/values.py
SIZE_PATHS = ("router.epp.replicas", "router.epp.resources", "router.proxy.resources")
def feature_values(router: dict, *, mode: str, engine: str, feature_set: str) -> dict
def owned_by_features(router: dict, *, mode: str, engine: str, feature_set: str) -> dict[str, str]

# llmd_render.py
def check_extra_values(extra: dict, feature_paths: Mapping[str, str] | None = None) -> None
```

- `router` is a normalized router. A feature is on when its key is in `router["features"]`, with or without an advanced EPP config.
- A *value* is anything that is not a non-empty mapping: a scalar, a list, an empty mapping. Its path is the dotted keys that lead to it. Two paths *touch* when they are equal or one is a dotted prefix of the other.
- `feature_values` returns the values of the switched-on features, merged in the order of the feature set, each called with `ValuesCtx(mode, engine, router["epp"]["replicas"])`. It raises `ValueError`:
  - `f"{a} and {b} both set {path}"` when two features write touching paths with different values;
  - `f"{key} cannot set {path}; the portal owns it"` when a path touches one of `llmd_render.OWNED_PATHS` or the `values_path` of any slot of the set. Import `llmd_render` inside the function, as `normalize_router` does;
  - `f"{key} cannot set {path}; the recipe's router sizes own it"` when a path touches one of `SIZE_PATHS`.
- `owned_by_features` returns path to feature key: every value path of `feature_values`, and the `values_path` of every image a switched-on feature names.
- `check_extra_values(extra, feature_paths)` walks `feature_paths` the way it walks `OWNED_PATHS` and raises `f"extra_values cannot set {path}; the feature {key} sets it"`.
- `normalize_router` always calls `owned_by_features` once the features and `epp.replicas` are settled, so that a clash between features shows at save, and checks the extra values against it.
- `router_values` merges in this order: skeleton, recipe sizes, EPP config, release images, **the feature values and the images of the switched-on features**, extra values (checked against both lists), portal-owned keys, then all images once more. An image is written at its slot's `values_path` as `{"registry", "repository", "tag", "pullPolicy": "IfNotPresent"}`. A switched-on feature whose image the release lacks raises the Task 4 message.

- [ ] Tests, with `llmd_trial` and a release that holds `ghcr.io/llm-d` / `llm-d-latency-predictor-training-server` / `v1.1.0` and the same for `llm-d-latency-predictor-prediction-server`:
  - `test_a_feature_adds_its_values_and_its_images`: `router_values(...)["router"]["latencyPredictor"]` equals `{"enabled": True, "trainingServer": {"image": {"registry": "ghcr.io/llm-d", "repository": "llm-d-latency-predictor-training-server", "tag": "v1.1.0", "pullPolicy": "IfNotPresent"}}, "predictionServers": {"image": {"registry": "ghcr.io/llm-d", "repository": "llm-d-latency-predictor-prediction-server", "tag": "v1.1.0", "pullPolicy": "IfNotPresent"}}}`; with `tags` holding `latency_training: "v9"` the tag is `v9`; the default router has no `latencyPredictor`.
  - `test_extra_values_cannot_set_what_a_feature_sets`: `router:\n  latencyPredictor:\n    enabled: false\n` makes `normalize_router` raise `extra_values cannot set router.latencyPredictor.enabled; the feature predicted_latency sets it`; `router:\n  latencyPredictor: null\n` and a `tag` under `trainingServer.image` raise a message ending `the feature predicted_latency sets it`.
  - `test_extra_values_still_set_what_the_feature_leaves_alone`: `router.latencyPredictor.trainingServer.resources.requests.cpu: "1"` is accepted and is in the values. With the feature off, `latencyPredictor.enabled: true` in the extra values is accepted as today.
  - `test_an_advanced_epp_config_keeps_the_features_values`: the router has `advanced` and the feature: the values hold `latencyPredictor.enabled` and both images, and the EPP config is the advanced text.
  - `test_a_list_or_an_empty_mapping_is_one_value`: a feature made with `dataclasses.replace(TRIAL, chart_values=...)` that returns `{"router": {"epp": {"tolerations": [{"key": "a"}], "extraEnv": {}}}}`: extra values that set `router.epp.tolerations` or `router.epp.extraEnv.X` are refused.
  - `test_two_features_cannot_set_one_key_differently`: two made-up features, `a` writes `router.x: 1`, `b` writes `router.x: 2`: `a and b both set router.x`. Both writing `1`: no error.
  - `test_a_feature_cannot_set_what_others_own`: writing `router.epp.image.tag` or its own slot path: `... cannot set <path>; the portal owns it`. Writing `router.epp.resources.requests.cpu`: `... the recipe's router sizes own it`.
- [ ] See them fail, implement, green. Task 1 stays green. Commit.

### Task 6: The developer check knows the extra images

**Files:** Modify `backend/app/services/llmd_chart_check.py`. Test: `backend/tests/test_llmd_chart_check.py`.

**Interfaces:** Consumes everything above. Produces:

- `release_for(*, feature_set, chart_version, epp_image, envoy_image, extra_images: dict[str, str] | None = None)`. Each value is `registry/repository:tag`, split like the EPP image. A name that is not a slot of the set, or an image without a tag or a registry, raises `ValueError`.
- `parse_args`: `--image NAME=IMAGE`, repeatable. A value without `=` or a `ValueError` from `release_for` is exit code 2.
- `Expected.extra_images: tuple[str, ...] = ()`: the full references the router must use. `_images` allows the EPP image, the Envoy image and these, no other.
- `unavailable(release) -> dict[str, str]`: feature key to reason, for the features of the set the release cannot take: `the release has no image 'latency_training'` or `needs chart version v1.1.0 or newer`.
- `cases(release)` makes no router for an unavailable feature. For every other feature that names images it adds, in each mode the feature has, a router named `<mode>, mirror images and own sizes, with <key>`: the existing mirror router with the feature switched on and what it conflicts with removed. It comes right after that mode's mirror router.
- `_mirrored` moves every extra image behind `MIRROR` too: registry `MIRROR`, repository `<registry>/<repository>`. The mirror routers send the tag `<tag>-mirror` for them, as for the EPP.
- `report(results, unavailable: dict[str, str] | None = None)`: one line `not rendered: <key>, <reason>` for each, before the summary line. `main` passes it.

- [ ] Tests, with `llmd_trial`, chart `v1.1.0`, and `TRAIN = "ghcr.io/llm-d/llm-d-latency-predictor-training-server:v1.1.0"`, `PREDICT = "ghcr.io/llm-d/llm-d-latency-predictor-prediction-server:v1.1.0"`:
  - `test_a_feature_with_images_gets_a_router_and_a_mirror_router`: with both images the aggregated names are `default features`, `with prefix_affinity`, `with precise_prefix_cache`, `with predicted_latency`, the four `... with other inputs`, `two router replicas`, `mirror images and own sizes`, `mirror images and own sizes, with predicted_latency`; the eight `pd` names are those of today; 19 in all.
  - `test_the_router_of_the_feature_expects_its_images`: for `aggregated, with predicted_latency`, `expected.extra_images == (TRAIN, PREDICT)` and the values hold `latencyPredictor.enabled`; for the mirror router of the feature they are `mirror.example:5000/ghcr.io/llm-d/llm-d-latency-predictor-training-server:v1.1.0-mirror` and the same for the prediction server; for `aggregated, default features` it is `()`.
  - `test_an_image_outside_the_release_or_an_unused_one_fails`: a hand-written render whose pod runs one more image fails `images` with `not in the release`; an expected extra image that no container runs fails with `not used`.
  - `test_a_feature_the_release_cannot_take_is_told_not_rendered`: without `extra_images` the case names are the 17 of today, `unavailable(release) == {"predicted_latency": "the release has no image 'latency_training'"}`, and the report has the line `not rendered: predicted_latency, the release has no image 'latency_training'`. With both images and chart `v1.0.0` the reason is `needs chart version v1.1.0 or newer`.
  - command line: `--image latency_training=<TRAIN> --image latency_prediction=<PREDICT>` reaches `release_for`; `--image nonsense` and `--image nope=<TRAIN>` end with exit code 2.
  - `test_the_real_chart_takes_a_feature_with_values_and_images(tmp_path, llmd_trial)`: skipped unless `LLMD_CHART_CHECK_ARGS` is set, helm is installed and the chart version in it is `v1.1.0` or newer. It builds the release from those arguments plus `TRAIN` and `PREDICT`, and runs `run_case` for `aggregated, with predicted_latency` and for its mirror router: `error is None` and no finding fails. Where the EPP step ran (`result.note is None`), the finding `epp_accepts` is ok.
- [ ] See them fail, implement, green. Task 1 stays green. Commit.

### Task 7: The whole branch

- [ ] The whole backend suite: the failures are the same list as a run on `main` before Task 1.
- [ ] `ruff check` on every file this plan touched: no finding.
- [ ] Migration 088 goes up, down and up again on a throwaway Postgres database, never on the local `litellm` one. The releases there have `extra_images` `{}`.
- [ ] With `LLMD_CHART_CHECK_ARGS` naming the v1.1.0 chart and the v1.1.0 EPP image in Docker, `pytest tests/test_llmd_chart_check.py` passes with nothing skipped, and the EPP step ran for the trial router.
- [ ] `python -m app.services.llmd_chart_check` on the v1.1.0 chart still ends with `all 17 routers pass`.
