from __future__ import annotations

import asyncio
import base64
import importlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote

from fasthtml.common import NotStr, to_xml
from monsterui.all import UkIcon
from starlette.responses import JSONResponse, Response
from vyasa.config import get_config
from vyasa.extensions import AssetBundle, ExtensionMeta, NavigationAction, VyasaExtensionBase

SAFE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@+-]{0,180}$")
MODULE_DIR = Path(__file__).resolve().parent


@dataclass
class GitRefsState:
    task: asyncio.Task | None = None
    repos: dict[str, Path] = field(default_factory=dict)
    snapshots: dict[tuple[str, str], Path] = field(default_factory=dict)


STATE = GitRefsState()
_ORIGINAL_CONTENT_ROOT_AND_RELATIVE = None
_ORIGINAL_BREADCRUMBS = None


def _cfg() -> dict:
    raw = get_config().get_extensions_config().get("git_refs", {})
    return raw if isinstance(raw, dict) else {}


def _cache_dir() -> Path:
    raw = str(_cfg().get("cache_dir") or "~/.cache/vyasa/git-refs")
    path = Path(raw).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _repo_roots() -> dict[str, Path]:
    roots = {}
    for root in [get_config().get_root_folder(), *get_config().get_vyasa_roots()]:
        if (root / ".git").exists():
            roots[root.name] = root
    return roots


def _git(root: Path, *args: str, timeout: int = 20, git_dir: bool = False) -> str:
    cmd = ["git", f"--git-dir={root}", *args] if git_dir else ["git", "-C", str(root), *args]
    out = subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return out.stdout.strip()


def _safe_ref(ref: str) -> str | None:
    ref = str(ref or "").strip()
    return ref if SAFE_REF.fullmatch(ref) and ".." not in ref and ref[-1:] not in {".", "/"} else None


def _token(ref: str) -> str:
    return base64.urlsafe_b64encode(ref.encode()).decode().rstrip("=")


def _untoken(ref: str) -> str:
    if ref.startswith("b64:"):
        raw = ref.removeprefix("b64:")
        return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    if ref.startswith("ref:"):
        return unquote(ref.removeprefix("ref:"))
    return ref


def _pretty_token(ref: str) -> str:
    return quote(ref, safe="")


def _internal_ref(ref: str) -> str:
    return f"ref:{_pretty_token(ref)}"


def _split_pretty_ref_slug(slug: str | Path) -> tuple[str | None, str | None, tuple[str, ...]]:
    parts = Path(str(slug).strip("/")).parts
    if len(parts) >= 3 and parts[1] == "@ref":
        return parts[0], unquote(parts[2]), parts[3:]
    if len(parts) >= 2 and parts[1].startswith("ref:"):
        return parts[0], unquote(parts[1].removeprefix("ref:")), parts[2:]
    return None, None, parts


def _mirror_path(root_id: str) -> Path:
    return _cache_dir() / "mirrors" / f"{root_id}.git"


def _snapshot_path(root_id: str, commit: str) -> Path:
    return _cache_dir() / "snapshots" / root_id / commit


def _ensure_mirror(root_id: str, source: Path) -> Path:
    mirror = _mirror_path(root_id)
    if not mirror.exists():
        mirror.parent.mkdir(parents=True, exist_ok=True)
        try:
            clone_source = _git(source, "remote", "get-url", "origin")
        except Exception:
            clone_source = str(source)
        subprocess.run(["git", "clone", "--mirror", clone_source, str(mirror)], check=True, timeout=60)
    return mirror


def _fetch_mirror(mirror: Path, timeout: int = 20) -> None:
    _git(mirror, "fetch", "--prune", "--tags", "origin", timeout=timeout, git_dir=True)


def _materialize(root_id: str, source: Path, ref: str) -> tuple[str, Path]:
    ref = _untoken(ref)
    cached = STATE.snapshots.get((root_id, ref))
    if cached and cached.exists():
        return cached.name, cached
    mirror = _ensure_mirror(root_id, source)
    _fetch_mirror(mirror, int(_cfg().get("fetch_timeout_seconds", 20)))
    _, commit = _resolve(mirror, ref, git_dir=True)
    target = _snapshot_path(root_id, commit)
    if not target.exists():
        tmp = target.with_name(f".{commit}.tmp")
        tmp.mkdir(parents=True, exist_ok=True)
        archive = subprocess.Popen(["git", f"--git-dir={mirror}", "archive", commit], stdout=subprocess.PIPE)
        subprocess.run(["tar", "-x", "-C", str(tmp)], stdin=archive.stdout, check=True)
        if archive.stdout:
            archive.stdout.close()
        archive.wait(timeout=20)
        tmp.rename(target)
    STATE.snapshots[(root_id, ref)] = target
    return commit, target


def _snapshot_for_ref(root_id: str, source: Path, ref: str) -> Path | None:
    ref = _untoken(ref)
    cached = STATE.snapshots.get((root_id, ref))
    if cached and cached.exists():
        return cached
    try:
        mirror = _ensure_mirror(root_id, source)
        _, commit = _resolve(mirror, ref, git_dir=True)
        target = _snapshot_path(root_id, commit)
        if target.exists():
            STATE.snapshots[(root_id, ref)] = target
            return target
    except Exception:
        return None
    return None


def _safe_path(path: str) -> str:
    parts = Path(str(path or "").strip("/")).parts
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("bad path")
    return "/".join(parts)


def _resolve(root: Path, ref: str, *, git_dir: bool = False) -> tuple[str, str]:
    ref = _untoken(ref)
    safe = _safe_ref(ref)
    if not safe:
        raise ValueError("bad ref")
    for candidate in (f"refs/remotes/origin/{safe}", f"refs/tags/{safe}", safe):
        try:
            return candidate, _git(root, "rev-parse", "--verify", f"{candidate}^{{commit}}", git_dir=git_dir)
        except subprocess.CalledProcessError:
            pass
    raise FileNotFoundError(ref)


def _suggest_refs(root_id: str, source: Path, query: str, limit: int = 100) -> list[str]:
    mirror = _ensure_mirror(root_id, source)
    refs = _git(
        mirror,
        "for-each-ref",
        "--format=%(refname)",
        "refs/heads",
        "refs/remotes/origin",
        "refs/tags",
        git_dir=True,
    ).splitlines()
    needle = query.strip().lower()
    names: list[str] = []
    for ref in refs:
        name = (
            ref.removeprefix("refs/heads/")
            .removeprefix("refs/remotes/origin/")
            .removeprefix("refs/tags/")
        )
        if not name or name == "HEAD" or name in names:
            continue
        if needle and _fuzzy_score(name.lower(), needle) is None:
            continue
        names.append(name)
    names.sort(key=lambda item: _suggest_sort_key(item, needle))
    return names[:limit]


def _fuzzy_score(text: str, needle: str) -> tuple[int, int, int] | None:
    if not needle:
        return (0, 0, len(text))
    pos = -1
    hits: list[int] = []
    for ch in needle:
        pos = text.find(ch, pos + 1)
        if pos < 0:
            return None
        hits.append(pos)
    span = hits[-1] - hits[0]
    gaps = sum((b - a - 1) for a, b in zip(hits, hits[1:]))
    start = hits[0]
    return (start, gaps + span, len(text))


def _suggest_sort_key(name: str, needle: str) -> tuple[int, int, int, str]:
    lowered = name.lower()
    if not needle:
        return (0 if lowered in {"main", "master"} else 1, 0, len(name), lowered)
    if lowered.startswith(needle):
        return (0, 0, len(name), lowered)
    score = _fuzzy_score(lowered, needle)
    if score is None:
        return (9, 9, 9, lowered)
    return (1, score[0], score[1], lowered)


def _default_ref(root_id: str) -> str:
    source = _repo_roots().get(root_id)
    if not source:
        return ""
    try:
        local = _git(source, "branch", "--show-current")
        if local:
            return local.strip()
    except Exception:
        pass
    try:
        mirror = _ensure_mirror(root_id, source)
        head = _git(mirror, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", git_dir=True)
        return head.removeprefix("origin/").strip()
    except Exception:
        suggestions = _suggest_refs(root_id, source, "", limit=1)
        return suggestions[0] if suggestions else ""


def _posts_url_for_ref(root_id: str, ref: str, tail: str = "") -> str:
    clean_tail = str(tail or "").strip("/")
    if ref == _default_ref(root_id):
        return f"/posts/{root_id}/{clean_tail}".rstrip("/")
    return f"/posts/{root_id}/@ref/{_pretty_token(ref)}/{clean_tail}".rstrip("/")


def _split_root_slug(slug: str) -> tuple[str, tuple[str, ...]]:
    alias, _ref, tail = _split_pretty_ref_slug(slug)
    if alias:
        return alias, tail
    parts = Path(str(slug or "").strip("/")).parts
    head = parts[0] if parts else ""
    return (head.split("@", 1)[0] if head else ""), parts[1:]


def _branch_row_action(*, slug=None, title="", context="tree"):
    root_id, tail = _split_root_slug(str(slug or ""))
    is_root_row = not tail or (len(tail) == 1 and tail[0].lower() in {"index", "readme"})
    if context not in {"tree", "tree-inline"} or not is_root_row or root_id not in _repo_roots():
        return None
    return NavigationAction(
        id="git_refs.switch",
        label=f"Switch branch for {title}",
        icon_text=NotStr(to_xml(UkIcon("git-branch"))),
        attrs={"data_git_ref_picker": "true", "data_git_root": root_id, "data_inline_state_button": "true"},
        row_attrs={"data_git_root_row": "true", "data_git_root": root_id},
        state_text="@",
        state_attrs={
            "data_git_ref_label": "true",
            "data_git_root": root_id,
            "data_git_default_ref": _default_ref(root_id),
        },
    )


def _content_root_resolver(request) -> Path | None:
    root_id, ref = request.root_id, request.ref
    source = _repo_roots().get(root_id)
    if not source:
        return None
    path = _snapshot_for_ref(root_id, source, ref)
    if path:
        return path
    try:
        _, path = _materialize(root_id, source, ref)
        return path
    except Exception:
        return None


def _pretty_content_root_and_relative(slug: str | Path):
    alias, ref, tail = _split_pretty_ref_slug(slug)
    if alias and ref:
        from vyasa.extensions import ContentRootRequest, get_extension_runtime
        from vyasa.helpers import get_content_mounts

        mounts = get_content_mounts()
        for mount_alias, _ in mounts:
            if mount_alias != alias:
                continue
            try:
                runtime = get_extension_runtime()
                relative = Path(*tail) if tail else Path()
                request = ContentRootRequest(alias, ref, relative)
                for resolver in runtime.content_root_resolvers if runtime else []:
                    root = resolver(request)
                    if root:
                        return root, relative
            except Exception:
                return None, Path(*tail) if tail else Path()
    return _ORIGINAL_CONTENT_ROOT_AND_RELATIVE(slug)


def _install_pretty_ref_slug_support() -> None:
    global _ORIGINAL_CONTENT_ROOT_AND_RELATIVE
    modules = (
        "vyasa.helpers",
        "vyasa.content_routes",
        "vyasa.sidebar_helpers",
        "vyasa.markdown_fence",
        "vyasa.extensions_builtin.scoped_custom_css",
        "vyasa.extensions_builtin.markdown.renderer",
    )
    helpers = importlib.import_module("vyasa.helpers")
    if _ORIGINAL_CONTENT_ROOT_AND_RELATIVE is None:
        _ORIGINAL_CONTENT_ROOT_AND_RELATIVE = helpers.content_root_and_relative
    helpers.content_root_and_relative = _pretty_content_root_and_relative
    for name in modules[1:]:
        module = importlib.import_module(name)
        if hasattr(module, "content_root_and_relative"):
            setattr(module, "content_root_and_relative", _pretty_content_root_and_relative)


def _pretty_breadcrumbs(path, slug_to_title, abbreviations, *, disable_boost=False, include_current=False, current_anchor=None):
    module = importlib.import_module("vyasa.content_routes")
    alias, ref, tail = _split_pretty_ref_slug(path)
    if not alias or not ref:
        return _ORIGINAL_BREADCRUMBS(path, slug_to_title, abbreviations, disable_boost=disable_boost, include_current=include_current, current_anchor=current_anchor)
    parts = [alias, *tail]
    if len(parts) < 2:
        return None
    boost_attrs = {"hx_boost": "false"} if disable_boost else {}
    items = [module.Span(module.A("Posts", href="/", cls="hover:underline whitespace-nowrap", **boost_attrs), cls="inline-flex min-w-0 items-center")]
    breadcrumb_parts = parts if include_current else parts[:-1]
    for idx, part in enumerate(breadcrumb_parts):
        href = _posts_url_for_ref(alias, ref, "/".join(tail[:idx])) if idx == 0 else _posts_url_for_ref(alias, ref, "/".join(tail[:idx + 1]))
        label = f"{slug_to_title(part, abbreviations=abbreviations)} @{ref}" if idx == 0 else slug_to_title(part, abbreviations=abbreviations)
        items.append(module.Span(module.Span(module.UkIcon("chevron-right", cls="w-3 h-3"), cls="opacity-50"), module.A(label, href=href, cls="hover:underline whitespace-nowrap", **boost_attrs), cls="inline-flex min-w-0 items-center gap-2"))
    return module.Div(*items, cls="vyasa-breadcrumbs mb-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-slate-500 dark:text-slate-400")


def _install_breadcrumb_patch() -> None:
    global _ORIGINAL_BREADCRUMBS
    module = importlib.import_module("vyasa.content_routes")
    if _ORIGINAL_BREADCRUMBS is None:
        _ORIGINAL_BREADCRUMBS = module._breadcrumbs
    module._breadcrumbs = _pretty_breadcrumbs


async def _poll_loop() -> None:
    interval = int(_cfg().get("poll_interval_seconds", 60))
    timeout = int(_cfg().get("fetch_timeout_seconds", 20))
    while True:
        STATE.repos = _repo_roots()
        for root_id, root in STATE.repos.items():
            try:
                mirror = await asyncio.to_thread(_ensure_mirror, root_id, root)
                await asyncio.to_thread(_fetch_mirror, mirror, timeout)
            except Exception:
                pass
        await asyncio.sleep(max(interval, 10))


class GitRefsExtension(VyasaExtensionBase):
    def register(self, app) -> None:
        _install_pretty_ref_slug_support()
        _install_breadcrumb_patch()
        app.assets.bundle(AssetBundle(
            "git_refs.runtime",
            css=("/static/extensions/git_refs/git_refs.css",),
            js=("/static/extensions/git_refs/git_refs.js",),
            static_dir=MODULE_DIR / "static",
        ))
        app.routes.add("/git-refs", _routes)
        app.routes.add("/posts", _routes)
        app.navigation.sidebar_row_action(_branch_row_action)
        app.content_source.root_resolver(_content_root_resolver)
        app.lifecycle.startup(self.start)
        app.lifecycle.shutdown(self.stop)

    async def start(self) -> None:
        STATE.repos = _repo_roots()
        if STATE.task is None or STATE.task.done():
            STATE.task = asyncio.create_task(_poll_loop())

    async def stop(self) -> None:
        if STATE.task:
            STATE.task.cancel()


def _routes(rt, runtime) -> None:
    @rt("/git-refs/roots")
    def roots():
        STATE.repos = _repo_roots()
        return JSONResponse({"roots": sorted(STATE.repos)})

    @rt("/git-refs/{root}/resolve", methods=["POST"])
    async def resolve(request, root: str):
        body = json.loads((await request.body()).decode() or "{}")
        repo = STATE.repos.get(root) or _repo_roots().get(root)
        if not repo:
            return Response("Unknown root", status_code=404)
        try:
            canonical, commit = _resolve(_ensure_mirror(root, repo), str(body.get("ref", "")), git_dir=True)
        except ValueError:
            return Response("Invalid ref", status_code=400)
        except FileNotFoundError:
            return Response("Ref not found", status_code=404)
        return JSONResponse({"root": root, "ref": body.get("ref"), "canonical": canonical, "commit": commit})

    @rt("/git-refs/{root}/suggest")
    def suggest(root: str, q: str = ""):
        repo = STATE.repos.get(root) or _repo_roots().get(root)
        if not repo:
            return Response("Unknown root", status_code=404)
        try:
            return JSONResponse({"refs": _suggest_refs(root, repo, q)})
        except Exception:
            return JSONResponse({"refs": []})

    @rt("/git-refs/{root}/switch", methods=["POST"])
    async def switch(request, root: str):
        body = json.loads((await request.body()).decode() or "{}")
        repo = STATE.repos.get(root) or _repo_roots().get(root)
        if not repo:
            return Response("Unknown root", status_code=404)
        ref = str(body.get("ref", ""))
        try:
            commit, _ = _materialize(root, repo, ref)
        except ValueError:
            return Response("Invalid ref", status_code=400)
        except (FileNotFoundError, subprocess.CalledProcessError):
            return Response("Branch not found", status_code=404)
        current = str(body.get("current", "/") or "/")
        rest = current.split("/posts/", 1)[-1].split("?", 1)[0].strip("/")
        current_root, current_tail = _split_root_slug(rest)
        tail = "/".join(current_tail) if current_root == root else ""
        default_ref = _default_ref(root)
        return JSONResponse({"url": _posts_url_for_ref(root, ref, tail), "commit": commit, "default_ref": default_ref})

    @rt("/posts/{root}/@ref/{ref}")
    def pretty_post_root(root: str, ref: str, htmx=None, request=None):
        from vyasa.core import post_detail

        return post_detail(f"{root}/@ref/{ref}", htmx, request)

    @rt("/posts/{root}/@ref/{ref}/{path:path}")
    def pretty_post_detail(root: str, ref: str, path: str, htmx=None, request=None):
        from vyasa.core import post_detail

        slug = f"{root}/@ref/{ref}/{path}".strip("/")
        return post_detail(slug, htmx, request)

    @rt("/git-refs/{root}/tree")
    def tree(root: str, ref: str = "main", path: str = ""):
        repo = STATE.repos.get(root) or _repo_roots().get(root)
        if not repo:
            return Response("Unknown root", status_code=404)
        try:
            mirror = _ensure_mirror(root, repo)
            _, commit = _resolve(mirror, ref, git_dir=True)
            clean_path = _safe_path(path) if path else ""
            spec = f"{commit}:{clean_path}" if clean_path else commit
            lines = _git(mirror, "ls-tree", spec, git_dir=True).splitlines()
        except ValueError:
            return Response("Invalid input", status_code=400)
        except (FileNotFoundError, subprocess.CalledProcessError):
            return Response("Not found", status_code=404)
        return JSONResponse({"root": root, "ref": ref, "commit": commit, "entries": lines})

    @rt("/git-refs/{root}/raw")
    def raw(root: str, ref: str = "main", path: str = ""):
        repo = STATE.repos.get(root) or _repo_roots().get(root)
        if not repo:
            return Response("Unknown root", status_code=404)
        try:
            mirror = _ensure_mirror(root, repo)
            _, commit = _resolve(mirror, ref, git_dir=True)
            content = _git(mirror, "show", f"{commit}:{_safe_path(path)}", git_dir=True)
        except ValueError:
            return Response("Invalid input", status_code=400)
        except (FileNotFoundError, subprocess.CalledProcessError):
            return Response("Not found", status_code=404)
        return Response(content, media_type="text/plain; charset=utf-8")


EXTENSION = GitRefsExtension(
    ExtensionMeta(
        "git_refs",
        "route",
        ("cap:route:git_refs", "bundle:git_refs.runtime"),
        route_prefixes=("/git-refs", "/posts"),
        scope_disable=True,
        asset_bundles=("git_refs.runtime",),
    )
)
