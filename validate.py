#!/usr/bin/env python3
"""Validate an npmHound payload against SpecterOps' published OpenGraph schemas."""
import json
import sys
from jsonschema import Draft202012Validator

NODE_SCHEMA = {
    "type": "object",
    "$defs": {
        "property_map": {
            "type": ["object", "null"],
            "additionalProperties": {
                "anyOf": [
                    {"type": "string"}, {"type": "number"}, {"type": "boolean"},
                    {"type": "array", "anyOf": [
                        {"items": {"type": "string"}},
                        {"items": {"type": "number"}},
                        {"items": {"type": "boolean"}}]},
                ]
            },
            "not": {"required": ["objectid"]},
        }
    },
    "properties": {
        "id": {"type": "string"},
        "properties": {"$ref": "#/$defs/property_map"},
        "kinds": {"type": ["array"], "items": {"type": "string"},
                  "minItems": 0, "maxItems": 3},
    },
    "required": ["id", "kinds"],
}

EDGE_SCHEMA = {
    "type": "object",
    "$defs": {
        "property_map": {
            "type": ["object", "null"],
            "additionalProperties": {
                "anyOf": [
                    {"type": "string"}, {"type": "number"}, {"type": "boolean"},
                    {"type": "array", "anyOf": [
                        {"items": {"type": "string"}},
                        {"items": {"type": "number"}},
                        {"items": {"type": "boolean"}}]},
                ]
            },
        },
        "endpoint": {
            "type": "object",
            "properties": {
                "match_by": {"type": "string", "enum": ["id", "name", "property"],
                             "default": "id"},
                "property_matchers": {
                    "type": "array", "minItems": 1,
                    "items": {"type": "object", "properties": {
                        "key": {"type": "string"},
                        "operator": {"type": "string", "enum": ["equals"]},
                        "value": {"type": ["string", "number", "boolean"]},
                    }, "required": ["key", "operator", "value"]},
                },
                "value": {"type": "string"},
                "kind": {"type": "string"},
            },
            "if": {"allOf": [
                {"properties": {"match_by": {"type": "string", "const": "property"}}},
                {"not": {"properties": {"match_by": {"type": "null"}}}},
            ]},
            "then": {"required": ["property_matchers"], "not": {"required": ["value"]}},
            "else": {"required": ["value"], "not": {"required": ["property_matchers"]}},
        },
    },
    "properties": {
        "start": {"$ref": "#/$defs/endpoint"},
        "end": {"$ref": "#/$defs/endpoint"},
        "kind": {"type": "string", "pattern": "^[A-Za-z0-9_]+$"},
        "properties": {"$ref": "#/$defs/property_map"},
    },
    "required": ["start", "end", "kind"],
}

METADATA_SCHEMA = {
    "type": "object",
    "properties": {"source_kind": {"type": ["string", "null"]}},
    "additionalProperties": False,
}

BUILTIN_NODE_KINDS = {
    "ADLocalGroup", "AIACA", "AZApp", "AZAutomationAccount", "AZBase",
    "AZContainerRegistry", "AZDevice", "AZFederatedIdentityCredential",
    "AZFunctionApp", "AZGroup", "AZKeyVault", "AZLogicApp", "AZManagedCluster",
    "AZManagementGroup", "AZResourceGroup", "AZRole", "AZServicePrincipal",
    "AZSubscription", "AZTenant", "AZUser", "AZVM", "AZVMScaleSet", "AZWebApp",
    "Base", "CertTemplate", "Computer", "Container", "Domain", "EnterpriseCA",
    "GPO", "Group", "IssuancePolicy", "Meta", "NTAuthStore", "OU", "RootCA",
    "User",
}

BUILTIN_EDGE_KINDS = {
    "AdminTo", "MemberOf", "Contains", "Owns", "GenericAll", "GenericWrite",
    "WriteDacl", "WriteOwner", "HasSession", "CanRDP", "CanPSRemote",
    "DCSync", "AddMember", "AddSelf", "AllExtendedRights", "SQLAdmin",
    "ExecuteDCOM", "GPLink", "HasSIDHistory", "ForceChangePassword",
    "ReadLAPSPassword", "ReadGMSAPassword", "AllowedToDelegate",
    "AllowedToAct", "AddAllowedToAct", "AddKeyCredentialLink", "Enroll",
    "MemberOfLocalGroup", "LocalToComputer", "SyncedToADUser",
    "SyncedToEntraUser", "DCFor", "PublishedTo", "ManageCA",
    "ManageCertificates", "WriteSPN", "WriteGPLink", "OwnsRaw",
    "WriteOwnerRaw", "ClaimSpecialIdentity", "CoerceToTGT",
    "SameForestTrust", "CrossForestTrust", "HasTrustKeys",
}

POST_PROCESSED = {
    "AdminTo", "AddMember", "DCSync", "CanRDP", "CanPSRemote", "ExecuteDCOM",
    "Owns", "WriteOwner", "GoldenCert", "SyncedToADUser", "SyncedToEntraUser",
    "EnterpriseCAFor", "TrustedForNTAuth", "IssuedSignedBy", "HasTrustKeys",
    "ProtectAdminGroups", "SyncLAPSPassword", "EnrollOnBehalfOf",
    "ExtendedByPolicy", "OwnsLimitedRights", "WriteOwnerLimitedRights",
}


def main(path):
    with open(path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)

    failures = []

    if set(payload.keys()) - {"graph", "metadata"}:
        failures.append(f"unexpected top-level keys: {set(payload.keys())}")
    if "graph" not in payload:
        failures.append("missing top-level 'graph'")
    for key in ("nodes", "edges"):
        if key not in payload.get("graph", {}):
            failures.append(f"missing graph.{key}")

    if "metadata" in payload:
        for err in Draft202012Validator(METADATA_SCHEMA).iter_errors(payload["metadata"]):
            failures.append(f"metadata: {err.message}")

    nodes = payload["graph"]["nodes"]
    edges = payload["graph"]["edges"]

    node_validator = Draft202012Validator(NODE_SCHEMA)
    edge_validator = Draft202012Validator(EDGE_SCHEMA)

    ids = set()
    node_kinds = set()
    for i, node in enumerate(nodes):
        for err in node_validator.iter_errors(node):
            failures.append(f"node[{i}] {node.get('id')}: {err.message}")
        nid = node.get("id", "")
        if ":" in nid:
            failures.append(f"node[{i}]: colon in id {nid!r}")
        if nid in ids:
            failures.append(f"duplicate node id {nid!r}")
        ids.add(nid)
        for kind in node.get("kinds", []):
            node_kinds.add(kind)
            if kind.lower().startswith("tag_"):
                failures.append(f"node[{i}]: reserved tag_ prefix in {kind!r}")
            if kind in BUILTIN_NODE_KINDS:
                failures.append(f"node[{i}]: kind {kind!r} collides with built-in")
        for key in (node.get("properties") or {}):
            if key != key.lower():
                failures.append(f"node[{i}]: property {key!r} is not lowercase")

    # source_kind is appended to every node's kinds at ingest -> must stay <= 3
    if payload.get("metadata", {}).get("source_kind"):
        for i, node in enumerate(nodes):
            if len(node.get("kinds", [])) >= 3:
                failures.append(
                    f"node[{i}]: {len(node['kinds'])} kinds + source_kind exceeds max 3")

    # An edge-only payload (bridge file) attaches to nodes that already live
    # in the graph database, so unresolved ids are expected, not errors.
    edge_only = len(nodes) == 0
    external_ids = 0

    edge_kinds = set()
    for i, edge in enumerate(edges):
        for err in edge_validator.iter_errors(edge):
            failures.append(f"edge[{i}] {edge.get('kind')}: {err.message}")
        kind = edge.get("kind", "")
        edge_kinds.add(kind)
        if kind.lower().startswith("tag"):
            failures.append(f"edge[{i}]: reserved tag prefix in {kind!r}")
        if kind in BUILTIN_EDGE_KINDS:
            failures.append(f"edge[{i}]: kind {kind!r} collides with built-in")
        if kind in POST_PROCESSED:
            failures.append(f"edge[{i}]: kind {kind!r} is post-processed and won't persist")
        for side in ("start", "end"):
            endpoint = edge.get(side, {})
            if endpoint.get("match_by", "id") == "id":
                if endpoint.get("value") not in ids:
                    if edge_only:
                        external_ids += 1
                    else:
                        failures.append(
                            f"edge[{i}] {kind}: {side} id {endpoint.get('value')!r} "
                            "not defined in this payload")

    print(f"file:            {path}")
    print(f"nodes:           {len(nodes)}")
    print(f"edges:           {len(edges)}")
    print(f"node kinds:      {', '.join(sorted(node_kinds))}")
    print(f"edge kinds:      {', '.join(sorted(edge_kinds))}")
    print(f"source_kind:     {payload.get('metadata', {}).get('source_kind')}")
    if edge_only:
        print(f"payload type:    edge-only (bridge)")
        print(f"external ids:    {external_ids} references resolved at ingest")
    print()
    if failures:
        print(f"FAILED - {len(failures)} problem(s):")
        for failure in failures[:40]:
            print(f"  - {failure}")
        return 1
    print("PASSED - conforms to the OpenGraph node, edge and metadata schemas.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "npm-opengraph.json"))
