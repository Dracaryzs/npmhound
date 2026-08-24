#!/usr/bin/env python3
"""
npmHound - a BloodHound OpenGraph collector for the npm supply chain.

Maps npm maintainers -> the packages they can publish -> the packages that
depend on those, so you can pathfind a maintainer-account compromise through
its full downstream blast radius. Bridges into SpecterOps' GitHub OpenGraph
subgraph (GH_User / GH_Repository) where that data is present.

All data comes from the public npm registry. No account, no token, no auth.
Standard library only - no pip install required.

Usage:
    python3 npmhound.py                       # sensible defaults
    python3 npmhound.py --depth 3 --max-packages 1500
    python3 npmhound.py --seeds express eslint webpack
    python3 npmhound.py --seed-file myseeds.txt --out mygraph.json

Output: an OpenGraph JSON payload to upload at
    BloodHound -> Administration -> Data Collection -> File Ingest
"""

import argparse
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

__version__ = "1.1.0"

REGISTRY = "https://registry.npmjs.org"
USER_AGENT = f"npmHound/{__version__} (BloodHound OpenGraph collector)"

# Namespace prefix for all custom kinds. Must not collide with built-in
# BloodHound kinds, and must match ^[A-Za-z0-9_]+$ for edges.
NS = "npm"

NODE_PACKAGE = f"{NS}_Package"
NODE_MAINTAINER = f"{NS}_Maintainer"
NODE_REGISTRY = f"{NS}_Registry"

EDGE_CAN_PUBLISH = f"{NS}_CanPublishTo"
EDGE_DEPENDENCY_OF = f"{NS}_DependencyOf"
EDGE_CONTAINS = f"{NS}_Contains"
EDGE_SAME_IDENTITY = f"{NS}_SameIdentityAs"
EDGE_PUBLISHES_TO = f"{NS}_PublishesTo"

SOURCE_KIND = "npm"

# Widely-deployed application-layer packages. Crawling *down* from these and
# then inverting the dependency edges is what surfaces the concentration risk:
# a handful of tiny leaf utilities that everything above them depends on.
DEFAULT_SEEDS = [
    "express", "eslint", "webpack", "react", "react-dom", "vue", "axios",
    "jest", "typescript", "babel-loader", "@babel/core", "rollup", "vite",
    "next", "nuxt", "svelte", "prettier", "mocha", "chai", "nodemon",
    "socket.io", "mongoose", "sequelize", "knex", "pg", "mysql2", "redis",
    "dotenv", "winston", "commander", "yargs", "inquirer", "cheerio",
    "puppeteer", "nx", "postcss", "tailwindcss", "sass", "esbuild",
]


class Fetcher:
    """Cached, rate-limited, retrying fetcher for the public npm registry."""

    def __init__(self, cache_dir, delay=0.05, timeout=20, retries=3, quiet=False):
        self.cache_dir = cache_dir
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self.quiet = quiet
        self.lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.errors = 0
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    def _cache_path(self, pkg):
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", pkg)
        return os.path.join(self.cache_dir, f"{safe}.json")

    def get_latest(self, pkg):
        """Return the latest version manifest for a package, or None.

        /<pkg>/latest is a single small document that carries dependencies,
        maintainers and repository together - far lighter on the registry
        than pulling the full packument, which for popular packages runs to
        megabytes of historical version data we do not need.
        """
        if self.cache_dir:
            path = self._cache_path(pkg)
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        with self.lock:
                            self.hits += 1
                        return json.load(fh)
                except (ValueError, OSError):
                    pass  # corrupt cache entry, refetch

        # Scoped packages (@scope/name) must have the slash percent-encoded.
        url = f"{REGISTRY}/{urllib.parse.quote(pkg, safe='@')}/latest"
        data = None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json",
                })
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (404, 405):
                    break  # unpublished / no latest tag - not retryable
                if exc.code in (429, 500, 502, 503, 504):
                    time.sleep(2 ** attempt)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                time.sleep(2 ** attempt)

        with self.lock:
            if data is None:
                self.errors += 1
            else:
                self.misses += 1

        if data is not None and self.cache_dir:
            try:
                with open(self._cache_path(pkg), "w", encoding="utf-8") as fh:
                    json.dump(data, fh)
            except OSError:
                pass

        if self.delay:
            time.sleep(self.delay)
        return data


CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean(value, limit=300):
    """Strip control characters, which BloodHound warns can break ingest."""
    if not isinstance(value, str):
        return ""
    return CONTROL_CHARS.sub("", value).strip()[:limit]


GITHUB_PATTERNS = [
    re.compile(r"github\.com[:/]+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"),
    re.compile(r"^github:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$"),
    re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$"),
]


def parse_github(repository):
    """Pull (owner, repo) out of an npm `repository` field, or (None, None).

    npm accepts a string or an object, and the URL shows up as git://,
    git+https://, https://, or the github:owner/repo shorthand.
    """
    if not repository:
        return None, None
    if isinstance(repository, str):
        url = repository
    elif isinstance(repository, dict):
        url = repository.get("url") or ""
    else:
        return None, None
    url = url.strip().replace("git+", "")
    for pattern in GITHUB_PATTERNS:
        match = pattern.search(url)
        if match:
            owner, repo = match.group(1), match.group(2)
            if owner and repo:
                return owner, repo
    return None, None


def crawl(seeds, depth, max_packages, fetcher, workers=8, quiet=False):
    """Breadth-first crawl of runtime dependencies from a seed set.

    Only production `dependencies` are followed. devDependencies never reach
    a consumer's install tree, so including them would inflate the blast
    radius with relationships an attacker cannot actually traverse.
    """
    seen = set()
    manifests = {}
    frontier = [(s, 0) for s in seeds]
    seen.update(seeds)

    while frontier and len(manifests) < max_packages:
        batch = frontier[:]
        frontier = []
        results = queue.Queue()
        work = queue.Queue()
        for item in batch:
            work.put(item)

        def worker():
            while True:
                try:
                    pkg, level = work.get_nowait()
                except queue.Empty:
                    return
                data = fetcher.get_latest(pkg)
                results.put((pkg, level, data))
                work.task_done()

        threads = [threading.Thread(target=worker, daemon=True)
                   for _ in range(min(workers, max(1, len(batch))))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        while not results.empty():
            pkg, level, data = results.get()
            if not data or not isinstance(data, dict):
                continue
            manifests[pkg] = data
            if level >= depth:
                continue
            deps = data.get("dependencies") or {}
            if not isinstance(deps, dict):
                continue
            for dep in deps:
                if dep not in seen and len(seen) < max_packages * 3:
                    seen.add(dep)
                    frontier.append((dep, level + 1))

        if not quiet:
            sys.stderr.write(
                f"\r  crawled {len(manifests)} packages "
                f"({fetcher.hits} cached, {fetcher.misses} fetched, "
                f"{fetcher.errors} failed)   ")
            sys.stderr.flush()

    if not quiet:
        sys.stderr.write("\n")
    return manifests


def package_id(name):
    return f"npm-package-{name}"


def maintainer_id(login):
    return f"npm-maintainer-{login}"


def build_graph(manifests, include_bridges=True):
    """Turn crawled manifests into OpenGraph payloads.

    Returns (core_payload, bridge_payload, maintainers, dependents).

    The bridge payload is kept separate on purpose. Its edges attach to
    GH_User / GH_Repository nodes by property match, and BloodHound emits a
    warning per edge it cannot resolve, marking the whole job "Partial
    Success". Anyone without GitHub data collected would see a wall of
    warnings on an otherwise clean ingest, so the bridges ship as an optional
    second file for people who actually have that subgraph.
    """
    nodes = []
    edges = []
    bridge_edges = []
    maintainers = {}
    dependents = defaultdict(set)

    registry_id = "npm-registry-registry.npmjs.org"
    nodes.append({
        "id": registry_id,
        "kinds": [NODE_REGISTRY],
        "properties": {
            "name": "registry.npmjs.org",
            "displayname": "npm public registry",
            "url": REGISTRY,
            "collected": True,
            "environmentid": registry_id,
        },
    })

    for name, data in sorted(manifests.items()):
        pid = package_id(name)
        owner, repo = parse_github(data.get("repository"))
        deps = data.get("dependencies") or {}
        if not isinstance(deps, dict):
            deps = {}

        props = {
            "name": name,
            "displayname": name,
            "version": clean(data.get("version"), 40),
            "license": clean(data.get("license"), 60),
            "description": clean(data.get("description")),
            "dependency_count": len(deps),
            "environmentid": registry_id,
            "url": f"https://www.npmjs.com/package/{name}",
        }
        if owner and repo:
            props["github_owner"] = owner
            props["github_repo"] = repo
            props["github_full_name"] = f"{owner}/{repo}"

        nodes.append({"id": pid, "kinds": [NODE_PACKAGE], "properties": props})

        edges.append({
            "start": {"match_by": "id", "value": registry_id},
            "end": {"match_by": "id", "value": pid},
            "kind": EDGE_CONTAINS,
        })

        # Maintainers -> package. An npm maintainer can publish any version of
        # any package they are listed on, which is the whole ballgame: the
        # account is the control point, not the code.
        for entry in (data.get("maintainers") or []):
            if not isinstance(entry, dict):
                continue
            login = (entry.get("name") or "").strip()
            if not login:
                continue
            record = maintainers.setdefault(login, {
                "email": clean(entry.get("email"), 120),
                "packages": set(),
            })
            record["packages"].add(name)
            edges.append({
                "start": {"match_by": "id", "value": maintainer_id(login)},
                "end": {"match_by": "id", "value": pid},
                "kind": EDGE_CAN_PUBLISH,
            })

        # dependency -> dependent, i.e. the direction compromise travels.
        for dep in deps:
            if dep in manifests:
                dependents[dep].add(name)
                edges.append({
                    "start": {"match_by": "id", "value": package_id(dep)},
                    "end": {"match_by": "id", "value": pid},
                    "kind": EDGE_DEPENDENCY_OF,
                })

        # Bridge: a GitHub repo that already exists in the graph publishes
        # this package. Ships in the separate bridge file.
        if include_bridges and owner and repo:
            bridge_edges.append({
                "start": {
                    "match_by": "property",
                    "property_matchers": [{
                        "key": "full_name",
                        "operator": "equals",
                        "value": f"{owner}/{repo}",
                    }],
                    "kind": "GH_Repository",
                },
                "end": {"match_by": "id", "value": pid},
                "kind": EDGE_PUBLISHES_TO,
            })

    for login, record in sorted(maintainers.items()):
        mid = maintainer_id(login)
        nodes.append({
            "id": mid,
            "kinds": [NODE_MAINTAINER],
            "properties": {
                "name": login,
                "displayname": login,
                "email": record["email"],
                "package_count": len(record["packages"]),
                "environmentid": registry_id,
                "url": f"https://www.npmjs.com/~{login}",
            },
        })
        if include_bridges:
            # Identity correlation on login, the same heuristic-match pattern
            # SpecterOps uses in their Jamf extension (jamf_MatchedName).
            bridge_edges.append({
                "start": {
                    "match_by": "property",
                    "property_matchers": [{
                        "key": "login",
                        "operator": "equals",
                        "value": login,
                    }],
                    "kind": "GH_User",
                },
                "end": {"match_by": "id", "value": mid},
                "kind": EDGE_SAME_IDENTITY,
                "properties": {"match_basis": "login", "confidence": "heuristic"},
            })

    core = {"metadata": {"source_kind": SOURCE_KIND},
            "graph": {"nodes": nodes, "edges": edges}}

    bridge = None
    if include_bridges and bridge_edges:
        # Nodes stay empty: both endpoints already exist in the graph, the
        # npm side from the core payload and the GitHub side from whichever
        # GitHub collector the user runs.
        bridge = {"metadata": {"source_kind": SOURCE_KIND},
                  "graph": {"nodes": [], "edges": bridge_edges}}

    return core, bridge, maintainers, dependents


def blast_radius(dependents, roots):
    """Transitive downstream closure of a set of packages."""
    seen = set()
    stack = list(roots)
    while stack:
        current = stack.pop()
        for child in dependents.get(current, ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return seen


def main():
    parser = argparse.ArgumentParser(
        description="npmHound - npm supply-chain collector for BloodHound OpenGraph")
    parser.add_argument("--seeds", nargs="+", metavar="PKG",
                        help="packages to crawl from (default: a built-in list)")
    parser.add_argument("--seed-file", metavar="PATH",
                        help="file with one package name per line")
    parser.add_argument("--depth", type=int, default=3,
                        help="dependency levels to follow (default: 3)")
    parser.add_argument("--max-packages", type=int, default=1500,
                        help="stop after this many packages (default: 1500)")
    parser.add_argument("--out", default="npm-opengraph.json",
                        help="output file (default: npm-opengraph.json)")
    parser.add_argument("--bridge-out", default="npm-opengraph-github-bridge.json",
                        help="optional GitHub bridge file "
                             "(default: npm-opengraph-github-bridge.json)")
    parser.add_argument("--cache-dir", default=".npmhound-cache",
                        help="registry response cache (default: .npmhound-cache)")
    parser.add_argument("--no-cache", action="store_true",
                        help="disable the on-disk cache")
    parser.add_argument("--workers", type=int, default=8,
                        help="concurrent registry requests (default: 8)")
    parser.add_argument("--delay", type=float, default=0.05,
                        help="seconds to pause after each request (default: 0.05)")
    parser.add_argument("--no-github-bridge", action="store_true",
                        help="omit edges that link into the GitHub subgraph")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--version", action="version", version=f"npmHound {__version__}")
    args = parser.parse_args()

    seeds = list(DEFAULT_SEEDS)
    if args.seed_file:
        with open(args.seed_file, "r", encoding="utf-8") as fh:
            seeds = [line.strip() for line in fh
                     if line.strip() and not line.startswith("#")]
    if args.seeds:
        seeds = args.seeds
    seeds = list(dict.fromkeys(seeds))

    if not args.quiet:
        print(f"npmHound {__version__}")
        print(f"  seeds: {len(seeds)}  depth: {args.depth}  "
              f"cap: {args.max_packages}")
        print("  source: public npm registry (no authentication)")
        print()

    started = time.time()
    fetcher = Fetcher(
        cache_dir=None if args.no_cache else args.cache_dir,
        delay=args.delay, quiet=args.quiet)
    manifests = crawl(seeds, args.depth, args.max_packages, fetcher,
                      workers=args.workers, quiet=args.quiet)

    if not manifests:
        print("No packages collected. Check your network connection.",
              file=sys.stderr)
        return 1

    payload, bridge, maintainers, dependents = build_graph(
        manifests, include_bridges=not args.no_github_bridge)

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    if bridge:
        with open(args.bridge_out, "w", encoding="utf-8") as fh:
            json.dump(bridge, fh, indent=2)

    nodes = payload["graph"]["nodes"]
    edges = payload["graph"]["edges"]
    elapsed = time.time() - started

    if not args.quiet:
        print()
        print(f"Wrote {args.out}")
        print(f"  {len(nodes)} nodes  /  {len(edges)} edges  "
              f"in {elapsed:.0f}s")
        print(f"  {len(manifests)} packages, {len(maintainers)} maintainers")
        if bridge:
            print()
            print(f"Wrote {args.bridge_out}  (optional)")
            print(f"  {len(bridge['graph']['edges'])} edges into the "
                  "GitHub subgraph")
            print("  Only upload this if you have GitHub data collected via")
            print("  GitHound or openhound-github. Without it every edge logs")
            print("  a warning and the job reports Partial Success.")
        print()

        ranked = []
        for login, record in maintainers.items():
            reach = blast_radius(dependents, record["packages"])
            ranked.append((len(reach), len(record["packages"]), login))
        ranked.sort(reverse=True)

        print("Largest blast radius (packages reachable if the account falls):")
        for reach, owned, login in ranked[:10]:
            print(f"  {reach:5d} downstream   {owned:4d} owned   {login}")
        print()
        print("Next: BloodHound -> Administration -> Data Collection -> "
              "File Ingest -> Upload File(s)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
