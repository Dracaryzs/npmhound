# npmHound

A BloodHound OpenGraph collector for the **npm supply chain**.

npmHound maps npm maintainers, the packages they can publish to, and the
packages that depend on those — so you can pathfind a maintainer-account
compromise through its full downstream blast radius.

All data comes from the public npm registry. **No account, no token, no
authentication of any kind.**

```
npm_Maintainer ──npm_CanPublishTo──> npm_Package ──npm_DependencyOf──> downstream packages
```

---

## Why

An npm maintainer can publish any version of any package they are listed on.
The account is the control point, not the code. That is the mechanism behind
every significant npm supply-chain incident, and it is exactly the kind of
relationship BloodHound is built to traverse.

The interesting finding is not at the top of the dependency tree. It is at the
bottom — small, single-maintainer utility packages that everything above them
quietly depends on.

---

## Requirements

| | |
| --- | --- |
| **OS** | macOS, Linux or Windows |
| **Software** | Python 3.8+ — **no third-party packages** |
| **Resources** | Negligible. Default run uses well under 200 MB RAM and completes in about a minute |
| **Network** | Outbound HTTPS to `registry.npmjs.org` |
| **Permissions** | None. All data is public and unauthenticated |
| **BloodHound** | CE v8.0.0+ or Enterprise. Verified against **CE v9.6.0** |

> **A note on the graph database.** SpecterOps documents PostgreSQL as the
> requirement for full OpenGraph support, with functional and performance
> limits on Neo4j. npmHound was developed and verified on a Neo4j-backed CE
> instance at default scale (~1,400 nodes) without issue. At substantially
> larger scale, migrate to PostgreSQL first.

---

## Install

There is nothing to install.

```bash
git clone https://github.com/<your-username>/npmhound.git
cd npmhound
python3 npmhound.py
```

---

## Usage

### 1. Register the icons *before* your first ingest

This ordering matters — see [Known issues](#known-issues).

Open BloodHound → **API Explorer** → **Custom Node Management** →
`POST /api/v2/custom-nodes` → **Try it out**, paste the contents of
[`npm-customnodes.json`](npm-customnodes.json), and **Execute**. A `201`
confirms success.

The API Explorer is authenticated by your browser session, so no token is
needed. If you prefer a script:

```bash
python3 upload_icons.py --token "<JWT>"
```

### 2. Collect

```bash
python3 npmhound.py
```

Writes two files:

| File | Upload it? |
| --- | --- |
| `npm-opengraph.json` | **Yes.** The core graph. |
| `npm-opengraph-github-bridge.json` | Only if you have GitHub data collected via GitHound or openhound-github. |

### 3. Ingest

BloodHound → **Administration** → **Data Collection** → **File Ingest** →
**Upload File(s)** → select `npm-opengraph.json`.

### 4. Explore

Import the starter queries via **Explore → Cypher → Import**, selecting the
files in [`queries/import/`](queries/import/). You can drag all six in at once.

> BloodHound's import expects **one query object per file** — an array of
> queries in a single file is rejected with
> `cannot unmarshal array into Go value of type v2.TransferableSavedQuery`.
> The same queries are also provided as `.yml` in [`queries/`](queries/),
> following the [BloodHound Query Library](https://github.com/SpecterOps/BloodHoundQueryLibrary)
> structure.

Or run one directly:

```cypher
MATCH p = (m:npm_Maintainer)-[:npm_CanPublishTo]->(:npm_Package)
          -[:npm_DependencyOf*1..3]->(:npm_Package)
WHERE m.displayname = "mrmlnc"
RETURN p
LIMIT 200
```

> OpenGraph custom nodes are Cypher-only. The Pathfinding UI (search bar →
> shortest path) does not work with custom node kinds — use the Cypher tab.

---

## Command line options

| Option | Default | Description |
| --- | --- | --- |
| `--seeds PKG [PKG …]` | built-in list of 39 | packages to crawl from |
| `--seed-file PATH` | — | file with one package name per line |
| `--depth N` | `3` | dependency levels to follow |
| `--max-packages N` | `1500` | stop after this many packages |
| `--out PATH` | `npm-opengraph.json` | core output file |
| `--bridge-out PATH` | `npm-opengraph-github-bridge.json` | optional bridge file |
| `--cache-dir PATH` | `.npmhound-cache` | on-disk registry cache |
| `--no-cache` | off | disable caching |
| `--workers N` | `8` | concurrent registry requests |
| `--delay SECONDS` | `0.05` | pause after each request |
| `--no-github-bridge` | off | skip the bridge file entirely |
| `--quiet` | off | suppress progress output |
| `--version` | | print version and exit |

### Examples

```bash
# Defaults — about a minute, ~835 packages
python3 npmhound.py

# Focus on one ecosystem
python3 npmhound.py --seeds express koa fastify --depth 4

# Larger crawl, gentler on the registry
python3 npmhound.py --max-packages 5000 --workers 4 --delay 0.2

# Your own seed list
python3 npmhound.py --seed-file my-packages.txt

# Core graph only, no bridge file
python3 npmhound.py --no-github-bridge
```

Re-runs hit the on-disk cache and complete almost instantly. Delete
`.npmhound-cache/` to force a fresh collection.

---

## How it works

**One request per package.** npmHound calls
`https://registry.npmjs.org/<pkg>/latest`, which returns a single small
manifest carrying `dependencies`, `maintainers` and `repository` together. The
full packument at `registry.npmjs.org/<pkg>` runs to megabytes of historical
version metadata for popular packages — far heavier than necessary.

**Runtime dependencies only.** `devDependencies` never reach a consumer's
install tree, so including them would inflate the blast radius with paths an
attacker cannot traverse.

**Crawl down, then invert.** npm exposes no public reverse-dependents endpoint,
so you cannot ask "what depends on picomatch". npmHound crawls *down* from a
seed set of widely-deployed packages and inverts the resulting edges. The
concentration at the leaves falls out of that inversion.

**Polite by default.** On-disk caching, limited concurrency, and exponential
backoff on 429 and 5xx responses.

---

## Graph model

Full documentation: [`docs/nodes-and-edges.md`](docs/nodes-and-edges.md)

### Nodes

| Kind | Description |
| --- | --- |
| `npm_Package` | a published package |
| `npm_Maintainer` | an npm account with publish rights |
| `npm_Registry` | the registry, as a single root node |

### Edges

| Kind | Direction | Description |
| --- | --- | --- |
| `npm_CanPublishTo` | Maintainer → Package | account can publish any version |
| `npm_DependencyOf` | Package → Package | dependency → dependent |
| `npm_Contains` | Registry → Package | containment |
| `npm_SameIdentityAs` | GH_User → Maintainer | identity correlation *(bridge)* |
| `npm_PublishesTo` | GH_Repository → Package | source repo publishes package *(bridge)* |

`npm_DependencyOf` runs from the dependency to the dependent — the direction
compromise travels.

---

## Bridging into the GitHub subgraph

npmHound is designed not to be an island. Two edge kinds resolve against
SpecterOps' [GitHub OpenGraph extension](https://bloodhound.specterops.io/opengraph/extensions/github/overview)
using property matching:

- `npm_SameIdentityAs` matches `GH_User` on `login`
- `npm_PublishesTo` matches `GH_Repository` on `full_name`

Producing the chain:

```
GH_User → npm_Maintainer → npm_Package → downstream packages
```

The identity edge is a **heuristic** — npm and GitHub logins often match but
nothing guarantees it — and ships with `match_basis` and
`confidence: "heuristic"` properties so the uncertainty travels with the data.

> **⚠️ Untested.** These edges have not been verified resolving end-to-end. On
> an instance with no GitHub data the property matchers find nothing, and a
> synthetic fixture with matching `login` and `full_name` values did not
> produce edges either. The bridge is written to the documented
> property-matching contract but should be treated as unverified until someone
> runs it alongside GitHound. Reports welcome.

---

## Known issues

### Icon registration fails after ingest

Ingesting data **auto-registers a custom-node record for every new kind**, with
a Font Awesome icon literally named `question`. The `(?)` on your nodes is a
registered icon, not a missing one.

So the documented `POST /api/v2/custom-nodes` returns `409 Conflict: duplicate
kind name` if you have already ingested. Deleting your data does **not**
unregister the kinds — they persist.

Once a kind exists, `PUT` is the only route, and the path parameter is the
**kind name**, not the numeric record id:

```
PUT /api/v2/custom-nodes/npm_Package
{"config": {"icon": {"type": "font-awesome", "name": "box", "color": "#CB3837"}}}
```

Note that a collection-level `{"custom_types": {…}}` body sent to `PUT` returns
`400 invalid icon type` even when it plainly contains `"type":
"font-awesome"` — the parser is looking for `config`.

Hard refresh the browser afterwards; the frontend caches icon config.

### source_kind becomes a node kind

`metadata.source_kind` is registered as a node kind and appended to every
node's `kinds` array at ingest. Harmless — the *first* kind drives the icon —
but it appears in your custom-nodes list and counts against the three-kind
limit.

### Aggregation queries

BloodHound uses CySQL, a translated subset of openCypher. Aggregation must pass
through a `WITH` clause, and scalar or tabular results did not render in the
Explore view during development. The bundled queries are all path-shaped for
this reason.

---

## Limitations

- **Sample-scoped.** A default run covers ~835 packages out of millions.
  Downstream counts are relative to the crawled graph, not to npm as a whole.
- **Latest version only.** Dependency relationships in older versions still
  installed in the wild are not represented.
- **No usage weighting.** Every downstream package counts equally.
- **`repository.url` is self-declared.** A package can claim any repo; the
  `npm_PublishesTo` bridge inherits that trust.

---

## Files

| File | Purpose |
| --- | --- |
| `npmhound.py` | the collector |
| `npm-customnodes.json` | custom node icon definitions |
| `upload_icons.py` | optional icon uploader |
| `validate.py` | validates payloads against the published OpenGraph schemas |
| `queries/` | Cypher starter pack (`.yml`, library format) |
| `queries/import/` | same queries as `.json`, for direct UI import |
| `docs/nodes-and-edges.md` | node and edge reference |

---

## Acknowledgements

Built on [BloodHound OpenGraph](https://bloodhound.specterops.io/opengraph/overview)
by [SpecterOps](https://specterops.io). The heuristic identity-matching pattern
follows the precedent set by their Jamf extension (`jamf_MatchedName`).

## License

MIT
