# npmHound — Nodes and Edges

Reference for every node and edge kind npmHound produces.

Namespace prefix: `npm`
Source kind: `npm`

---

## Nodes

### `npm_Package`

A package published to the npm registry.

**Node ID format:** `npm-package-<name>` (e.g. `npm-package-picomatch`,
`npm-package-@babel/core`)

| Property | Type | Description |
| --- | --- | --- |
| `name` | string | package name |
| `displayname` | string | package name, case preserved |
| `version` | string | latest published version at collection time |
| `license` | string | SPDX license identifier, where declared |
| `description` | string | package description, truncated to 300 chars |
| `dependency_count` | number | count of runtime dependencies |
| `url` | string | npmjs.com page for the package |
| `environmentid` | string | id of the `npm_Registry` node |
| `github_owner` | string | GitHub owner, where `repository.url` is a GitHub URL |
| `github_repo` | string | GitHub repository name |
| `github_full_name` | string | `owner/repo` |

**Notes**

`dependency_count` of `0` is significant, not empty. A zero-dependency package
with many inbound `npm_DependencyOf` edges is a leaf utility carrying outsized
downstream reach — the classic npm supply-chain risk profile.

The `github_*` properties come from the package's self-declared
`repository.url`. A package can claim any repository; treat as an assertion,
not a fact.

---

### `npm_Maintainer`

An npm account with publish rights over one or more packages.

**Node ID format:** `npm-maintainer-<login>`

| Property | Type | Description |
| --- | --- | --- |
| `name` | string | npm login |
| `displayname` | string | npm login, case preserved |
| `email` | string | email listed on the maintainer record |
| `package_count` | number | packages this account maintains, within the collected graph |
| `url` | string | npmjs.com profile |
| `environmentid` | string | id of the `npm_Registry` node |

**Abuse info**

An npm maintainer can publish any version of any package they are listed on.
Compromising the account — phishing, credential stuffing, session theft, or a
compromised developer machine — grants the ability to publish arbitrary code
that flows into every downstream dependent on next install or update.

Reach is not proportional to package count. A maintainer of a single
widely-depended-upon utility can have greater downstream reach than a
maintainer of dozens of leaf packages.

**Remediation info**

Not remediable by a third party — these are accounts on a public registry
owned by their maintainers. For an organisation consuming these packages:

- Pin exact versions and use a lockfile.
- Enable `--ignore-scripts` where feasible; install scripts are the usual
  execution vector.
- Mirror or vendor critical dependencies rather than pulling from the public
  registry at build time.
- Monitor the small set of high-reach maintainers your build actually depends
  on, which is what this graph identifies.

For maintainers: enable 2FA on publish, use granular access tokens with narrow
scope, and prefer trusted publishing over long-lived tokens.

**OPSEC**

Collection is unauthenticated reads against a public CDN-backed registry. It
is indistinguishable from ordinary package metadata traffic and generates no
authentication events. Default settings issue roughly 850 requests over about
a minute.

---

### `npm_Registry`

The registry itself, as a single root node. Serves as the environment node so
every package has an `environmentid`.

**Node ID:** `npm-registry-registry.npmjs.org`

| Property | Type | Description |
| --- | --- | --- |
| `name` | string | `registry.npmjs.org` |
| `displayname` | string | `npm public registry` |
| `url` | string | `https://registry.npmjs.org` |
| `collected` | boolean | `true` |
| `environmentid` | string | its own id |

---

## Edges

### `npm_CanPublishTo`

`npm_Maintainer` → `npm_Package`

The account is listed as a maintainer of the package and can publish any
version of it.

**Traversable:** yes — this is the privilege relationship the graph exists to
model.

**Abuse info**

Publishing a malicious version distributes code to every consumer who installs
or updates within the version range they have specified. `postinstall` scripts
execute at install time, on developer machines and CI runners alike.

**Remediation info**

Consumers: lockfiles, exact version pinning, `--ignore-scripts`, and vendoring
for critical dependencies. Maintainers: 2FA on publish, scoped tokens, trusted
publishing.

---

### `npm_DependencyOf`

`npm_Package` → `npm_Package`

The start package is a runtime dependency of the end package.

**Direction is deliberate:** dependency → dependent, which is the direction
compromise travels. If A is a dependency of B, whoever controls A can reach B.

**Traversable:** yes.

**Notes**

Only runtime `dependencies` are represented. `devDependencies` are excluded
because they never reach a consumer's install tree, and including them would
inflate the blast radius with paths an attacker cannot traverse.

Only the latest published version of each package is read, so dependency
relationships present in older versions still installed in the wild are not
represented.

---

### `npm_Contains`

`npm_Registry` → `npm_Package`

Structural containment. Every collected package belongs to the registry node.

**Traversable:** no. This is organisational, not an access path.

---

### `npm_SameIdentityAs` *(bridge)*

`GH_User` → `npm_Maintainer`

Correlates a GitHub user with an npm maintainer of the same login.

**Resolution:** property match on `GH_User.login`. Resolves only if GitHub data
has been collected into the same graph via GitHound or openhound-github.

| Property | Type | Description |
| --- | --- | --- |
| `match_basis` | string | `login` |
| `confidence` | string | `heuristic` |

**⚠️ Heuristic, and unverified**

npm and GitHub logins frequently match, but nothing enforces it. Two different
people can hold the same handle on the two platforms. The uncertainty is
carried in the edge properties rather than hidden.

This edge has not been observed resolving end-to-end. See the README.

The pattern follows SpecterOps' Jamf extension, which uses
`jamf_MatchedName` and `jamf_MatchedEmail` for the same purpose.

---

### `npm_PublishesTo` *(bridge)*

`GH_Repository` → `npm_Package`

The GitHub repository declared as the package's source publishes that package.

**Resolution:** property match on `GH_Repository.full_name`, taken from the
package's `repository.url`.

**⚠️ Unverified.** See the README.

**Abuse info**

Where it resolves, this connects repository write access to package publish
consequences: someone able to push to the repository or trigger its release
workflow may be able to influence what gets published.

**Notes**

Monorepos produce many-to-one relationships — every `@babel/*` package
declares `babel/babel`. `repository.url` is self-declared and unverified by
npm.

---

## Diagram

```mermaid
flowchart LR
    GH_User[GH_User]
    GH_Repository[GH_Repository]
    npm_Maintainer[npm_Maintainer]
    npm_Package[npm_Package]
    npm_Downstream[npm_Package<br/>downstream]
    npm_Registry[npm_Registry]

    GH_User -.->|npm_SameIdentityAs| npm_Maintainer
    GH_Repository -.->|npm_PublishesTo| npm_Package
    npm_Maintainer -->|npm_CanPublishTo| npm_Package
    npm_Package -->|npm_DependencyOf| npm_Downstream
    npm_Registry -.->|npm_Contains| npm_Package
```

Solid edges are traversable access paths. Dashed edges are structural or
unverified bridges.

---

## References

- [BloodHound OpenGraph documentation](https://bloodhound.specterops.io/opengraph/overview)
- [OpenGraph best practices](https://bloodhound.specterops.io/opengraph/developer/best-practices)
- [GitHub OpenGraph extension](https://bloodhound.specterops.io/opengraph/extensions/github/overview)
- [npm registry API](https://github.com/npm/registry/blob/main/docs/REGISTRY-API.md)
