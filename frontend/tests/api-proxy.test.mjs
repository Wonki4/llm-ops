import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The route needs of Next.js only its response, which is the one of the platform with more to it.
const source = await readFile(new URL("../src/app/api/proxy/[...path]/route.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source.replace(/^import .*$/gm, ""), { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { GET } = await import(`data:text/javascript;base64,${Buffer.from(`const NextResponse = Response;\n${outputText}`).toString("base64")}`);

test("a query reaches the backend as it was sent, with every value of a key", async (t) => {
  const asked = t.mock.method(globalThis, "fetch", async () => Response.json({}));
  const url = new URL("http://portal/api/proxy/admin/model-capacity/what-if?name=org%2Fa&name=b+c&days=14&empty=");
  const answer = await GET({ nextUrl: url, method: "GET", headers: new Headers() }, { params: Promise.resolve({ path: url.pathname.split("/").slice(3) }) });
  assert.equal(answer.status, 200);
  const sent = new URL(asked.mock.calls[0].arguments[0]);
  assert.equal(sent.pathname, "/api/admin/model-capacity/what-if");
  assert.deepEqual([...sent.searchParams], [["name", "org/a"], ["name", "b c"], ["days", "14"], ["empty", ""]]);
});
