import assert from "node:assert/strict";
import test from "node:test";
import { stepsOf } from "../src/lib/personal-key-rates.ts";

const both = { only_gateway: false, tpm: 100000, rpm: 1000, same: 20, other: 3, emptied: 0, items: [], default: { tpm: 50, rpm: 5 } };
const alone = { ...both, only_gateway: true, same: 0, emptied: 20 };

test("the values in LiteLLM can go once the default holds everybody", () => {
  assert.deepEqual(stepsOf(both), { empty: true, fill: false, missing: false });
  for (const rate of [{ tpm: null, rpm: 5 }, { tpm: 50, rpm: null }, { tpm: null, rpm: null }])
    assert.deepEqual(stepsOf({ ...both, default: rate }), { empty: false, fill: false, missing: true });
  assert.deepEqual(stepsOf({ ...both, same: 0 }), { empty: true, fill: false, missing: false }, "new keys would get them");
});

test("they can come back, and keys that were left behind can follow", () => {
  assert.deepEqual(stepsOf(alone), { empty: false, fill: true, missing: false });
  assert.deepEqual(stepsOf({ ...alone, same: 2 }), { empty: true, fill: true, missing: false });
  assert.deepEqual(stepsOf({ ...both, emptied: 4 }), { empty: false, fill: true, missing: false }, "filling comes first when it stopped half way");
});
