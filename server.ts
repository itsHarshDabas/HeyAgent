/**
 * Express entry point serving the HeyAgent control API (SSE + REST)
 * and mounting Vite middleware in development (or serving dist/ in production).
 * Binds strictly to 0.0.0.0:3000 for AI Studio.
 */

import express from "express";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { CONFIG_TEMPLATE, KOKORO_VOICES } from "./src/shared/heyagent.ts";
import {
  BUILTIN_PLATFORMS,
  safeHref,
  slugifyPlatformId,
  SourceScrapeStatus,
  stripHtmlTags,
} from "./src/shared/hackathons.ts";
import { HeyAgentEngine } from "./server/engine.ts";
import { CustomSourceInput, parseHtmlEvents, runHackathonScrape } from "./server/scraper.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT || 3000);
const HOST = "0.0.0.0";
const IS_PROD = process.env.NODE_ENV === "production";

function sanitizeCustomSources(raw: unknown): CustomSourceInput[] {
  if (!Array.isArray(raw)) return [];
  const out: CustomSourceInput[] = [];
  for (const item of raw.slice(0, 12)) {
    if (!item || typeof item !== "object") continue;
    const obj = item as Record<string, unknown>;
    const name = typeof obj.name === "string" ? stripHtmlTags(obj.name).slice(0, 60) : "";
    const idRaw = typeof obj.id === "string" ? obj.id.trim().slice(0, 40) : slugifyPlatformId(name);
    const id = idRaw.replace(/[^a-z0-9-_]/gi, "").toLowerCase();
    const listingUrl = typeof obj.listingUrl === "string" ? safeHref(obj.listingUrl) : null;
    if (!id || !name || !listingUrl) continue;
    out.push({
      id,
      name,
      listingUrl,
      focus: typeof obj.focus === "string" ? stripHtmlTags(obj.focus).slice(0, 140) : undefined,
      color: typeof obj.color === "string" ? obj.color.slice(0, 20) : undefined,
    });
  }
  return out;
}

async function main() {
  const app = express();
  const defaultJson = express.json({ limit: "256kb" });
  const htmlImportJson = express.json({ limit: "2mb" });
  app.use((req, res, next) => {
    if (req.path === "/api/hackathons/parse-html") {
      next();
      return;
    }
    defaultJson(req, res, next);
  });

  const engine = new HeyAgentEngine();

  // --------------------------------------------------------------------------- API routes
  app.get("/api/health", (_req, res) => {
    res.json({ ok: true, state: engine.state, agents: engine.agents.size });
  });

  app.get("/api/snapshot", (_req, res) => {
    res.json(engine.snapshot());
  });

  app.get("/api/events", (req, res) => {
    res.setHeader("Content-Type", "text/event-stream");
    res.setHeader("Cache-Control", "no-cache, no-transform");
    res.setHeader("Connection", "keep-alive");
    res.flushHeaders?.();

    const write = (payload: Record<string, unknown>) => {
      res.write(`data: ${JSON.stringify(payload)}\n\n`);
    };

    // Match ControlServer hello + last 80 history events replay
    write({ type: "hello", ...engine.snapshot() });
    for (const ev of engine.bus.history.slice(-80)) {
      if (
        ev.type === "hackathons_result" ||
        ev.type === "hackathon_progress" ||
        ev.type === "open_hackathons"
      ) {
        continue;
      }
      write({ ...ev, replay: true });
    }

    const unsubscribe = engine.bus.subscribe((ev) => write(ev));
    const heartbeat = setInterval(() => {
      res.write(": ping\n\n");
    }, 20000);

    req.on("close", () => {
      clearInterval(heartbeat);
      unsubscribe();
    });
  });

  app.post("/api/command", (req, res) => {
    const body = req.body;
    if (!body || typeof body !== "object" || typeof body.cmd !== "string") {
      res.status(400).json({ error: "Missing cmd string" });
      return;
    }
    engine.handleCommand(body as Record<string, unknown>);
    res.json({ ok: true, state: engine.state, selected: engine.selected, active: engine.active });
  });

  app.get("/api/voices", (_req, res) => {
    res.json({ backend: "kokoro", voices: KOKORO_VOICES });
  });

  app.get("/api/sessions", (_req, res) => {
    res.json({ sessions: engine.sessions.all() });
  });

  app.post("/api/sessions/:agent/reset", (req, res) => {
    const { agent } = req.params;
    if (!engine.agents.has(agent)) {
      res.status(404).json({ error: `Unknown agent '${agent}'` });
      return;
    }
    engine.handleCommand({ cmd: "new_session", agent });
    res.json({ ok: true, sessions: engine.sessions.all() });
  });

  app.put("/api/sessions/:agent", (req, res) => {
    const { agent } = req.params;
    const sessionId = typeof req.body?.session_id === "string" ? req.body.session_id.trim() : "";
    if (!engine.agents.has(agent)) {
      res.status(404).json({ error: `Unknown agent '${agent}'` });
      return;
    }
    if (!sessionId) {
      res.status(400).json({ error: "session_id is required" });
      return;
    }
    engine.handleCommand({ cmd: "set_session", agent, session_id: sessionId });
    res.json({ ok: true, sessions: engine.sessions.all() });
  });

  app.get("/api/doctor", (_req, res) => {
    res.json(engine.doctor());
  });

  app.get("/api/config", (_req, res) => {
    res.json({ settings: engine.settings, template: CONFIG_TEMPLATE });
  });

  // --------------------------------------------------------------------------- Hackathon scraper routes
  app.get("/api/hackathons/sources", (_req, res) => {
    res.json({ sources: BUILTIN_PLATFORMS });
  });

  app.post("/api/hackathons/scrape", async (req, res) => {
    try {
      const body = (req.body && typeof req.body === "object" ? req.body : {}) as Record<
        string,
        unknown
      >;
      const platformIds = Array.isArray(body.platformIds)
        ? body.platformIds
            .filter((v): v is string => typeof v === "string" && v.trim().length > 0)
            .slice(0, 30)
            .map((v) => v.trim().slice(0, 40).toLowerCase())
        : undefined;

      const customSources = Array.isArray(body.customSources)
        ? sanitizeCustomSources(body.customSources)
        : engine.getCustomSources();

      const rawMax = Number(body.maxPerSource);
      const maxPerSource = Number.isFinite(rawMax)
        ? Math.max(1, Math.min(50, Math.floor(rawMax)))
        : 30;

      const result = await runHackathonScrape({
        platformIds: platformIds && platformIds.length > 0 ? platformIds : undefined,
        customSources,
        maxPerSource,
        onProgress: (ev) => {
          engine.bus.emit("hackathon_progress", { ...ev });
        },
      });

      res.json(result);
    } catch (err) {
      console.error("Hackathon scrape error:", err);
      res.status(500).json({ error: "Failed to scrape hackathon platforms." });
    }
  });

  app.post("/api/hackathons/parse-html", htmlImportJson, (req, res) => {
    try {
      const body = (req.body && typeof req.body === "object" ? req.body : {}) as Record<
        string,
        unknown
      >;
      const html = typeof body.html === "string" ? body.html : "";
      if (!html.trim()) {
        res.status(400).json({ error: "Please paste page HTML before extracting." });
        return;
      }
      if (html.length > 2_000_000) {
        res.status(413).json({ error: "Pasted HTML exceeds the 2 MB limit." });
        return;
      }

      const rawId = typeof body.platformId === "string" ? body.platformId.trim().slice(0, 40) : "";
      const builtin = BUILTIN_PLATFORMS.find((p) => p.id === rawId.toLowerCase());
      const platformName =
        typeof body.platformName === "string" && body.platformName.trim()
          ? stripHtmlTags(body.platformName).slice(0, 60)
          : builtin?.name || "Imported";
      const platformId =
        builtin?.id ||
        rawId.replace(/[^a-z0-9-_]/gi, "").toLowerCase() ||
        slugifyPlatformId(platformName) ||
        "imported";

      const candidateBase =
        typeof body.baseUrl === "string" && body.baseUrl.trim()
          ? body.baseUrl.trim()
          : builtin?.listingUrl || "https://example.com/";
      const safeBase = safeHref(candidateBase);
      if (!safeBase) {
        res.status(400).json({ error: "Base URL must be a valid http:// or https:// address." });
        return;
      }

      const now = Date.now();
      const started = now;
      const parsed = parseHtmlEvents(html, safeBase, { id: platformId, name: platformName }, now);
      const events = parsed.events.slice(0, 50);

      const status: SourceScrapeStatus = {
        platformId,
        platformName,
        state: events.length > 0 ? "ok" : "spa_empty",
        count: events.length,
        strategyUsed: `paste-${parsed.strategyUsed}`,
        httpStatus: 200,
        durationMs: Math.max(1, Date.now() - started),
        message:
          events.length > 0
            ? `Imported ${events.length} event${events.length === 1 ? "" : "s"} from pasted HTML`
            : "No hackathon cards found — copy the rendered page DOM from browser DevTools",
        scrapedAt: now,
      };

      res.json({ events, status, scrapedAt: now });
    } catch (err) {
      console.error("HTML import parse error:", err);
      res.status(500).json({ error: "Could not parse the pasted HTML." });
    }
  });

  app.use(
    (
      err: { status?: number; type?: string },
      _req: express.Request,
      res: express.Response,
      next: express.NextFunction
    ) => {
      if (err?.type === "entity.too.large" || err?.status === 413) {
        res.status(413).json({ error: "Request body is too large." });
        return;
      }
      if (err?.type === "entity.parse.failed" || err?.status === 400) {
        res.status(400).json({ error: "Invalid JSON payload." });
        return;
      }
      next(err);
    }
  );

  // --------------------------------------------------------------------------- Vite / Static
  if (IS_PROD) {
    const distDir = path.join(__dirname, "dist");
    app.use(express.static(distDir));
    app.get("*", (_req, res) => {
      res.sendFile(path.join(distDir, "index.html"));
    });
  } else {
    const { createServer: createViteServer } = await import("vite");
    const vite = await createViteServer({
      server: { middlewareMode: true, hmr: false },
      appType: "spa",
    });
    app.use(vite.middlewares);
  }

  const server = app.listen(PORT, HOST, () => {
    console.log(`HeyAgent web daemon running at http://${HOST}:${PORT}`);
  });

  const shutdown = () => {
    engine.dispose();
    server.close(() => process.exit(0));
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);
}

main().catch((err) => {
  console.error("Failed to start HeyAgent server:", err);
  process.exit(1);
});
