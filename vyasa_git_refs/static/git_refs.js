const state = { root: null, timer: null, last: null };
const STORAGE_KEY = "vyasa.gitRefs.active";
const gitRootShellInflight = new Map();

function loadRefState() {
  try {
    return JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

function saveRefState(nextState) {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(nextState));
}

function getSavedRef(root) {
  return loadRefState()[root] || "";
}

function setSavedRef(root, ref) {
  const nextState = loadRefState();
  nextState[root] = ref;
  saveRefState(nextState);
}

function clearSavedRef(root) {
  const nextState = loadRefState();
  delete nextState[root];
  saveRefState(nextState);
}

function currentPathRefForRoot(root) {
  const pretty = window.location.pathname.match(/^\/posts\/([^/]+)\/@ref\/([^/]+)(?:\/|$)/);
  if (pretty && pretty[1] === root) return decodeURIComponent(pretty[2]);
  const internal = window.location.pathname.match(/^\/posts\/([^/@]+)@ref:([^/]+)(?:\/|$)/);
  if (internal && internal[1] === root) return decodeURIComponent(internal[2]);
  const legacy = window.location.pathname.match(/^\/posts\/([^/@]+)@b64:([^/]+)(?:\/|$)/);
  if (!legacy || legacy[1] !== root) return "";
  try {
    const base64 = legacy[2].replace(/-/g, "+").replace(/_/g, "/");
    const binary = atob(base64 + "=".repeat((4 - (base64.length % 4 || 4)) % 4));
    const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  } catch {
    return "";
  }
}

function encodeRefToken(ref) {
  const bytes = new TextEncoder().encode(ref);
  let binary = "";
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function branchPrefix(root, ref) {
  return `${root}/@ref/${encodeURIComponent(ref)}`;
}

function internalBranchPrefix(root, ref) {
  return `${root}/ref:${encodeURIComponent(ref)}`;
}

function treeBranchPrefix(root, ref) {
  return `${root}@ref:${encodeURIComponent(ref)}`;
}

function stripBranchScope(value, root) {
  const pretty = `${root}/@ref/`;
  const internal = `${root}/ref:`;
  const legacy = `${root}@b64:`;
  if (value === root) return "";
  if (value.startsWith(pretty)) {
    const rest = value.slice(pretty.length);
    const slash = rest.indexOf("/");
    return slash >= 0 ? rest.slice(slash + 1) : "";
  }
  if (value.startsWith(internal) || value.startsWith(legacy)) {
    const rest = value.slice(value.indexOf("/") + 1);
    return rest === value ? "" : rest;
  }
  const prefix = `${root}/`;
  return value.startsWith(prefix) ? value.slice(prefix.length) : value;
}

function rewriteHrefForRef(href, root, ref) {
  if (!href) return href;
  const bare = `/posts/${root}`;
  if (href === bare) return `/posts/${branchPrefix(root, ref)}`;
  const prefix = `/posts/`;
  if (href.startsWith(prefix)) {
    const tail = stripBranchScope(href.slice(prefix.length), root);
    return tail ? `/posts/${branchPrefix(root, ref)}/${tail}` : `/posts/${branchPrefix(root, ref)}`;
  }
  return href;
}

function rewritePathForRef(path, root, ref) {
  if (!path) return path;
  const tail = stripBranchScope(path, root);
  return tail ? `${treeBranchPrefix(root, ref)}/${tail}` : treeBranchPrefix(root, ref);
}

function rewriteBranchHref(href, root, ref) {
  if (!href) return href;
  const url = new URL(href, window.location.origin);
  const path = url.searchParams.get("path");
  if (path) url.searchParams.set("path", rewritePathForRef(path, root, ref));
  return `${url.pathname}${url.search}`;
}

function branchShellPath(root, ref, defaultRef) {
  if (!ref || ref === defaultRef) return "";
  return treeBranchPrefix(root, ref);
}

async function replaceRootWithServerShell(root, branchPath, li) {
  const key = `${root}::${branchPath}`;
  if (!gitRootShellInflight.has(key)) {
    gitRootShellInflight.set(key, (async () => {
      const res = await fetch(`/_sidebar/posts/git-root?path=${encodeURIComponent(branchPath)}`, { credentials: "same-origin" });
      if (!res.ok) return null;
      return await res.text();
    })().finally(() => gitRootShellInflight.delete(key)));
  }
  const html = await gitRootShellInflight.get(key);
  if (!html) return null;
  const wrap = document.createElement("div");
  wrap.innerHTML = html.trim();
  const nextLi = wrap.firstElementChild;
  if (!nextLi) return null;
  nextLi.dataset.gitBranchShellApplied = branchPath;
  li.replaceWith(nextLi);
  return nextLi;
}

function ensureBranchShell(root, ref, defaultRef, row) {
  const li = row.closest("li");
  if (!li) return;
  const branchPath = branchShellPath(root, ref, defaultRef);
  if (!branchPath) return;
  if (li.dataset.gitBranchShellApplied === branchPath || li.dataset.gitBranchShellPending === branchPath) return;
  li.dataset.gitBranchShellPending = branchPath;
  li.dataset.gitBranchShellApplied = branchPath;
  replaceRootWithServerShell(root, branchPath, li).then((nextLi) => {
    if (!nextLi) return;
    normalizeBranchTreeLinks(nextLi);
    applySavedGitRefs(nextLi);
    if (window.__vyasaInitFolderChevronState) window.__vyasaInitFolderChevronState(nextLi);
  }).finally(() => {
    if (li.isConnected) delete li.dataset.gitBranchShellPending;
  });
}

function normalizeBranchTreeLinks(rootElement = document) {
  rootElement.querySelectorAll("[data-git-root-row][data-git-root]").forEach((row) => {
    const root = row.dataset.gitRoot;
    const legacyPrefix = `/posts/${root}%40ref%3A`;
    const slashPrefix = `/posts/${root}/ref%3A`;
    row.closest("li")?.querySelectorAll("a[href], a[hx-get]").forEach((link) => {
      ["href", "hx-get"].forEach((attr) => {
        const value = link.getAttribute(attr);
        if (!value || !value.startsWith(legacyPrefix)) return;
        const rest = value.slice(legacyPrefix.length);
        link.setAttribute(attr, `${slashPrefix}${rest}`);
      });
    });
  });
}

function applySavedGitRefs(rootElement = document) {
  rootElement.querySelectorAll("[data-git-root-row][data-git-root]").forEach((row) => {
    const root = row.dataset.gitRoot;
    const label = row.querySelector("[data-git-ref-label]");
    const defaultRef = label?.dataset.gitDefaultRef || "";
    const selectedRef = currentPathRefForRoot(root) || getSavedRef(root);
    const labelRef = selectedRef || defaultRef;
    if (label) label.textContent = labelRef ? `@${labelRef}` : "@";
    const link = row.querySelector("a[href]");
    if (link && selectedRef) {
      const originalHref = link.dataset.gitOriginalHref || link.getAttribute("href") || "";
      const originalPath = link.dataset.gitOriginalPath || link.dataset.path || "";
      link.dataset.gitOriginalHref = originalHref;
      if (originalPath) link.dataset.gitOriginalPath = originalPath;
      const nextHref = rewriteHrefForRef(originalHref, root, selectedRef);
      link.setAttribute("href", nextHref);
      link.setAttribute("hx-get", nextHref);
      if (originalPath) link.dataset.path = rewritePathForRef(originalPath, root, selectedRef);
    }
    const summary = row.closest("summary");
    if (summary) {
      const originalBranchHref = summary.dataset.gitOriginalBranchHref || summary.getAttribute("hx-get") || "";
      if (originalBranchHref) {
        summary.dataset.gitOriginalBranchHref = originalBranchHref;
        summary.setAttribute("hx-get", rewriteBranchHref(originalBranchHref, root, selectedRef));
      }
    }
    ensureBranchShell(root, selectedRef || defaultRef, defaultRef, row);
  });
}

function maybeRedirectCurrentPageToSavedRef() {
  if (/^\/posts\/[^/]+\/@ref\/[^/]+(?:\/|$)/.test(window.location.pathname)) return;
  const match = window.location.pathname.match(/^\/posts\/([^/@]+)\/(.*)$/);
  if (!match) return;
  const [, root, tail] = match;
  const ref = getSavedRef(root);
  if (!ref) return;
  const nextUrl = `/posts/${branchPrefix(root, ref)}/${tail}${window.location.search}${window.location.hash}`;
  if (nextUrl !== `${window.location.pathname}${window.location.search}${window.location.hash}`) {
    window.location.replace(nextUrl);
  }
}

function paletteParts() {
  const p = document.getElementById("vyasa-command-palette");
  if (!p) return {};
  return { p, input: p.querySelector("input"), results: p.querySelector(".vyasa-command-palette-results") };
}

function showMsg(results, text, tone = "muted") {
  const cls = tone === "error" ? "text-rose-600 dark:text-rose-400" : "text-slate-500 dark:text-slate-400";
  results.innerHTML = `<div class="text-xs ${cls}">${text}</div>`;
}

function showBranchLoadingOverlay() {
  if (document.getElementById("vyasa-branch-loading")) return;
  const overlay = document.createElement("div");
  overlay.id = "vyasa-branch-loading";
  overlay.className = "vyasa-branch-loading";
  const spinner = document.createElement("div");
  spinner.className = "vyasa-branch-loading-spinner";
  overlay.appendChild(spinner);
  document.body.appendChild(overlay);
}

function openGitRefPalette(root) {
  const { p, input, results } = paletteParts();
  if (!p || !input || !results) return;
  state.root = root;
  state.last = null;
  p.dataset.mode = "git-ref";
  input.value = "";
  input.placeholder = `Switch ${root} branch or tag...`;
  showMsg(results, "Loading branches...");
  p.classList.remove("hidden");
  input.focus();
  suggestGitRefs();
}

async function resolveGitRef() {
  const { input, results } = paletteParts();
  const ref = input?.value?.trim();
  if (!state.root || !ref) {
    state.last = null;
    showMsg(results, "Type a branch, tag, or commit SHA.");
    return;
  }
  const res = await fetch(`/git-refs/${encodeURIComponent(state.root)}/switch`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ ref, current: window.location.pathname + window.location.search })
  });
  if (!res.ok) {
    state.last = null;
    showMsg(results, await res.text(), "error");
    return;
  }
  state.last = await res.json();
  results.innerHTML = `
    <div class="space-y-2">
      <div class="text-xs text-slate-700 dark:text-slate-300">Switch to <strong>${ref}</strong> at ${state.last.commit.slice(0, 12)}?</div>
      <button type="button" data-git-ref-confirm="${ref.replaceAll('"', "&quot;")}" class="block w-full rounded px-2 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800 border border-slate-200 dark:border-slate-700">Yes, change branch</button>
    </div>`;
}

async function suggestGitRefs() {
  const { input, results } = paletteParts();
  const q = encodeURIComponent(input?.value?.trim() || "");
  const res = await fetch(`/git-refs/${encodeURIComponent(state.root)}/suggest?q=${q}`);
  const data = res.ok ? await res.json() : { refs: [] };
  if (!data.refs.length) {
    await resolveGitRef();
    return;
  }
  results.innerHTML = data.refs.map((ref) => `<button type="button" data-git-ref-suggestion="${ref.replaceAll('"', "&quot;")}" class="block w-full rounded px-2 py-1 text-left text-xs text-slate-700 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800">${ref}</button>`).join("");
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-git-ref-picker]");
  if (!button) return;
  event.preventDefault();
  event.stopPropagation();
  openGitRefPalette(button.dataset.gitRoot);
});

document.addEventListener("input", (event) => {
  const { p } = paletteParts();
  if (p?.dataset.mode !== "git-ref" || event.target.name !== "q") return;
  event.stopImmediatePropagation();
  clearTimeout(state.timer);
  state.timer = setTimeout(suggestGitRefs, 160);
}, true);

document.addEventListener("click", (event) => {
  const suggestion = event.target.closest("[data-git-ref-suggestion]");
  if (!suggestion) return;
  const { input } = paletteParts();
  input.value = suggestion.dataset.gitRefSuggestion;
  resolveGitRef();
}, true);

document.addEventListener("click", (event) => {
  const confirm = event.target.closest("[data-git-ref-confirm]");
  if (!confirm || !state.last?.url || !state.root) return;
  const ref = confirm.dataset.gitRefConfirm || "";
  if (state.last.default_ref && ref === state.last.default_ref) clearSavedRef(state.root);
  else setSavedRef(state.root, ref);
  showBranchLoadingOverlay();
  window.location.assign(state.last.url);
}, true);

document.addEventListener("keydown", (event) => {
  const { p } = paletteParts();
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k" && p) {
    p.dataset.mode = "";
    return;
  }
  if (p?.dataset.mode !== "git-ref") return;
  if (event.key === "Escape") {
    p.dataset.mode = "";
    return;
  }
  if (event.key !== "Enter") return;
  event.preventDefault();
  event.stopImmediatePropagation();
  const confirm = p.querySelector("[data-git-ref-confirm]");
  if (confirm instanceof HTMLElement) confirm.click();
}, true);

document.addEventListener("DOMContentLoaded", () => {
  maybeRedirectCurrentPageToSavedRef();
  applySavedGitRefs(document);
  normalizeBranchTreeLinks(document);
});

document.body.addEventListener("htmx:afterSwap", (event) => {
  applySavedGitRefs(event.target instanceof Element ? event.target : document);
  normalizeBranchTreeLinks(event.target instanceof Element ? event.target : document);
});
