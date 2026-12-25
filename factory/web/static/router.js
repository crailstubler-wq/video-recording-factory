/**
 * Native zero-dependency Hash URL router.
 * Supported routes:
 *   #/works
 *   #/works/<slug>/ingest | edit[?scene=<id>] | export
 *   #/queue
 *   #/assets/voices | skills
 *   #/settings
 */

const VALID_STEPS = new Set(["ingest", "edit", "export"]);
const VALID_ASSET_TABS = new Set(["voices", "skills"]);

export function parseHash(rawHash = window.location.hash) {
  const cleaned = String(rawHash || "").replace(/^#/, "");
  const [pathPartRaw, queryPartRaw = ""] = cleaned.split("?");
  const pathPart = (pathPartRaw || "/works").replace(/\/+$/, "") || "/works";
  const segments = pathPart.split("/").filter(Boolean);
  const query = new URLSearchParams(queryPartRaw);

  if (!segments.length || segments[0] === "works") {
    if (segments.length >= 2) {
      let slug = "";
      try {
        slug = decodeURIComponent(segments[1]);
      } catch {
        slug = segments[1];
      }
      const stepRaw = segments[2] || "ingest";
      const step = VALID_STEPS.has(stepRaw) ? stepRaw : "ingest";
      return {
        view: "works",
        slug,
        step,
        sceneId: query.get("scene") || "",
      };
    }
    return { view: "works", slug: "", step: "", sceneId: "" };
  }

  if (segments[0] === "queue") {
    return { view: "queue", slug: "", step: "", sceneId: "" };
  }

  if (segments[0] === "assets") {
    const tab = VALID_ASSET_TABS.has(segments[1]) ? segments[1] : "voices";
    return { view: "assets", assetsTab: tab, slug: "", step: "", sceneId: "" };
  }

  if (segments[0] === "settings") {
    return { view: "settings", slug: "", step: "", sceneId: "" };
  }

  // Fallback for legacy hashes
  if (segments[0] === "projects" || segments[0] === "dashboard") {
    return { view: "works", slug: "", step: "", sceneId: "" };
  }
  if (segments[0] === "tasks") {
    return { view: "queue", slug: "", step: "", sceneId: "" };
  }
  if (segments[0] === "voices") {
    return { view: "assets", assetsTab: "voices", slug: "", step: "", sceneId: "" };
  }
  if (segments[0] === "skills") {
    return { view: "assets", assetsTab: "skills", slug: "", step: "", sceneId: "" };
  }
  if (segments[0] === "models") {
    return { view: "settings", slug: "", step: "", sceneId: "" };
  }

  return { view: "works", slug: "", step: "", sceneId: "" };
}

export function buildHash({ view = "works", slug = "", step = "ingest", sceneId = "", assetsTab = "voices" } = {}) {
  if (view === "works") {
    if (slug) {
      const safeStep = VALID_STEPS.has(step) ? step : "ingest";
      const base = `#/works/${encodeURIComponent(slug)}/${safeStep}`;
      if (safeStep === "edit" && sceneId) {
        return `${base}?scene=${encodeURIComponent(sceneId)}`;
      }
      return base;
    }
    return "#/works";
  }
  if (view === "queue") return "#/queue";
  if (view === "assets") {
    const safeTab = VALID_ASSET_TABS.has(assetsTab) ? assetsTab : "voices";
    return `#/assets/${safeTab}`;
  }
  if (view === "settings") return "#/settings";
  return "#/works";
}

export function navigate(route, { replace = false } = {}) {
  const target = buildHash(route);
  if (window.location.hash === target) return target;
  if (replace) {
    window.history.replaceState(null, "", target);
  } else {
    window.location.hash = target;
  }
  return target;
}

export function startRouter(onRoute) {
  const dispatch = () => onRoute(parseHash(window.location.hash));
  window.addEventListener("hashchange", dispatch);
  return () => window.removeEventListener("hashchange", dispatch);
}
