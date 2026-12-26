// SWISS Dispatch Cloudflare Worker relay.
// Handles /rest/v1/flight_events in D1 (phone state snapshots, commands, push subscriptions,
// client presence) and transparently proxies every other Supabase REST/Auth path.
const SUPABASE_ORIGIN = "https://pzvdjaaayjvnwkmodrhf.supabase.co";
let schemaReady = false;

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "*",
  "Access-Control-Allow-Methods": "GET,POST,PATCH,DELETE,OPTIONS",
  "Access-Control-Expose-Headers": "Content-Range",
};

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...CORS },
  });
}

function likePattern(raw) {
  // PostgREST uses * as wildcard; SQLite LIKE uses % and treats _ as wildcard.
  return String(raw || "")
    .replace(/\\/g, "\\\\")
    .replace(/%/g, "\\%")
    .replace(/_/g, "\\_")
    .replace(/\*/g, "%");
}

async function ensureSchema(env) {
  if (schemaReady) return;
  await env.DB.prepare(
    "CREATE TABLE IF NOT EXISTS flight_events (" +
      "id INTEGER PRIMARY KEY AUTOINCREMENT, " +
      "flight_id TEXT, kind TEXT NOT NULL, detail TEXT, at_utc TEXT NOT NULL)"
  ).run();
  await env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_fe_kind ON flight_events (kind)").run();
  schemaReady = true;
}

function parseFilters(url) {
  const clauses = [];
  const binds = [];
  for (const [key, rawVal] of url.searchParams.entries()) {
    if (!["id", "kind", "flight_id"].includes(key)) continue;
    const val = String(rawVal || "");
    if (val.startsWith("eq.")) {
      clauses.push(`${key} = ?`);
      binds.push(val.slice(3));
    } else if (val.startsWith("like.")) {
      clauses.push(`${key} LIKE ? ESCAPE '\\'`);
      binds.push(likePattern(val.slice(5)));
    } else if (val.startsWith("in.(") && val.endsWith(")")) {
      const parts = val.slice(4, -1).split(",").map((x) => x.replace(/^"|"$/g, ""));
      if (parts.length) {
        clauses.push(`${key} IN (${parts.map(() => "?").join(",")})`);
        binds.push(...parts);
      }
    }
  }
  return { where: clauses.length ? ` WHERE ${clauses.join(" AND ")}` : "", binds };
}

function parseSelect(url) {
  const raw = url.searchParams.get("select") || "*";
  if (raw === "*") return null;
  const allowed = new Set(["id", "flight_id", "kind", "detail", "at_utc"]);
  const cols = raw.split(",").map((s) => s.trim()).filter((s) => allowed.has(s));
  return cols.length ? cols : null;
}

function shape(row, cols) {
  if (!row) return row;
  if (!cols) return row;
  const out = {};
  for (const c of cols) out[c] = row[c];
  return out;
}

function orderClause(url) {
  const raw = url.searchParams.get("order") || "";
  if (!raw) return "";
  const [col, dir] = raw.split(".");
  if (!["id", "at_utc"].includes(col)) return "";
  return ` ORDER BY ${col} ${String(dir || "asc").toLowerCase() === "desc" ? "DESC" : "ASC"}`;
}

function limitClause(url) {
  let out = "";
  const limit = Number(url.searchParams.get("limit"));
  if (Number.isFinite(limit) && limit > 0) out += ` LIMIT ${Math.min(1000, Math.floor(limit))}`;
  const offset = Number(url.searchParams.get("offset"));
  if (Number.isFinite(offset) && offset > 0) out += ` OFFSET ${Math.floor(offset)}`;
  return out;
}

function pickFields(obj) {
  const out = {};
  for (const key of ["flight_id", "kind", "detail", "at_utc"]) {
    if (Object.prototype.hasOwnProperty.call(obj, key)) {
      let value = obj[key];
      if (value !== null && typeof value === "object") value = JSON.stringify(value);
      out[key] = value;
    }
  }
  return out;
}

async function handleEvents(request, env, url) {
  await ensureSchema(env);
  const method = request.method.toUpperCase();
  const { where, binds } = parseFilters(url);
  const cols = parseSelect(url);

  if (method === "GET") {
    const q = `SELECT * FROM flight_events${where}${orderClause(url)}${limitClause(url)}`;
    const res = await env.DB.prepare(q).bind(...binds).all();
    const rows = (res.results || []).map((r) => shape(r, cols));
    return json(rows, 200);
  }

  if (method === "POST") {
    const body = await request.json();
    const items = Array.isArray(body) ? body : [body];
    const created = [];
    for (const item of items) {
      const fields = pickFields(item || {});
      if (!fields.at_utc) fields.at_utc = new Date().toISOString();
      if (!fields.kind) continue;
      const res = await env.DB.prepare(
        "INSERT INTO flight_events (flight_id, kind, detail, at_utc) VALUES (?, ?, ?, ?)"
      ).bind(fields.flight_id ?? null, fields.kind, fields.detail ?? null, fields.at_utc).run();
      const id = res.meta?.last_row_id;
      if (id != null) {
        const row = await env.DB.prepare("SELECT * FROM flight_events WHERE id = ?").bind(id).first();
        if (row) created.push(shape(row, cols));
      }
    }
    return json(created, 201);
  }

  if (method === "PATCH") {
    const body = pickFields(await request.json());
    const keys = Object.keys(body);
    if (!where || !keys.length) return json([], 200);
    const sql = `UPDATE flight_events SET ${keys.map((k) => `${k} = ?`).join(", ")}${where}`;
    await env.DB.prepare(sql).bind(...keys.map((k) => body[k]), ...binds).run();
    const rowsRes = await env.DB.prepare(`SELECT * FROM flight_events${where}`).bind(...binds).all();
    return json((rowsRes.results || []).map((r) => shape(r, cols)), 200);
  }

  if (method === "DELETE") {
    if (where) await env.DB.prepare(`DELETE FROM flight_events${where}`).bind(...binds).run();
    return new Response(null, { status: 204, headers: CORS });
  }

  return json({ error: "Method not allowed" }, 405);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
    if (url.pathname === "/rest/v1/flight_events") {
      try {
        return await handleEvents(request, env, url);
      } catch (err) {
        return json({ error: String(err && err.message ? err.message : err) }, 500);
      }
    }
    // Everything else (Auth, profiles, aircraft, flights) is proxied to Supabase unchanged.
    const target = new URL(url.pathname + url.search, SUPABASE_ORIGIN);
    const headers = new Headers(request.headers);
    headers.delete("host");
    const init = { method: request.method, headers, redirect: "manual" };
    if (!["GET", "HEAD"].includes(request.method.toUpperCase())) {
      init.body = request.body;
    }
    return fetch(target.toString(), init);
  },
};
