// A tiny MCP server (stdio, JSON-RPC per line) that gives Claude the Ask GEMS tools, already limited to the asker's login.
// The login's scope comes from ASK_LOGIN (its logins.json entry), set by run.mjs; nothing Claude sends can widen it.
import { createInterface } from "node:readline";
import * as T from "./tools.mjs";

const S = T.scopeOf(JSON.parse(process.env.ASK_LOGIN));
const D = { type: "string", pattern: "^\\d{4}-\\d{2}-\\d{2}$" };
const period = { from: { ...D, description: "First day, YYYY-MM-DD (IST)" }, to: { ...D, description: "Last day, YYYY-MM-DD (IST), inclusive" } };
const campus = { type: "string", description: "Optional: one campus, e.g. 'Vikhroli', 'GMA Kochi', 'Gurugram'" };
const by = (list) => ({ type: "string", enum: list, description: "How to split the rows" });

const TOOLS = [
  (S.school || S.central) && { name: "calling", run: T.calling,
    description: "Exotel calling per campus, person, team or period, as on the dashboards' Central desk and School tabs: dials, connects, connect rate %, talk minutes, incoming/outgoing, unique numbers.",
    schema: { ...period, group_by: by(["campus", "person", "team", "day", "week", "month"]), campus, team: { type: "string", enum: ["both", "central", "school"] } } },
  (S.school || S.central) && { name: "visits", run: T.visits,
    description: "Campus visits booked and walk-ins (visits done), each lead once, as on the dashboards.",
    schema: { ...period, group_by: by(["campus", "person", "day", "week", "month"]), campus } },
  S.biz && { name: "business", run: T.business,
    description: "The Business tab: leads, visits booked, walk-ins, Hot/Warm pipeline, applications, new admissions (Normal/RTE), revenue, discount and billing in rupees.",
    schema: { ...period, group_by: by(["campus", "grade", "campus_grade", "day", "week", "month"]), campus, grade: { type: "string", description: "Optional, e.g. 'Grade 1', 'Nursery'" } } },
  S.biz && { name: "targets", run: T.targets,
    description: "2027-28 admission targets per campus, the monthly phasing, and capacity and current strength.", schema: { campus } },
  S.biz && { name: "marketing", run: T.marketing,
    description: "Marketing audit funnel by channel (Meta, Google, Website, Others), campus or campaign: ad spend, CRM leads, contacted, visits, applications, enrolments, billing, cost per lead, cost per enrolment (CAC), ROI.",
    schema: { ...period, group_by: by(["channel", "campus", "campus_channel", "campaign", "day", "week", "month"]), campus,
      channel: { type: "string", enum: ["Meta", "Google", "Website", "Others"] } } },
  S.school && { name: "crm_live", run: T.crmLive,
    description: "Live counts straight from the CRM right now (up to 92 days): new leads, visits done (walk-ins), visits scheduled for given days, or applications started. Use for today or when the dashboard data may be a few hours old.",
    schema: { what: { type: "string", enum: ["new_leads", "visits_done", "visits_scheduled", "applications_started"] }, ...period,
      group_by: by(["campus", "source", "status", "day", "week", "month"]), campus }, required: ["what", "from", "to"] },
  { name: "campus_info", run: T.campusInfo,
    description: "Campus fact files for any campus: 2027-28 fees by grade (tuition, annual/term fee, total per year, registration and admission fee, uniform/books), transport fees, bus routes and areas served, facilities, curriculum, timings and class sizes. Use for any question about fees, facilities or transport.",
    schema: { campus: { type: "string", description: "Campus, e.g. 'Gurugram', 'GMA Kochi', 'Vikhroli'. Leave out to compare all campuses." },
      topic: { type: "string", enum: ["fees", "transport", "facilities", "overview"] }, grade: { type: "string", description: "Optional, e.g. 'Grade 2', 'Nursery', 'Jr KG'" },
      area: { type: "string", description: "Transport only: a locality to find the bus route for" } }, required: [] },
].filter(Boolean);

const send = (m) => process.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...m }) + "\n");
createInterface({ input: process.stdin }).on("line", async (line) => {
  let m; try { m = JSON.parse(line); } catch { return; }
  if (m.id === undefined) return;   // notifications
  try {
    if (m.method === "initialize") return send({ id: m.id, result: { protocolVersion: m.params?.protocolVersion || "2025-06-18", capabilities: { tools: {} }, serverInfo: { name: "gems", version: "1" } } });
    if (m.method === "tools/list") return send({ id: m.id, result: { tools: TOOLS.map((t) => ({ name: t.name, description: t.description,
      inputSchema: { type: "object", properties: t.schema, required: t.required || (t.schema.from ? ["from", "to"] : []), additionalProperties: false } })) } });
    if (m.method === "tools/call") {
      const t = TOOLS.find((x) => x.name === m.params.name);
      if (!t) return send({ id: m.id, result: { isError: true, content: [{ type: "text", text: "unknown tool" }] } });
      try { return send({ id: m.id, result: { content: [{ type: "text", text: JSON.stringify(await t.run(S, m.params.arguments || {})) }] } }); }
      catch (e) { return send({ id: m.id, result: { isError: true, content: [{ type: "text", text: String(e.message || e) }] } }); }
    }
    if (m.method === "ping") return send({ id: m.id, result: {} });
    send({ id: m.id, error: { code: -32601, message: "method not found" } });
  } catch (e) { send({ id: m.id, error: { code: -32603, message: String(e.message || e) } }); }
});
