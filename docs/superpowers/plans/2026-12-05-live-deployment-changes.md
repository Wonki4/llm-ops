# Live Deployment Changes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The portal notices engine image and argument edits made directly in the cluster, refuses to overwrite them until an admin imports or discards them, and lets replica counts follow the cluster.

**Architecture:** Every rendered Deployment records its engine container (`image`, `command`, `args`) in the `llm-ops/applied-engine` metadata annotation. A pure module compares that record, or the current rendering when the record is missing, with the live container. The reconciler stores the result in `custom_model_deployment.live_changes` and alerts once. `_apply_update` repeats the comparison on the same live read that supplies the replace's `resourceVersion` and the replica counts, and refuses with 409. Import moves the differences into this deployment's row and rewrites only the annotation. Discard is an apply that is allowed to overwrite.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, kubernetes_asyncio, pytest (`asyncio_mode = "auto"`), Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-03-live-deployment-changes-design.md`

## Global Constraints

- Annotation key `llm-ops/applied-engine`, on Deployment `metadata.annotations` only, never on the pod template.
- The reconciler only reads the cluster. Screens read only the DB. Cluster reads happen in the reconciler and in explicit actions: apply, import, discard.
- A Deployment replace carries the `resourceVersion` of the read the live-change check used.
- Existing Deployments keep working without being recreated. A missing annotation means the rendered basis, never an error.
- The rendered basis compares the image and every flag except those the renderer adds by itself. It ignores `command` and non-flag tokens.
- Team endpoints expose only whether there are live changes and when they were detected (`live_changed_at`). No image or argument value reaches a team user, 409 responses included.
- Import never changes the pod template and never calls `create_or_patch`. It refuses a change it cannot reproduce and a change to the LiteLLM registration.
- Event types follow the existing CamelCase names: `LiveChanged` (warning, Slack once per `live_hash`), `LiveChangesCleared`, `LiveChangesImported`, `LiveChangesDiscarded` (all info). Event messages, and so Slack text, name pools, `image` and flag keys only, never values.
- Translations: ko and en edited together as text edits. Verify with `json.load` and a ko/en key parity check.
- No new runtime dependencies.
- `pytest` below means `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest -q -p no:cacheprovider`, run from `backend/`. Frontend commands run from `frontend/`.
- Branch `claude/live-deployment-changes` from `origin/main`. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push.

## Decisions This Plan Makes Beyond the Spec

1. The annotation stores the container as sent (name, image, command, args). Normalisation happens when comparing, so a later change to the normalisation rules never turns old annotations into alarms.
2. The rendered basis also reports flags added in the cluster, as long as the renderer never adds that key itself. The spec named only flags from the row, which would miss the most common hotfix.
3. `live_hash` is a hash of the per-pool difference, which is exactly what the admin saw.
4. One live read per Deployment in `_apply_update` supplies the owner label, the live-change check, the replica counts and the `resourceVersion`. `live_owner` goes away.
5. A live read that carries no engine data compares nothing.
6. In P/D, a flag that also comes from shared free-text args (base `vllm_extra_args` or the pool's P/D settings args) cannot be imported per pool. The round-trip check reports it.
7. Import keeps a value as a number only when it prints back the same (`0.85` becomes 0.85, `1e3` stays `"1e3"`).
8. If the second annotation patch of a P/D import fails, the first is put back before the error is returned.

## Review Focus

1. A deployment last applied before 2026-11-12 (vLLM) or 2026-11-26 (SGLang) and never touched since: no badge, no Slack, reapply not refused. Tests in Task 4.
2. A deployment applied by an older portal whose annotation lacks flags the current renderer adds: no change detected. Test in Task 4.
3. `kubectl edit` between the check and the replace: the replace carries the checked `resourceVersion`, so the API server refuses it and nothing is overwritten. Tests in Tasks 3 and 7.
4. A P/D import whose decode annotation patch fails after prefill's succeeded: prefill's annotation is restored, the row is unchanged, the request fails. Test in Task 8.
5. A team operator's reapply refused for live changes: the response carries no image or argument value. Test in Task 7.

## File Structure

| File | Change |
|---|---|
| `backend/app/services/engine_record.py` | new, pure: annotation key, record, normalisation, difference |
| `backend/app/services/live_changes.py` | new: live reads per pool, detection with the two bases, hash, summary, 409 |
| `backend/app/services/live_change_import.py` | new, pure: row updates for an import, round-trip check |
| `backend/app/services/model_deployment_manifests.py` | annotation on each Deployment; `owner_of` replaces `live_owner` |
| `backend/app/clients/k8s.py` | engine data in reads; `resource_versions` and re-record in `create_or_patch`; `patch_deployment_annotations` |
| `backend/migrations/versions/071_deployment_live_changes.py` | new column |
| `backend/app/db/models/custom_model_deployment.py` | `live_changes` |
| `backend/app/jobs/reconcile_deployments.py` | replicas follow the cluster; detection, events |
| `backend/app/api/model_deployments.py` | serializer; guard, replicas and `resourceVersion` in `_apply_update`; import and discard endpoints; recipe diff without the record |
| `backend/app/api/serving_access.py` | `live_changed_at`; team reapply hides values |
| `backend/app/mcp/serving.py` | recovery preview carries `live_changes` |
| `frontend/src/lib/live-changes.ts` | new, pure: diff rows |
| `frontend/src/components/deployment-live-changes.tsx` | new card |
| `frontend/src/types/index.ts`, `frontend/src/hooks/use-api.ts` | types and mutations |
| `frontend/src/app/(app)/admin/deployments/page.tsx`, `[id]/page.tsx`, `[id]/reapply/page.tsx` | badge, card, blocked reapply |
| `frontend/src/components/team-serving.tsx`, `team-deployment-actions.tsx` | badge, blocked reapply |
| `frontend/messages/ko.json`, `frontend/messages/en.json` | new keys |

---

### Task 1: Engine record and comparison

**Files:**
- Create: `backend/app/services/engine_record.py`, `backend/tests/test_engine_record.py`

**Interfaces:**
- Produces (imported in tests as `er`):
  - `ANNOTATION = "llm-ops/applied-engine"`
  - `engine_record(container: dict) -> dict`: `{"container": name, "image": image, "command": [str, ...], "args": [str, ...]}` from a manifest-shaped container (missing `command` or `args` give `[]`, items pass through `str`).
  - `record_json(value) -> str`: `json.dumps(value, sort_keys=True, separators=(",", ":"))`.
  - `parse_record(text: str | None) -> dict | None`: the record when `text` is JSON with exactly the four keys and the right types, else `None`.
  - `normalize(args: list[str]) -> tuple[dict[str, list[str | None]], list[str]]`: `(flags, others)`.
  - `diff_records(base: dict, live: dict, *, ignore_keys: frozenset[str] = frozenset(), compare_command: bool = True, compare_others: bool = True) -> dict | None`. Groups: `image {portal, cluster}`, `command {portal, cluster}`, `added {key: values}`, `removed {key: values}`, `changed {key: {portal, cluster}}`, `others {portal, cluster}`. Only non-empty groups are present; `None` when nothing differs. `live == {}` stands for a missing container.
  - `without_record(manifests: list[dict]) -> list[dict]`: copies with the annotation removed from Deployment metadata.
- Normalisation rules: `--` ends flag parsing and the rest are others. `--key=value` gives `(key, value)`. `--key value` takes the next token as value when it does not start with `-` or is a number (`-1`, `-0.5`). Otherwise `--key` is bare (`None`). Keys are lower-cased with `_` turned into `-`. Every other token goes to others in order. Value lists compare count, order and values.

- [ ] **Step 0: Branch.** `git switch -c claude/live-deployment-changes origin/main`, then commit the spec and this plan. Message `Plan the handling of Deployments edited in the cluster`.
- [ ] **Step 1: Write the failing tests** in `backend/tests/test_engine_record.py`:

```python
from app.services import engine_record as er


def rec(image="vllm:v1", command=(), args=()):
    return {"container": "vllm", "image": image, "command": list(command), "args": list(args)}


def test_equivalent_spellings_are_equal():
    a = rec(args=["--model", "/m", "--max-num-seqs=64", "--enable_prefix_caching", "--tp", "2"])
    b = rec(args=["--tp", "2", "--enable-prefix-caching", "--model", "/m", "--max-num-seqs", "64"])
    assert er.diff_records(a, b) is None


def test_changes_are_grouped_by_kind():
    base = rec(args=["--model", "/m", "--max-num-seqs", "64", "--enforce-eager"])
    live = rec(image="vllm:v2", args=["--model", "/m", "--max-num-seqs", "128", "--gpu-memory-utilization", "0.85"])
    assert er.diff_records(base, live) == {
        "image": {"portal": "vllm:v1", "cluster": "vllm:v2"},
        "added": {"gpu-memory-utilization": ["0.85"]},
        "removed": {"enforce-eager": [None]},
        "changed": {"max-num-seqs": {"portal": ["64"], "cluster": ["128"]}},
    }


def test_repeated_flags_compare_count_order_and_value():
    base = rec(args=["--max-model-len", "8192", "--max-model-len", "16384"])
    assert er.diff_records(base, rec(args=["--max-model-len", "8192", "--max-model-len", "16384"])) is None
    assert er.diff_records(base, rec(args=["--max-model-len", "8192", "--max-model-len", "32768"]))["changed"] == {
        "max-model-len": {"portal": ["8192", "16384"], "cluster": ["8192", "32768"]}
    }
    assert "changed" in er.diff_records(base, rec(args=["--max-model-len", "16384"]))


def test_command_and_other_tokens():
    base = rec(command=["python3", "-m", "sglang.launch_server"], args=["-tp", "2", "--x", "-1"])
    assert er.diff_records(base, rec(command=base["command"], args=["--x", "-1", "-tp", "2"])) is None
    live = rec(command=["python3", "-m", "sglang.launch_server", "--debug"], args=["-tp", "4", "--x", "-1"])
    assert er.diff_records(base, live) == {
        "command": {"portal": base["command"], "cluster": live["command"]},
        "others": {"portal": ["-tp", "2"], "cluster": ["-tp", "4"]},
    }
    assert er.diff_records(base, live, compare_command=False, compare_others=False) is None


def test_ignored_keys_and_a_missing_container():
    base = rec(args=["--port", "8000", "--a", "1"])
    assert er.diff_records(base, rec(args=["--a", "1"]), ignore_keys=frozenset({"port"})) is None
    assert er.diff_records(rec(args=["--a", "1"]), {}) == {
        "image": {"portal": "vllm:v1", "cluster": None},
        "removed": {"a": ["1"]},
    }


def test_record_round_trip():
    r = er.engine_record({"name": "vllm", "image": "i", "args": ["--a", 1]})
    assert r == {"container": "vllm", "image": "i", "command": [], "args": ["--a", "1"]}
    assert er.parse_record(er.record_json(r)) == r
    assert er.parse_record(None) is None and er.parse_record("{") is None
    assert er.parse_record('{"image": "x"}') is None


def test_without_record_strips_only_the_annotation():
    m = {"kind": "Deployment", "metadata": {"annotations": {er.ANNOTATION: "{}", "keep": "1"}}}
    assert er.without_record([m]) == [{"kind": "Deployment", "metadata": {"annotations": {"keep": "1"}}}]
    assert er.ANNOTATION in m["metadata"]["annotations"]
```

- [ ] **Step 2: Run** `pytest tests/test_engine_record.py`. Expected: collection error, module not found.
- [ ] **Step 3: Implement** `backend/app/services/engine_record.py` with the interfaces above. Standard library only.
- [ ] **Step 4: Run** `pytest tests/test_engine_record.py`. Expected: 7 passed.
- [ ] **Step 5: Commit.** Message `Compare an engine container with what the portal applied`.

### Task 2: Record the engine on every rendered Deployment

**Files:**
- Modify: `backend/app/services/model_deployment_manifests.py` (`build_deployment`, `build_pd_deployments`), `backend/app/api/model_deployments.py` (`deployment_recipe_diff`)
- Create: `backend/tests/test_applied_engine_manifests.py`
- Test: `backend/tests/test_deployment_reapply.py`

**Interfaces:**
- Consumes: `er.ANNOTATION`, `er.engine_record`, `er.record_json`, `er.without_record` (Task 1).
- Produces: every Deployment from `build_all` has `metadata.annotations[er.ANNOTATION] = er.record_json(er.engine_record(<engine container>))`. The engine container is `engine_of(dep)` for aggregated and `"vllm"` per P/D pool. Pod template annotations do not change.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_applied_engine_manifests.py`, using `_row` from `tests/test_deployment_reapply.py`:

```python
def _deployments(dep):
    return [m for m in build_all(dep) if m["kind"] == "Deployment"]


def test_aggregated_deployment_records_its_engine_on_metadata_only():
    [d] = _deployments(_row())
    container = d["spec"]["template"]["spec"]["containers"][0]
    assert er.parse_record(d["metadata"]["annotations"][er.ANNOTATION]) == {
        "container": "vllm", "image": "vllm/vllm-openai:v0.9", "command": [], "args": container["args"],
    }
    assert er.ANNOTATION not in (d["spec"]["template"]["metadata"].get("annotations") or {})


def test_sglang_records_its_container_name_and_command():
    [d] = _deployments(_row(engine="sglang"))
    record = er.parse_record(d["metadata"]["annotations"][er.ANNOTATION])
    assert record["container"] == "sglang" and record["command"] == ["python3", "-m", "sglang.launch_server"]


def test_each_pd_pool_records_its_own_engine():
    dep = _row(serving_mode="pd", pd_config={"prefill": {"image": "vllm:prefill"}, "decode": {"engine_args": {"max-num-seqs": 64}}})
    dep.pd_config = pd_serving.validate_pd_config(dep.pd_config, engine="vllm", base_extra_args=dep.vllm_extra_args)
    prefill, decode = _deployments(dep)
    assert er.parse_record(prefill["metadata"]["annotations"][er.ANNOTATION])["image"] == "vllm:prefill"
    record = er.parse_record(decode["metadata"]["annotations"][er.ANNOTATION])
    vllm = next(c for c in decode["spec"]["template"]["spec"]["containers"] if c["name"] == "vllm")
    assert record["container"] == "vllm" and record["args"] == vllm["args"]
    for d in (prefill, decode):
        assert er.ANNOTATION not in (d["spec"]["template"]["metadata"].get("annotations") or {})
```

In `backend/tests/test_deployment_reapply.py`, copy the setup of `test_recipe_diff_reports_changes_rollout_and_reregister` into `test_recipe_diff_does_not_show_the_engine_record` and assert `er.ANNOTATION not in resp.text`.

- [ ] **Step 2: Run** `pytest tests/test_applied_engine_manifests.py tests/test_deployment_reapply.py`. Expected: the three manifest tests FAIL with a `KeyError` on the annotation. The recipe diff test passes now; it guards Step 3, which puts the annotation into both sides of that diff.
- [ ] **Step 3: Implement.** In `build_deployment` and `build_pd_deployments`, pass `annotations={**annotations, er.ANNOTATION: er.record_json(er.engine_record(container))}` to `_deployment` and keep `pod_annotations` as today. In `deployment_recipe_diff`, pass both manifest lists through `er.without_record` before `manifest_diff.manifest_diffs`.
- [ ] **Step 4: Run** `pytest tests/test_applied_engine_manifests.py tests/test_deployment_reapply.py tests/test_common_pod_labels.py tests/test_manifest_diff.py`. Expected: all pass. A test that compares a whole Deployment `metadata` gets the annotation added to its expected value and nothing else.
- [ ] **Step 5: Commit.** Message `Record the applied engine on each rendered Deployment`.

### Task 3: Engine data in cluster reads, and applies that keep the record true

**Files:**
- Modify: `backend/app/clients/k8s.py`
- Test: `backend/tests/test_k8s_apply.py`, create `backend/tests/test_k8s_engine_reads.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `read_deployment(namespace, name)` gains `"resource_version": str`, `"applied_engine": str | None` (the annotation text) and `"engine_records": {container_name: engine_record}` for regular containers, init containers excluded.
  - `read_deployment_status(namespace, name)` gains `"applied_engine"` and `"engine_records"` with the same shapes.
  - `create_or_patch(namespace, manifests, *, resource_versions: dict[str, str] | None = None)`. A Deployment whose name is in `resource_versions` is replaced with that `resourceVersion` instead of the one just read. When a sent Deployment carries the annotation and the stored container differs from its record, one merge patch of `metadata.annotations` records the stored container. A sent manifest without the annotation skips this check.
  - `patch_deployment_annotations(namespace, name, annotations: dict[str, str | None], *, resource_version: str | None = None) -> None`: merge patch of `{"metadata": {"annotations": ..., "resourceVersion": ...}}`, the version only when given. A `None` value removes the key.

- [ ] **Step 1: Write the failing tests.** In `backend/tests/test_k8s_apply.py`, reusing `_apis` and `_apply` (extend `_apply` to pass `**kw` to `create_or_patch`):
  - `test_replace_uses_the_resource_version_it_was_given`: the live object is portal-owned (`labels` with `LABEL_MODEL` and `LABEL_OWNER: OWNER`) with `resource_version="9"`. Applying a Deployment manifest with those labels and `resource_versions={"m-deployment": "5"}` sends `metadata.resourceVersion == "5"`. Without `resource_versions` it sends `"9"`.
  - `test_a_value_changed_on_admission_is_recorded_again`: the sent manifest's annotation records image `vllm:v1`. The replace returns an object whose container `vllm` has image `mirror.local/vllm:v1` and the same args. Expected: `apps.patch_namespaced_deployment` awaited once with `name="m-deployment", namespace="ns", body={"metadata": {"annotations": {er.ANNOTATION: er.record_json(<record with the mirror image>)}}}, _content_type="application/merge-patch+json"`.
  - `test_an_unchanged_container_is_not_recorded_again`: stored equals sent, so `patch_namespaced_deployment` is not awaited.

  In `backend/tests/test_k8s_engine_reads.py`, build `client.V1Deployment` objects with two regular containers and one init container and an annotation:
  - `test_reads_return_engine_records_and_the_record_annotation`: both reads return `engine_records` keyed by the two regular container names, `applied_engine` equal to the annotation text; `read_deployment` also returns `resource_version`.
  - `test_annotation_patch_carries_the_resource_version`: `patch_deployment_annotations("ns", "d", {er.ANNOTATION: "x", "old": None}, resource_version="7")` sends `{"metadata": {"resourceVersion": "7", "annotations": {er.ANNOTATION: "x", "old": None}}}` as a merge patch.
- [ ] **Step 2: Run** `pytest tests/test_k8s_apply.py tests/test_k8s_engine_reads.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** One private `_engine_records(deployment) -> dict[str, dict]` serves both reads. `_upsert` gains `resource_version: str | None = None`.
- [ ] **Step 4: Run** `pytest tests/test_k8s_apply.py tests/test_k8s_engine_reads.py tests/test_bench_external_clone.py tests/test_recipe_draft_api.py`. Expected: all pass.
- [ ] **Step 5: Commit.** Message `Read the live engine and keep the applied record true to what was stored`.

### Task 4: Detect live changes

**Files:**
- Create: `backend/app/services/live_changes.py`, `backend/tests/test_live_changes.py`

**Interfaces:**
- Consumes: Task 1, the read shapes of Task 3, `build_all`, `engine_of`, `render_engine_args`, `pd_serving.role_view`.
- Produces (imported in tests as `lc`):
  - `MAIN = "main"`
  - `pool_deployments(dep) -> dict[str, str]`: `{"main": <deployment>}`, or `{"prefill": ..., "decode": ...}` for P/D, from `k8s_resource_names`.
  - `async read_live(k8s, dep) -> dict[str, dict | None]`: `k8s.read_deployment` per pool.
  - `detect(dep, live: dict[str, dict | None]) -> dict | None`: `{"basis": "applied" | "rendered", "live_hash": str, "pools": {pool: diff}}`, only pools that differ.
    - A pool is skipped when its read is `None` or carries no `engine_records`.
    - Applied basis: `er.parse_record(state["applied_engine"])` is valid. Compare it with `state["engine_records"].get(record["container"], {})`, all parts.
    - Rendered basis: render `build_all(dep, sidecar_image=settings.llmd_sidecar_image)` once. If rendering raises, skip those pools. Take the pool's Deployment by name and its engine container. User keys are the flag keys of `render_engine_args(engine_args) + extra_args` (aggregated: the row's; P/D: `role_view(dep, role).engine_args` and `.extra_args`). Ignore the rendered flag keys that are not user keys. `compare_command=False`, `compare_others=False`.
    - `basis` is `"rendered"` when any differing pool used it.
    - `live_hash`: first 16 hex characters of sha256 over `er.record_json(pools)`.
  - `summary(found) -> str`: pools in `pool_deployments` order, `"<pool>: image, command, --key, ..., other arguments"`, keys sorted, joined with `"; "`. No values.
  - `conflict(found, *, reveal: bool) -> HTTPException`: 409, detail `{"code": "live_changes", "message": "The deployment was changed in the cluster outside the portal; import or discard those changes in the portal first", "live_hash": ..., "pools": ...}`, without `pools` when `reveal` is False.
- Test helper, also used by Tasks 6 to 9: `live_state(dep, *, pool="main", image=None, args=None, record=None, replicas=None) -> dict` in this test file. It renders `build_all(dep)`, takes that pool's engine container, applies `image` and `args` when given, and returns `{"resource_version": "41", "replicas": replicas if given else the rendered count, "labels": {}, "applied_engine": er.record_json(record) if record else None, "engine_records": {name: <edited record>}}`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_live_changes.py`, rows from `_row` in `tests/test_deployment_reapply.py`:
  - `test_untouched_vllm_deployment_from_before_the_access_log_flag_is_unchanged`: live args are the rendered args without the `--disable-access-log-for-endpoints=...` token, no record. `lc.detect(dep, {"main": state}) is None`.
  - `test_untouched_sglang_deployment_from_before_enable_metrics_is_unchanged`: `_row(engine="sglang")`; live args are the rendered args cut at `ACCESS_LOG_FLAGS["sglang"]` and without `--enable-metrics`. `None`.
  - `test_rendered_basis_reports_edits_made_in_the_cluster`: live has image `vllm:hotfix`, `--max-model-len 32768` instead of `8192`, and `--enforce-eager` added. Expected `basis == "rendered"` and `pools == {"main": {"image": {"portal": "vllm/vllm-openai:v0.9", "cluster": "vllm:hotfix"}, "added": {"enforce-eager": [None]}, "changed": {"max-model-len": {"portal": ["8192"], "cluster": ["32768"]}}}}`.
  - `test_applied_basis_ignores_what_a_newer_portal_would_render`: the record and the live args are both the rendered args without the access-log token. `None`. Adding `--enforce-eager` to live only gives `basis == "applied"` and `pools == {"main": {"added": {"enforce-eager": [None]}}}`.
  - `test_pools_without_a_comparable_live_read_are_skipped`: `{"main": None}` and `{"main": {"labels": {}}}` both give `None`.
  - `test_pd_reports_only_the_changed_pool`: a validated P/D row, decode live with `--max-num-seqs 128`. `set(found["pools"]) == {"decode"}`.
  - `test_hash_follows_the_difference`: the same edit twice gives one hash of 16 characters; a different value gives another.
  - `test_summary_and_conflict_carry_no_values`: an edit of image and `--api-key secret`. `lc.summary(found) == "main: image, --api-key"`. `"pools" not in lc.conflict(found, reveal=False).detail` and `"secret" not in str(lc.conflict(found, reveal=False).detail)`. With `reveal=True`, `detail["pools"] == found["pools"]`.
- [ ] **Step 2: Run** `pytest tests/test_live_changes.py`. Expected: module not found.
- [ ] **Step 3: Implement** `backend/app/services/live_changes.py`.
- [ ] **Step 4: Run** `pytest tests/test_live_changes.py tests/test_engine_record.py`. Expected: all pass.
- [ ] **Step 5: Commit.** Message `Detect engine changes made in the cluster`.

### Task 5: Store live changes and show them where they are read

**Files:**
- Create: `backend/migrations/versions/071_deployment_live_changes.py`, `backend/tests/test_live_changes_storage.py`
- Modify: `backend/app/db/models/custom_model_deployment.py`, `backend/app/api/model_deployments.py` (`_serialize`), `backend/app/api/serving_access.py` (`_DEPLOYMENT_COLUMNS`), `backend/app/mcp/serving.py` (`recovery_recipe`)
- Test: `backend/tests/test_mcp_serving_recovery.py`

**Interfaces:**
- Produces:
  - Column `live_changes: Mapped[dict | None] = mapped_column(JSONB, nullable=True)`: the `detect` result plus `"detected_at"` (ISO time), or `None`.
  - `_serialize(d)["live_changes"]`.
  - Team rows gain `live_changed_at`: `Deployment.live_changes["detected_at"].astext.label("live_changed_at")` in `_DEPLOYMENT_COLUMNS`. The team API never selects `live_changes` itself.
  - The recovery preview dict gains `"live_changes": dep.live_changes`.
- Migration: revision `071_deployment_live_changes`, down revision `070_model_metadata`, docstring in the style of `069_deployment_legacy_names.py`, `op.add_column("custom_model_deployment", sa.Column("live_changes", postgresql.JSONB(), nullable=True))`, downgrade drops it.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_live_changes_storage.py`:

```python
LC = {"basis": "applied", "live_hash": "abcd", "detected_at": "2026-12-05T00:00:00+00:00", "pools": {"main": {"image": {"portal": "a", "cluster": "b"}}}}


def test_admin_rows_carry_live_changes():
    assert md._serialize(_row(live_changes=LC))["live_changes"] == LC


def test_team_rows_expose_only_the_detection_time():
    keys = [c.key for c in serving_access._DEPLOYMENT_COLUMNS]
    assert "live_changed_at" in keys and "live_changes" not in keys
```

In `test_recover_decode_using_the_same_deployment_and_probe_its_revision`, set `dep.live_changes = LC` before its first recovery preview, assert the preview's `live_changes == LC`, then set it back to `None`. Also give the fake `apply` a `resource_versions=None` parameter, which Task 7 needs.
- [ ] **Step 2: Run** `pytest tests/test_live_changes_storage.py tests/test_mcp_serving_recovery.py`. Expected: the new assertions FAIL.
- [ ] **Step 3: Implement** the column, the migration, the three read paths.
- [ ] **Step 4: Run** the same command plus `tests/test_serving_access.py`. Expected: all pass. `grep -n down_revision migrations/versions/071_deployment_live_changes.py` shows `070_model_metadata`.
- [ ] **Step 5: Commit.** Message `Store live engine changes on the deployment`.

### Task 6: The reconciler follows the cluster's replica counts and records live changes

**Files:**
- Modify: `backend/app/jobs/reconcile_deployments.py`
- Create: `backend/tests/test_reconcile_live_changes.py`
- Test: `backend/tests/test_reconcile_pd.py`, `backend/tests/test_reconcile_resilience.py`

**Interfaces:**
- Consumes: `lc.detect`, `lc.summary` (Task 4), the reads of Task 3, the column of Task 5.
- Produces:
  - Aggregated: `classify(observed, observed["desired"])`. When `observed["desired"] != dep.replicas`, the row takes it.
  - P/D: `_observe_pd` classifies with each pool's `obs["desired"]`, reports that as `desired`, and returns `(status, message, per_role, observed)` where `observed` maps role to the read or `None`. `_reconcile_pd` writes a differing count into `pd_config[role]["replicas"]` with a new dict, for pools that are not missing.
  - `async _sync_live_changes(db, dep, live: dict[str, dict | None]) -> None`, called with `{"main": observed}` or the P/D `observed` whenever a Deployment was read:
    - `detect` gives `None` and the row has changes: clear them, record `LiveChangesCleared` (info, "The cluster matches the portal again").
    - Same `live_hash` as stored: nothing.
    - Otherwise store `{**found, "detected_at": now}`, record `LiveChanged` (warning, `"Changed in the cluster outside the portal: " + lc.summary(found)`), and `_maybe_alert` it.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_reconcile_live_changes.py`, with `_quiet`, `_agg`, `_events`, `_agg_k8s` from `tests/test_reconcile_resilience.py`, `_dep`, `_db`, `_obs`, `_k8s` from `tests/test_reconcile_pd.py`, and `live_state` from `tests/test_live_changes.py`. Set `litellm_model_id` on rows so registration stays out of the way.
  - `test_a_cluster_scale_is_ready_and_the_row_follows`: row `replicas=2`, status Ready; observation ready 3, desired 3. After `_reconcile_aggregated`: `dep.status == "Ready"`, `dep.replicas == 3`.
  - `test_a_pd_pool_count_follows_the_cluster`: pools at 1 and 1; decode observed 2 of 2. `dep.pd_config["decode"]["replicas"] == 2`, `dep.pd_status["decode"]["desired"] == 2`, prefill unchanged.
  - `test_a_live_change_is_stored_and_alerted_once`: the observation is `{**_obs(2, 2), **live_state(dep, image="vllm:hotfix")}`; notifier `AsyncMock(return_value=True)`. Two passes give one `LiveChanged` event, one notifier call, and `dep.live_changes` with `basis`, `detected_at` and `pools["main"]["image"]["cluster"] == "vllm:hotfix"`.
  - `test_a_different_edit_alerts_again`: a second pass with another image records a second `LiveChanged`.
  - `test_clearing_records_info_without_slack`: a stored change and an unedited observation give `dep.live_changes is None`, a `LiveChangesCleared` event, no notifier call.
  - `test_the_reconciler_only_reads_the_cluster`: with `k8s = MagicMock(spec=["read_deployment_status", "read_service_cluster_ip"])` and both methods as `AsyncMock`, the live-change pass completes (an attribute outside the spec would raise).
- [ ] **Step 2: Run** `pytest tests/test_reconcile_live_changes.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/test_reconcile_live_changes.py tests/test_reconcile_pd.py tests/test_reconcile_resilience.py tests/test_legacy_resource_names.py tests/test_deployment_status.py`. Expected: all pass. Update the two `_observe_pd` unpacks in `tests/test_reconcile_pd.py` to four values. A test that expected Updating only because the observed count differed from the row now expects the cluster's count: change its expectation, not the code.
- [ ] **Step 5: Commit.** Message `Follow the cluster's replica counts and record engine changes made there`.

### Task 7: Refuse to overwrite live changes; keep the cluster's counts on replace

**Files:**
- Modify: `backend/app/api/model_deployments.py` (`UpdateDeploymentRequest`, `update_deployment`, `_apply_update`, `apply_deployment_recipe`), `backend/app/services/model_deployment_manifests.py` (`live_owner` becomes `owner_of`), `backend/app/api/serving_access.py` (`team_reapply`)
- Create: `backend/tests/test_live_changes_apply.py`

**Interfaces:**
- Consumes: `lc.read_live`, `lc.detect`, `lc.conflict`, `lc.pool_deployments` (Task 4); `create_or_patch(..., resource_versions=...)` (Task 3).
- Produces:
  - `UpdateDeploymentRequest.discard_live_changes: bool = False`, popped from the updates before they reach the row.
  - `owner_of(state: dict | None) -> str` in `model_deployment_manifests`: the state's managed-by label when it is a portal owner, else `OWNER`. `live_owner` is removed.
  - `_apply_update(db, k8s, litellm, dep, updates, user, *, discard_live_changes: bool = False, seen_live_hash: str | None = None, keep_live_replicas: bool = True, reveal_live_changes: bool = True) -> dict`. Order:
    1. After `require_validation_editable` and `_registration_key`, and before the updates touch the row: `live = await lc.read_live(k8s, dep)`, mapping `K8sNotConfigured` to 503 and other errors through `_apply_error`. Then `found = lc.detect(dep, live)`.
    2. `found` and not discarding: `raise lc.conflict(found, reveal=reveal_live_changes)`.
    3. Discarding with `seen_live_hash` that differs from `(found or {}).get("live_hash")`: 409 `{"code": "live_changes_moved", "message": "The cluster changed again; reload the deployment and review its changes"}`.
    4. The owner is `owner_of(live[<first pool>])`.
    5. After `build_all`, for each pool whose state carries `resource_version`, add it to `resource_versions` under the Deployment name. When `keep_live_replicas` and the state carries `replicas`, set the manifest's `spec.replicas` to it and write it into the row: `dep.replicas` for aggregated, `pd_config[role]["replicas"]` (new dict) for P/D.
    6. `create_or_patch(dep.namespace, manifests, resource_versions=...)`. After success, `dep.live_changes = None`.
  - `update_deployment` passes `discard_live_changes` from the body and `keep_live_replicas=False` when the body sets `replicas`, or sets `replicas` in any pool of `pd_config`.
  - `apply_deployment_recipe(..., reveal_live_changes: bool = True)` passes it through. `team_reapply` passes `False`. MCP recovery keeps the default, so a super user sees the pools.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_live_changes_apply.py`, with `_row`, `_patches`, `_k8s`, `_result`, `_refresh` as in `tests/test_deployment_reapply.py`, and `live_state` from `tests/test_live_changes.py`:
  - `test_put_is_refused_while_the_cluster_has_changes`: live image `vllm:hotfix`; `PUT {"image": "vllm:v1.0"}` gives 409, `detail["code"] == "live_changes"`, `detail["pools"]["main"]["image"]["cluster"] == "vllm:hotfix"`, `create_or_patch` not awaited.
  - `test_put_with_discard_replaces`: the same with `"discard_live_changes": true` gives 200 and one `create_or_patch` call.
  - `test_replace_keeps_the_cluster_replica_count`: row `replicas=2`, live 3, no edits. `PUT {"image": "vllm:v1.0"}`: the sent Deployment has `spec.replicas == 3`, the response `replicas == 3`, and `create_or_patch.await_args.kwargs["resource_versions"] == {k8s_resource_names(dep)["deployment"]: "41"}`.
  - `test_explicit_replicas_win`: `PUT {"replicas": 4}` sends `spec.replicas == 4`.
  - `test_pd_reapply_keeps_each_pool_count`: a validated P/D row with pools at 2 and 2, live decode 4. `_apply_update(mock_db, k8s, litellm, dep, {}, user)` called directly under `_patches(k8s)` sends decode `spec.replicas == 4` and leaves `dep.pd_config["decode"]["replicas"] == 4`.
  - `test_team_reapply_conflict_carries_no_values`: call `serving_access.team_reapply` directly, with `deployments._recipe_for`, `serving_access.check_owned_router_scope` and `deployments.load_deployment_copy` patched (the last as `tests/test_mcp_serving_recovery.py` does) and live image `vllm:hotfix`. The raised `HTTPException` has status 409, `detail["code"] == "live_changes"`, no `pools`, and `"vllm:hotfix" not in str(detail)`.
  - `test_recipe_reapply_is_refused_with_pools`: with the setup of the reapply endpoint tests in `tests/test_deployment_reapply.py`, `POST /api/model-deployments/{id}/reapply` with live changes gives 409 with `pools`. This is the path MCP recovery uses.
- [ ] **Step 2: Run** `pytest tests/test_live_changes_apply.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the backend suite (command in Task 11). Expected: all pass. A fake `create_or_patch` that takes positional arguments only gets a `resource_versions=None` parameter. Change only fakes.
- [ ] **Step 5: Commit.** Message `Refuse to overwrite engine changes made in the cluster and keep its replica counts`.

### Task 8: Import live changes into this deployment

**Files:**
- Create: `backend/app/services/live_change_import.py`, `backend/tests/test_live_change_import.py`
- Modify: `backend/app/api/model_deployments.py`

**Interfaces:**
- Consumes: Tasks 1, 3, 4; `recipe_reapply.proposed_row`, `recipe_import._coerce`, `validate_engine_args`, `validate_port_flag`, `pd_serving.validate_pd_config`, `_registration_key`, `reconcile_deployments._record_event`.
- Produces, in `app/services/live_change_import.py` (tests import it as `lci`):
  - `class Unexpressible(ValueError)` with `items: list[str]`.
  - `token_value(token: str | None) -> str | int | float | bool`: `True` for a bare flag; `_coerce(token)` when `str(_coerce(token)) == token`; else `token`.
  - `import_updates(dep, found: dict) -> dict`: row updates, keys among `image`, `engine_args`, `vllm_extra_args`, `pd_config`, only those that change. For each pool's difference:
    - `image` goes to `image`, or `pd_config[role]["image"]`.
    - An added or changed key with one value goes to `engine_args[key]`, or `pd_config[role]["engine_args"][key]`, and its tokens leave the same level's `vllm_extra_args`. With several values the key leaves `engine_args` and its tokens are appended to that `vllm_extra_args` in order.
    - A removed key leaves `engine_args` and that level's `vllm_extra_args`. In P/D, when the key is in the row's base `engine_args`, the pool gets `engine_args[key] = False`.
    - `others` changes: the level's `vllm_extra_args` keeps its flags and takes the cluster's non-flag tokens, minus the renderer's own: the rendering's non-flag tokens that are not in that level's `vllm_extra_args`.
    - A `command` change raises `Unexpressible(["<pool>: command"])`.
  - `unexpressed(row, found: dict, live: dict[str, dict | None]) -> list[str]`: renders `row` with `build_all` and, for each changed part in `found["pools"]`, checks the rendering against the live container: equal image, equal command, equal value lists for added and changed keys, absent removed keys, equal non-flag tokens. Items read `"<pool>: image"`, `"<pool>: --<key>"`, `"<pool>: command"`, `"<pool>: other arguments"`.
- Produces, in `app/api/model_deployments.py`:
  - `class LiveChangesRequest(BaseModel)`: `live_hash: str = Field(min_length=1, max_length=64)`.
  - `POST /{deployment_id}/live-changes/import`, super user only, returns `_serialize(dep)`. Order:
    1. Lock the row, `require_validation_editable`, `lc.read_live`, `lc.detect`. No changes, or a different `live_hash`: 409 `live_changes_moved`.
    2. `import_updates`, `proposed_row`, the engine-arg and P/D validators, `unexpressed`. Any failure: 400 `{"code": "live_changes_unexpressible", "message": ..., "items": [...]}`.
    3. `_registration_key(row) != _registration_key(dep)`: 400 `{"code": "live_changes_registration", "message": "These changes would change how LiteLLM reaches the model; discard them or change the deployment instead"}`.
    4. Set the updates on `dep`, `dep.live_changes = None`, `dep.updated_by`, event `LiveChangesImported` (info, `"Imported by <user>: " + lc.summary(found)`), flush.
    5. For each pool in `found["pools"]`: `k8s.patch_deployment_annotations(ns, name, {er.ANNOTATION: er.record_json(<live engine record>)}, resource_version=state["resource_version"])`. If one fails, patch the pools already done back to their previous `applied_engine` (`None` removes it), log a failure to do so, and raise `_apply_error(e, dep)`.
    6. `await db.commit()`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_live_change_import.py`. Through the endpoint, with `k8s.read_deployment` returning `live_state(...)` and `k8s.patch_deployment_annotations = AsyncMock()`:
  - `test_import_moves_image_and_flags_into_the_row_without_a_rollout`: `_row()` whose extra args hold `--max-model-len 8192`; live image `vllm:hotfix`, `--max-model-len 32768`, `--enforce-eager` added. After `POST .../live-changes/import {"live_hash": found["live_hash"]}`: 200, `dep.image == "vllm:hotfix"`, `dep.engine_args == {"max-model-len": 32768, "enforce-eager": True}`, `"--max-model-len" not in dep.vllm_extra_args`, `dep.live_changes is None`. The annotation patch is awaited once with the live record and `resource_version="41"`. `create_or_patch` is not awaited. A `LiveChangesImported` event was added.
  - `test_a_removed_base_flag_is_turned_off_for_that_pool_only`: P/D row with base `engine_args={"max-num-seqs": 64}`; decode live without it. `dep.pd_config["decode"]["engine_args"]["max-num-seqs"] is False`, prefill untouched.
  - `test_a_change_the_rendering_cannot_reproduce_is_refused`: live without `--port 8000`, applied basis. 400, `detail["code"] == "live_changes_unexpressible"`, `"main: --port" in detail["items"]`, row unchanged, no patch.
  - `test_a_change_to_the_registration_is_refused`: live adds `--served-model-name other`. 400 `live_changes_registration`.
  - `test_a_hash_the_admin_did_not_see_is_refused`: 409 `live_changes_moved`, no patch.
  - `test_a_failed_second_patch_restores_the_first`: P/D, both pools edited, the second patch raises `ApiException(500)`. Response 502; the first pool was patched back to its previous annotation; `create_or_patch` not awaited; `mock_db.commit` not awaited.

  Pure tests of `lci.token_value`: `"0.85"` gives `0.85`, `"8192"` gives `8192`, `"1e3"` gives `"1e3"`, `None` gives `True`.
- [ ] **Step 2: Run** `pytest tests/test_live_change_import.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/test_live_change_import.py tests/test_live_changes.py tests/test_live_changes_apply.py`. Expected: all pass.
- [ ] **Step 5: Commit.** Message `Import engine changes made in the cluster into the deployment`.

### Task 9: Discard live changes

**Files:**
- Modify: `backend/app/api/model_deployments.py`
- Test: `backend/tests/test_live_changes_apply.py`

**Interfaces:**
- Consumes: `_apply_update(..., discard_live_changes=True, seen_live_hash=...)` (Task 7), `LiveChangesRequest` (Task 8).
- Produces: `POST /{deployment_id}/live-changes/discard`, super user only. It runs `_apply_update(db, k8s, litellm, dep, {}, user, discard_live_changes=True, seen_live_hash=body.live_hash)`, then records `LiveChangesDiscarded` (info, `"Discarded by <user>: " + summary`), and returns what `_apply_update` returned.

- [ ] **Step 1: Write the failing tests:**
  - `test_discard_replaces_with_the_portal_values`: live image `vllm:hotfix`, the seen hash. 200; the sent Deployment's image is the row's; `dep.live_changes is None`; a `LiveChangesDiscarded` event.
  - `test_discard_with_a_hash_the_admin_did_not_see_is_refused`: 409 `live_changes_moved`, `create_or_patch` not awaited. The same when the cluster has no changes left.
- [ ] **Step 2: Run** `pytest tests/test_live_changes_apply.py`. Expected: the two new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same. Expected: all pass.
- [ ] **Step 5: Commit.** Message `Let an admin discard engine changes made in the cluster`.

### Task 10: Screens

**Files:**
- Create: `frontend/src/lib/live-changes.ts`, `frontend/tests/live-changes.test.mjs`, `frontend/src/components/deployment-live-changes.tsx`
- Modify: `frontend/src/types/index.ts`, `frontend/src/hooks/use-api.ts`, `frontend/src/app/(app)/admin/deployments/page.tsx`, `frontend/src/app/(app)/admin/deployments/[id]/page.tsx`, `frontend/src/app/(app)/admin/deployments/[id]/reapply/page.tsx`, `frontend/src/components/team-serving.tsx`, `frontend/src/components/team-deployment-actions.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`

**Interfaces:**
- Consumes: `live_changes` on admin rows (Task 5), `live_changed_at` on team rows, the endpoints of Tasks 8 and 9.
- Produces:
  - Types: `LiveChangeDiff` (the six optional groups of Task 1, values `string | null`), `LiveChanges {detected_at: string; basis: "applied" | "rendered"; live_hash: string; pools: Record<string, LiveChangeDiff>}`, `ModelDeployment.live_changes: LiveChanges | null`. Team `Deployment` and `ManagedDeployment` gain `live_changed_at: string | null`.
  - `src/lib/live-changes.ts`: `flagText(key: string, values: (string | null)[]): string` (`"--x 1 --x 2"`, `"--x"` for null) and `diffRows(diff: LiveChangeDiff): {kind: "image" | "command" | "changed" | "added" | "removed" | "others"; label: string; portal: string; cluster: string}[]`, in that kind order, keys sorted within a kind.
  - Hooks `useImportLiveChanges(id)` and `useDiscardLiveChanges(id)`: POST `{live_hash}` to the two endpoints, then invalidate `["model-deployments"]`.
  - `LiveChangesCard({ dep }: { dep: ModelDeployment })`: nothing when `dep.live_changes` is null. Otherwise a card with `id="live-changes"`, the detection time, the rendered-basis note when `basis === "rendered"`, one table per pool (the pool heading only for P/D, using `pdPrefill` and `pdDecode`), columns kind, portal, cluster, and the two buttons. Each button asks `window.confirm` with its message and sends the `live_hash` the card shows.
  - Badges: the admin list's status cell, the admin detail header, the team table's status cell and the team detail. Admin rows show the badge when `live_changes` is set, team rows when `live_changed_at` is set.
  - Blocked reapply. On the admin reapply page, when `live_changes` is set, the submit button is disabled and a notice links to `/admin/deployments/<id>#live-changes`. In `OperatorDeploymentActions`, the reapply button is disabled when `live_changed_at` is set, with the team notice under it.
- Messages:

| key | ko | en |
|---|---|---|
| `adminDeployments.liveChangedBadge` | 클러스터에서 직접 수정됨 | Changed in the cluster |
| `adminDeployments.liveChangesTitle` | 클러스터에서 직접 수정한 값 | Values changed in the cluster |
| `adminDeployments.liveChangesDetected` | {time}에 감지했습니다 | Detected {time} |
| `adminDeployments.liveChangesRenderedBasis` | 포털 기록이 없어 지금 포털 설정과 비교했습니다 | No portal record yet, so this compares with the current portal settings |
| `adminDeployments.liveChangesPortal` / `liveChangesCluster` | 포털 / 클러스터 | Portal / Cluster |
| `adminDeployments.liveChangesKind_image`, `_command`, `_changed`, `_added`, `_removed`, `_others` | 이미지, 실행 명령, 변경, 추가, 삭제, 그 밖의 인자 | Image, Command, Changed, Added, Removed, Other arguments |
| `adminDeployments.liveChangesImport` | 가져오기 | Import |
| `adminDeployments.liveChangesImportConfirm` | 이 배포에만 반영되고 레시피는 바뀌지 않습니다. 파드는 재시작되지 않습니다. | This changes only this deployment, not its recipe. Pods do not restart. |
| `adminDeployments.liveChangesDiscard` | 포털 값으로 되돌리기 | Restore portal values |
| `adminDeployments.liveChangesDiscardConfirm` | 클러스터에서 바꾼 값을 지우고 포털 값으로 교체합니다. 파드가 재시작됩니다. | This replaces the cluster's values with the portal's. Pods restart. |
| `adminDeployments.liveChangesImported` / `liveChangesDiscarded` | 가져왔습니다 / 포털 값으로 되돌렸습니다 | Imported / Portal values restored |
| `adminDeployments.liveChangesReapplyBlocked` | 클러스터에서 직접 수정한 값이 있어 다시 적용할 수 없습니다. 배포 상세에서 가져오거나 되돌려 주세요. | This deployment was changed in the cluster. Import or discard those changes on its detail page first. |
| `teamServing.liveChangedBadge` | 클러스터에서 직접 수정됨 | Changed in the cluster |
| `teamServing.liveChangedBlocked` | 관리자가 가져오거나 되돌린 뒤에 다시 적용할 수 있습니다 | You can reapply after an admin imports or discards the changes |

- [ ] **Step 1: Write the failing test** `frontend/tests/live-changes.test.mjs`, loading the module the way `tests/serving-scope.test.mjs` does:

```js
test("diff rows read in a fixed order with flags as typed", () => {
  assert.deepEqual(diffRows({
    image: { portal: "vllm:v1", cluster: "vllm:v2" },
    added: { "enforce-eager": [null] },
    removed: { "max-model-len": ["8192"] },
    changed: { "max-num-seqs": { portal: ["64"], cluster: ["128"] } },
    others: { portal: ["-tp", "2"], cluster: ["-tp", "4"] },
  }), [
    { kind: "image", label: "image", portal: "vllm:v1", cluster: "vllm:v2" },
    { kind: "changed", label: "--max-num-seqs", portal: "--max-num-seqs 64", cluster: "--max-num-seqs 128" },
    { kind: "added", label: "--enforce-eager", portal: "", cluster: "--enforce-eager" },
    { kind: "removed", label: "--max-model-len", portal: "--max-model-len 8192", cluster: "" },
    { kind: "others", label: "others", portal: "-tp 2", cluster: "-tp 4" },
  ]);
});

test("repeated flags keep every occurrence", () => {
  assert.equal(flagText("x", ["1", "2"]), "--x 1 --x 2");
  assert.equal(flagText("x", [null]), "--x");
});
```

- [ ] **Step 2: Run** `node --test tests/live-changes.test.mjs`. Expected: FAIL, file not found.
- [ ] **Step 3: Implement** `src/lib/live-changes.ts`. Run the test again. Expected: PASS.
- [ ] **Step 4: Implement** the types, hooks, card, badges, blocked reapply and messages. The card follows `src/components/deployment-capacity.tsx` for layout and sits on the detail page after the status card.
- [ ] **Step 5: Check.** `npx tsc --noEmit -p .`, `npx eslint` on the changed files, `node --test tests/*.test.mjs`, and a script that loads both message files with `json.load` and compares their key sets. Expected: no errors, all tests pass, identical key sets.
- [ ] **Step 6: Look at it.** On the dev server at :3100 (reuse it if it is running; otherwise start `NEXT_PUBLIC_API_URL=http://localhost:8002 BACKEND_INTERNAL_URL=http://localhost:8002 npx next dev --webpack -p 3100`, since Turbopack fails in this worktree), with a dummy `litellm_session` cookie and `/api/proxy` mocked in Playwright: an admin row with `live_changes` shows the list badge, the detail header badge and the card with both buttons; the import confirm shows its text and posts `{"live_hash": ...}`; the reapply page shows the notice and a disabled button; a team detail with `live_changed_at` shows the badge and a disabled reapply button with the team notice. Say plainly which states could not be exercised.
- [ ] **Step 7: Commit.** Message `Show engine changes made in the cluster and let admins import or discard them`.

### Task 11: Whole-branch verification

- [ ] **Step 1: Backend suite.** From `backend/`: `pytest --deselect tests/test_keys.py --deselect tests/test_teams.py --deselect tests/test_team_requests.py --deselect tests/test_me.py --deselect tests/e2e/test_budget_search.py`. Expected: all pass, with more tests than the 1896 of `origin/main`.
- [ ] **Step 2: Frontend.** The checks of Task 10 Step 5 again on the whole branch.
- [ ] **Step 3: Cluster check on minikube `portal-test`.** Applying migration 071 to the local database or rebuilding the user's compose stack needs the user's OK first. Ask, and skip this step if they decline. With their OK, follow the local K8s testing notes and check:
  - `kubectl set image` on a portal Deployment, and `kubectl edit` of one engine flag on another: within one reconciler pass both show the badge and a `LiveChanged` event, and a second pass adds no event.
  - Import keeps every pod UID (`kubectl get pods -o jsonpath='{.items[*].metadata.uid}'` before and after) and clears the badge. The recipe reapply diff then shows the imported values as differences from the recipe.
  - Discard rolls the pods back to the portal values and clears the badge.
  - `kubectl scale --replicas=3`: the next pass shows Ready 3/3, and a recipe reapply keeps 3.
- [ ] **Step 4: Report.** The test counts, which cluster checks ran, and anything that could not be checked.
