import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/navigation.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.ESNext}}).outputText;
const { activeNavigation, longNavigation, visibleNavigation } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

test("ordinary users keep the eight ungrouped entries", () => {
  const items = visibleNavigation("user", false);
  assert.equal(items.length, 8);
  assert.ok(items.every(item => !item.group));
});
test("the personal entry shows only to a user with a personal grant, next to the team entries", () => {
  assert.ok(!visibleNavigation("user", false).some(item => item.key === "myPersonal"));
  assert.ok(!visibleNavigation("super_user", false).some(item => item.key === "myPersonal"));
  const items = visibleNavigation("user", false, true);
  assert.deepEqual(items.map(item => item.key).slice(4, 8), ["myTeams", "discoverTeams", "myPersonal", "myKeys"]);
  assert.equal(items.length, 9);
  assert.equal(activeNavigation("/personal", items), "myPersonal");
});
test("team management and serving scopes do not grant portal administration", () => {
  assert.deepEqual(visibleNavigation("team_admin", false).filter(i => i.group).map(i => i.key), ["adminRequests"]);
  assert.deepEqual(visibleNavigation("user", true).filter(i => i.group).map(i => i.key), ["servingHome"]);
});
test("only an administrator's menu is long enough for tight rows", () => {
  for (const role of ["user", "team_admin"]) assert.ok(!longNavigation(visibleNavigation(role, true, true)), role);
  assert.ok(longNavigation(visibleNavigation("super_user", false)));
});
test("nested and sibling routes select exactly their owning menu", () => {
  const items = visibleNavigation("super_user", false);
  for (const [path, key] of [["/teams/discover", "discoverTeams"], ["/keys/new", "myKeys"],
    ["/admin/serving/topology", "routingGraph"], ["/admin/models/topology", "routingGraph"], ["/admin/serving", "adminDeployments"], ["/models/calendar", "modelsCalendar"],
    ["/models/org/model", "modelsDashboard"],
    ["/admin/models/detail/org/model", "adminModels"],
    ["/admin/llmd/123", "adminDeployments"], ["/admin/benchmarks/validations/123", "adminBenchmarks"]]) {
    assert.equal(activeNavigation(path, items), key, path);
  }
  assert.equal(activeNavigation("/admin/serving/topology", visibleNavigation("user", true)), "servingHome");
});

test("administration exposes the final three groups without duplicate settings", () => {
  const items=visibleNavigation("super_user",false);
  assert.deepEqual(items.filter(i=>i.group==="serving").map(i=>i.key),["adminDeployments","adminRecipes","adminBenchmarks","infrastructure"]);
  assert.deepEqual(items.filter(i=>i.group==="models").map(i=>i.key),["adminModels","routingGraph"]);
  assert.deepEqual(items.filter(i=>i.group==="people").map(i=>i.key),["adminTeams","adminUsers","adminAccessGroups","adminRequests","adminFinance","adminPolicies"]);
});
const legacySource=await readFile(new URL("../src/lib/legacy-navigation.ts",import.meta.url),"utf8");
const legacyJs=ts.transpileModule(legacySource,{compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText;
const {legacySettingsLocation}=await import(`data:text/javascript;base64,${Buffer.from(legacyJs).toString("base64")}`);
test("legacy settings preserve team and cluster deep links",()=>{
  assert.equal(legacySettingsLocation("tab=clusters&cluster=B&ns=serving"),"/admin/infrastructure?tab=clusters&cluster=B&ns=serving");
  assert.equal(legacySettingsLocation("tab=clusters&team=B","#serving-grants"),"/admin/teams/B?tab=serving&team=B");
  assert.equal(legacySettingsLocation("tab=teams"),"/admin/policies?tab=teams");
  assert.equal(legacySettingsLocation(""),"/admin/policies?tab=keys");
});
