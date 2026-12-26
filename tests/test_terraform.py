"""Tests for the Terraform/HCL extractor (graphify/extract.py, issue #187)."""
from __future__ import annotations

from pathlib import Path

from graphify.build import build_from_json
from graphify.extract import extract_terraform


def _write(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


def _labels(r) -> list[str]:
    return [n["label"] for n in r["nodes"]]


def _rel_pairs(r, relation: str) -> set[tuple[str, str]]:
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    return {
        (lab.get(e["source"], e["source"]), lab.get(e["target"], e["target"]))
        for e in r["edges"]
        if e["relation"] == relation
    }


SAMPLE = """\
# leading comment so the body is not children[0]
terraform {
  required_providers { azurerm = { source = "hashicorp/azurerm" } }
}

variable "region" { default = "us-east-1" }

provider "aws" { region = var.region }

data "aws_ami" "ubuntu" { most_recent = true }

resource "aws_instance" "web" {
  ami       = data.aws_ami.ubuntu.id
  subnet_id = var.region
  depends_on = [aws_security_group.sg]
}

resource "aws_security_group" "sg" { name = "sg" }

module "vpc" {
  source = "./modules/vpc"
  cidr   = local.cidr
}

locals { cidr = "10.0.0.0/16" }

output "ip" { value = aws_instance.web.private_ip }
"""


def test_no_error_and_all_block_types_become_nodes(tmp_path):
    r = extract_terraform(_write(tmp_path, "main.tf", SAMPLE))
    assert r.get("error") is None
    labels = set(_labels(r))
    # one node per block type (the terraform{} settings block is intentionally skipped)
    for expected in (
        "var.region",
        "provider.aws",
        "data.aws_ami.ubuntu",
        "aws_instance.web",
        "aws_security_group.sg",
        "module.vpc",
        "local.cidr",
        "output.ip",
    ):
        assert expected in labels, f"missing node {expected!r}"


def test_reference_edges(tmp_path):
    r = extract_terraform(_write(tmp_path, "main.tf", SAMPLE))
    refs = _rel_pairs(r, "references")
    assert ("provider.aws", "var.region") in refs
    assert ("aws_instance.web", "data.aws_ami.ubuntu") in refs
    assert ("aws_instance.web", "var.region") in refs
    assert ("module.vpc", "local.cidr") in refs
    assert ("output.ip", "aws_instance.web") in refs


def test_depends_on_edge(tmp_path):
    r = extract_terraform(_write(tmp_path, "main.tf", SAMPLE))
    assert ("aws_instance.web", "aws_security_group.sg") in _rel_pairs(r, "depends_on")


def test_file_contains_blocks(tmp_path):
    r = extract_terraform(_write(tmp_path, "main.tf", SAMPLE))
    contains = _rel_pairs(r, "contains")
    assert ("main.tf", "aws_instance.web") in contains
    assert ("main.tf", "var.region") in contains


def test_meta_heads_not_emitted(tmp_path):
    # count.index / each.key / self.* / path.module are builtins, not references.
    body = """\
resource "aws_instance" "web" {
  count = 2
  name  = "web-${count.index}"
  tags  = each.value
  dir   = path.module
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    targets = {t for _, t in _rel_pairs(r, "references")}
    assert not any(t.startswith(("count", "each", "path")) for t in targets)


def test_cross_file_references_resolve_after_merge(tmp_path):
    # A resource defined in one file is referenced from another in the same
    # directory; directory-scoped IDs must let the edge resolve at build time.
    defn = """\
resource "azurerm_resource_group" "main" { name = "rg" }
"""
    user = """\
resource "azurerm_network_interface" "nic" {
  resource_group_name = azurerm_resource_group.main.name
}
"""
    r_defn = extract_terraform(_write(tmp_path, "main.tf", defn))
    r_user = extract_terraform(_write(tmp_path, "nic.tf", user))

    # The cross-file edge target id equals the definition's node id.
    rg_id = next(n["id"] for n in r_defn["nodes"] if n["label"] == "azurerm_resource_group.main")
    nic_ref_targets = {e["target"] for e in r_user["edges"] if e["relation"] == "references"}
    assert rg_id in nic_ref_targets

    # And it survives a real merge: the edge is present (not dropped as dangling).
    G = build_from_json(
        {
            "nodes": r_defn["nodes"] + r_user["nodes"],
            "edges": r_defn["edges"] + r_user["edges"],
        }
    )
    nic_id = next(n["id"] for n in r_user["nodes"] if n["label"] == "azurerm_network_interface.nic")
    assert G.has_edge(nic_id, rg_id)


def test_empty_and_commentonly_files_are_safe(tmp_path):
    assert extract_terraform(_write(tmp_path, "a.tf", "")).get("error") is None
    r = extract_terraform(_write(tmp_path, "b.tf", "# just a comment\n"))
    # only the file node, no crash
    assert len(r["nodes"]) == 1


def test_tfvars_key_value_is_safe(tmp_path):
    # .tfvars files contain only key=value assignments (no block structure),
    # so extract_terraform produces zero block nodes — only the file node.
    # This is the documented intended behaviour for .tfvars.
    r = extract_terraform(_write(tmp_path, "terraform.tfvars", 'region = "us-east-1"\nenv = "prod"\n'))
    assert r.get("error") is None
    assert len(r["nodes"]) == 1  # only the file node, no variable nodes


def test_terraform_attributes_primitive_literals(tmp_path):
    body = """\
resource "aws_s3_bucket" "example" {
  bucket        = "my-test-bucket"
  force_destroy = true
  versioning    = false
  max_size      = 42
  ratio         = 3.14
  logging       = null
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    node = next(n for n in r["nodes"] if n["label"] == "aws_s3_bucket.example")
    attrs = node.get("attributes")
    assert attrs is not None
    assert attrs["bucket"] == "my-test-bucket"
    assert attrs["force_destroy"] is True
    assert attrs["versioning"] is False
    assert attrs["max_size"] == 42
    assert attrs["ratio"] == 3.14
    assert attrs["logging"] is None


def test_terraform_attributes_collections(tmp_path):
    body = """\
resource "aws_security_group" "sg" {
  name          = "sg"
  tags          = { Environment = "production", ManagedBy = "terraform" }
  ingress_cidrs = ["10.0.0.0/16", "192.168.1.0/24"]
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    node = next(n for n in r["nodes"] if n["label"] == "aws_security_group.sg")
    attrs = node.get("attributes")
    assert attrs is not None
    assert attrs["name"] == "sg"
    assert attrs["tags"] == {"Environment": "production", "ManagedBy": "terraform"}
    assert attrs["ingress_cidrs"] == ["10.0.0.0/16", "192.168.1.0/24"]


def test_terraform_attributes_expressions_and_references(tmp_path):
    body = """\
variable "bucket_name" { default = "my-bucket" }
data "aws_ami" "ubuntu" { most_recent = true }

resource "aws_s3_bucket" "example" {
  bucket = var.bucket_name
  ami    = data.aws_ami.ubuntu.id
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    bucket_node = next(n for n in r["nodes"] if n["label"] == "aws_s3_bucket.example")
    attrs = bucket_node.get("attributes")
    assert attrs is not None
    assert attrs["bucket"] == "var.bucket_name"
    assert attrs["ami"] == "data.aws_ami.ubuntu.id"

    # Verify existing reference edges remain intact
    refs = _rel_pairs(r, "references")
    assert ("aws_s3_bucket.example", "var.bucket_name") in refs
    assert ("aws_s3_bucket.example", "data.aws_ami.ubuntu") in refs


def test_terraform_multiple_attributes_and_nested_block_isolation(tmp_path):
    body = """\
resource "aws_instance" "web" {
  ami           = "ami-12345"
  instance_type = "t3.micro"
  lifecycle {
    prevent_destroy = true
  }
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    node = next(n for n in r["nodes"] if n["label"] == "aws_instance.web")
    attrs = node.get("attributes")
    assert attrs is not None
    assert attrs["ami"] == "ami-12345"
    assert attrs["instance_type"] == "t3.micro"
    # Ownership rule: only direct attributes of the block are captured.
    # Nested blocks (e.g. lifecycle) must NOT be flattened into parent attributes.
    assert "prevent_destroy" not in attrs
    assert "lifecycle" not in attrs


def test_terraform_attributes_query_and_search_discovery(tmp_path):
    from graphify.serve import _query_graph_text

    body = """\
resource "aws_s3_bucket" "prod" {
  bucket         = "company-prod-assets"
  force_destroy  = true
  engine_version = "15.4"
}

resource "aws_s3_bucket" "backup" {
  bucket         = "company-backup-assets"
  force_destroy  = false
  engine_version = "14.2"
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    G = build_from_json(r)

    # 1. Attribute name contributes to searchability
    res_key = _query_graph_text(G, "force_destroy", depth=1)
    assert "aws_s3_bucket.prod" in res_key
    assert "aws_s3_bucket.backup" in res_key

    # 2. Attribute literal value contributes to retrieval
    res_val = _query_graph_text(G, "company-prod-assets", depth=1)
    assert "aws_s3_bucket.prod" in res_val

    # 3. Attribute name contributes to searchability
    res_engine = _query_graph_text(G, "engine_version", depth=1)
    assert "aws_s3_bucket.prod" in res_engine

    # 4. Verified node retrieval and serialized attribute map content
    prod_node = next(n for n in r["nodes"] if n["label"] == "aws_s3_bucket.prod")
    assert prod_node["attributes"]["force_destroy"] is True
    assert prod_node["attributes"]["engine_version"] == "15.4"


def test_terraform_attributes_context_rendering(tmp_path):
    from graphify.serve import _subgraph_to_text

    body = """\
resource "aws_s3_bucket" "example" {
  bucket        = "var.bucket_name"
  force_destroy = true
  tags = {
    Environment = "production"
  }
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    G = build_from_json(r)
    node_id = next(n["id"] for n in r["nodes"] if n["label"] == "aws_s3_bucket.example")

    rendered = _subgraph_to_text(G, {node_id}, set(), token_budget=2000)
    assert "attrs={" in rendered
    assert 'bucket="var.bucket_name"' in rendered
    assert "force_destroy=true" in rendered
    assert '"Environment": "production"' in rendered


def test_terraform_attributes_round_trip_serialization(tmp_path):
    from graphify.export import to_json
    from graphify.serve import _load_graph

    body = """\
resource "aws_s3_bucket" "example" {
  bucket        = "my-bucket"
  force_destroy = true
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    G = build_from_json(r)
    out_file = tmp_path / "graph.json"
    to_json(G, {}, str(out_file), force=True)
    loaded_G = _load_graph(str(out_file))
    node_id = next(n["id"] for n in r["nodes"] if n["label"] == "aws_s3_bucket.example")
    assert loaded_G.nodes[node_id].get("attributes") == {"bucket": "my-bucket", "force_destroy": True}


def test_terraform_sensitive_attribute_values_are_redacted(tmp_path):
    """Attribute values are persisted to graph.json and surfaced to the model,
    so a hardcoded credential must not leak: the VALUE of a secret-named key is
    redacted while the key stays visible, and non-secret keys are untouched
    (#3644 security follow-up). Redaction recurses into map values too."""
    body = """\
resource "aws_db_instance" "main" {
  identifier    = "prod-db"
  instance_class = "db.t3.medium"
  password      = "hunter2-super-secret"
  db_password   = "another-secret"
  aws_secret_access_key = "AKIAWHATEVER"
  tags = {
    Name         = "prod"
    client_secret = "leaky"
  }
}
"""
    r = extract_terraform(_write(tmp_path, "db.tf", body))
    node = next(n for n in r["nodes"] if n["label"] == "aws_db_instance.main")
    attrs = node["attributes"]
    # non-secret keys pass through unchanged
    assert attrs["identifier"] == "prod-db"
    assert attrs["instance_class"] == "db.t3.medium"
    # secret-named keys keep their key but redact the value
    assert attrs["password"] == "[redacted]"
    assert attrs["db_password"] == "[redacted]"
    assert attrs["aws_secret_access_key"] == "[redacted]"
    # nested map: the secret is redacted, the ordinary key is not
    assert attrs["tags"]["Name"] == "prod"
    assert attrs["tags"]["client_secret"] == "[redacted]"
    # the literal secret must appear nowhere in the serialized node
    import json as _json
    assert "hunter2-super-secret" not in _json.dumps(node)
    assert "AKIAWHATEVER" not in _json.dumps(node)
    assert "leaky" not in _json.dumps(node)


def test_terraform_redact_value_recurses_into_lists():
    """A secret nested inside a list — a list of objects, or a nested list — must
    be redacted, matching the map case. HCL routinely nests objects in tuples
    (`list(object(...))`, dynamic blocks), and recursing into dicts but not lists
    left those values leaking (#3644 follow-up)."""
    from graphify.extractors.terraform import _redact_value

    # list of objects: the secret-named inner key is redacted, ordinary key kept
    assert _redact_value("connections", [{"host": "db", "password": "x"}]) == [
        {"host": "db", "password": "[redacted]"}
    ]
    # nested list -> list -> object
    assert _redact_value("stages", [[{"api_key": "sk-1"}]]) == [[{"api_key": "[redacted]"}]]
    # a sensitive KEY still redacts the whole list value
    assert _redact_value("passwords", ["a", "b"]) == "[redacted]"
    # a non-secret list of scalars is left intact
    assert _redact_value("ports", [80, 443]) == [80, 443]


def test_terraform_secret_in_list_of_objects_is_redacted(tmp_path):
    """End-to-end: a `password` inside a tuple-of-objects attribute must not reach
    the graph verbatim, exactly as it wouldn't inside a map (#3644 follow-up)."""
    body = """\
resource "aws_x" "y" {
  name = "app"
  connections = [
    { host = "db1", password = "leaky-in-list" },
    { host = "db2", token = "tok-in-list" },
  ]
}
"""
    r = extract_terraform(_write(tmp_path, "conns.tf", body))
    node = next(n for n in r["nodes"] if n["label"] == "aws_x.y")
    conns = node["attributes"]["connections"]
    assert conns[0]["host"] == "db1" and conns[0]["password"] == "[redacted]"
    assert conns[1]["host"] == "db2" and conns[1]["token"] == "[redacted]"
    import json as _json
    assert "leaky-in-list" not in _json.dumps(node)
    assert "tok-in-list" not in _json.dumps(node)


def test_terraform_secret_named_variable_default_and_output_value_are_redacted(tmp_path):
    """A `variable`/`output` block names its secret in the block LABEL, not in an
    attribute key: `variable "db_password" { default = "..." }` stores the
    credential under the generic key `default`, and `output "admin_token"` under
    `value`. Key-name matching alone never sees the secret signal, so the
    hardcoded default reached graph.json verbatim. Terraform's own
    `sensitive = true` marker must be honoured the same way."""
    body = """\
variable "db_password" {
  type    = string
  default = "hunter2-default"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "signing_material" {
  type      = string
  sensitive = true
  default   = "marked-sensitive"
}

output "admin_token" {
  value = "tok-in-output"
}

output "bucket_name" {
  value = "my-bucket"
}
"""
    r = extract_terraform(_write(tmp_path, "vars.tf", body))
    by_label = {n["label"]: n for n in r["nodes"]}
    # secret-named blocks: the literal is redacted, the type stays visible
    assert by_label["var.db_password"]["attributes"]["default"] == "[redacted]"
    assert by_label["var.db_password"]["attributes"]["type"] == "string"
    assert by_label["output.admin_token"]["attributes"]["value"] == "[redacted]"
    # Terraform's explicit `sensitive = true` marker is honoured
    assert by_label["var.signing_material"]["attributes"]["default"] == "[redacted]"
    # ordinary variables/outputs are untouched
    assert by_label["var.region"]["attributes"]["default"] == "us-east-1"
    assert by_label["output.bucket_name"]["attributes"]["value"] == "my-bucket"
    import json as _json
    dumped = _json.dumps(r["nodes"])
    for secret in ("hunter2-default", "tok-in-output", "marked-sensitive"):
        assert secret not in dumped


def test_terraform_name_value_pair_secret_is_redacted(tmp_path):
    """The name/value-pair idiom (ECS `environment` / `secrets`, any
    `[{ name, value }]` list) names the secret in the `name` LITERAL, while the
    credential sits under the generic key `value`. Key-name matching never sees
    that signal, so `{ name = "DB_PASSWORD", value = "hunter2" }` reached
    graph.json verbatim (#3787). Ordinary name/value config stays intact."""
    body = """\
resource "aws_ecs_task_definition" "app" {
  family = "app"
  environment = [
    { name = "DB_PASSWORD", value = "hunter2" },
    { name = "LOG_LEVEL", value = "debug" },
  ]
  env_refs = [{ name = "API_KEY", valueFrom = "arn:aws:ssm:us-east-1:1:parameter/api" }]
  single = { name = "client_secret", value = "in-a-map" }
}
"""
    r = extract_terraform(_write(tmp_path, "ecs.tf", body))
    node = next(n for n in r["nodes"] if n["label"] == "aws_ecs_task_definition.app")
    attrs = node["attributes"]
    assert attrs["environment"][0] == {"name": "DB_PASSWORD", "value": "[redacted]"}
    assert attrs["environment"][1] == {"name": "LOG_LEVEL", "value": "debug"}
    assert attrs["env_refs"][0] == {"name": "API_KEY", "valueFrom": "[redacted]"}
    assert attrs["single"] == {"name": "client_secret", "value": "[redacted]"}
    import json as _json
    dumped = _json.dumps(node)
    for secret in ("hunter2", "in-a-map", "parameter/api"):
        assert secret not in dumped


def test_aliased_providers_of_the_same_type_get_distinct_nodes(tmp_path):
    """Two `provider "aws" {...}` blocks distinguished only by `alias` must not
    collapse onto one node: before, the second block's own attributes
    silently overwrote the first's, and the SAME id with no alias could never
    tell the two configurations apart."""
    body = """\
provider "aws" {
  alias  = "west"
  region = "us-west-1"
}

provider "aws" {
  alias  = "east"
  region = "us-east-1"
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    by_label = {n["label"]: n for n in r["nodes"]}
    assert "provider.aws.west" in by_label
    assert "provider.aws.east" in by_label
    assert by_label["provider.aws.west"]["attributes"]["region"] == "us-west-1"
    assert by_label["provider.aws.east"]["attributes"]["region"] == "us-east-1"


def test_unaliased_provider_keeps_its_plain_id(tmp_path):
    """The common case, a single provider block for a type with no `alias`,
    must be unaffected: same id, same reference behaviour as before."""
    body = 'variable "region" { default = "us-east-1" }\nprovider "aws" { region = var.region }\n'
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    labels = set(_labels(r))
    assert "provider.aws" in labels
    assert "provider.aws.None" not in labels
    assert ("provider.aws", "var.region") in _rel_pairs(r, "references")


def test_provider_reference_resolves_to_its_aliased_block(tmp_path):
    """`provider = aws.west` inside a resource names the ALIASED provider
    block, not a resource/data node that happens to share that shape; before,
    this produced a dangling edge to a node that was never minted."""
    body = """\
provider "aws" {
  alias  = "west"
  region = "us-west-1"
}

resource "aws_instance" "web" {
  provider = aws.west
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    refs = _rel_pairs(r, "references")
    assert ("aws_instance.web", "provider.aws.west") in refs
    # the target must be a real node, not a dangling id with no matching node
    ids = {n["id"] for n in r["nodes"]}
    targets = {e["target"] for e in r["edges"] if e["relation"] == "references"}
    assert targets <= ids


def test_bare_provider_reference_resolves_to_the_unaliased_block(tmp_path):
    """`provider = aws` with no alias must resolve to the plain `provider.aws`
    node, the same one the block itself minted."""
    body = """\
provider "aws" { region = "us-east-1" }

resource "aws_instance" "web" {
  provider = aws
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    assert ("aws_instance.web", "provider.aws") in _rel_pairs(r, "references")


def test_a_local_named_provider_is_not_misread_as_a_provider_reference(tmp_path):
    """A local variable that happens to be NAMED `provider` is a local
    definition, not a provider assignment; its own value must resolve through
    the normal reference rules, not the provider-alias address space."""
    body = """\
locals {
  provider = data.aws_caller_identity.current.account_id
}

data "aws_caller_identity" "current" {}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    refs = _rel_pairs(r, "references")
    assert ("local.provider", "data.aws_caller_identity.current") in refs


READS_SAMPLE = """\
variable "environment" {
  type = string
}

module "network" {
  source = "./modules/network"
  name   = var.environment
}

resource "random_pet" "server" {
  prefix = var.environment
}

locals {
  subnet = module.network.subnet_id
}

resource "terraform_data" "server" {
  input            = module.network.subnet_id
  triggers_replace = random_pet.server.id

  provisioner "local-exec" {
    command = "echo ${random_pet.server.id}"
  }
}

output "server_name" {
  value = random_pet.server.id
}
"""


def _reads(r, source: str, target: str):
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    matches = [
        e for e in r["edges"]
        if e["relation"] == "references"
        and lab.get(e["source"]) == source and lab.get(e["target"]) == target
    ]
    assert len(matches) == 1, matches
    return matches[0].get("reads")


def test_reference_edge_names_the_argument_and_the_attribute_read(tmp_path):
    """#6265: a `references` edge says which argument holds the reference and
    which attribute of the target it reads, so "who reads output subnet_id of
    module.network" can be answered from the graph."""
    r = extract_terraform(_write(tmp_path, "main.tf", READS_SAMPLE))
    assert _reads(r, "terraform_data.server", "module.network") == [
        {"argument": "input", "attribute": "subnet_id", "source_location": "L19"},
    ]
    assert _reads(r, "module.network", "var.environment") == [
        {"argument": "name", "source_location": "L7"},
    ]
    assert _reads(r, "output.server_name", "random_pet.server") == [
        {"argument": "value", "attribute": "id", "source_location": "L28"},
    ]
    # A local IS the argument, so only the attribute is recorded.
    assert _reads(r, "local.subnet", "module.network") == [
        {"attribute": "subnet_id", "source_location": "L15"},
    ]


def test_every_read_of_one_target_is_kept_including_nested_blocks(tmp_path):
    """#6265: the graph keeps one edge per block/target pair, so a second read
    of the same target (here inside a nested `provisioner` block) is listed on
    that edge instead of being folded away."""
    r = extract_terraform(_write(tmp_path, "main.tf", READS_SAMPLE))
    assert _reads(r, "terraform_data.server", "random_pet.server") == [
        {"argument": "triggers_replace", "attribute": "id", "source_location": "L20"},
        {"argument": "provisioner.command", "attribute": "id", "source_location": "L23"},
    ]


def test_reads_never_guess_an_attribute_past_an_index_or_for_non_references(tmp_path):
    """Only a plain `.name` right after the address is an attribute: after an
    index the read is recorded without one. `provider =` and `depends_on`
    edges carry no reads."""
    body = """\
provider "aws" {
  alias = "west"
}
resource "aws_ami" "base" {}
data "aws_subnet" "main" {}
resource "aws_kms_key" "disk" {}
variable "disks" {}
resource "aws_instance" "web" {
  ami        = aws_ami.base[0].id
  subnet_id  = data.aws_subnet.main.id
  provider   = aws.west
  depends_on = [aws_kms_key.disk]
  dynamic "ebs_block_device" {
    for_each = var.disks
    content {
      kms_key_id = aws_kms_key.disk.arn
    }
  }
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    assert _reads(r, "aws_instance.web", "aws_ami.base") == [
        {"argument": "ami", "source_location": "L9"},
    ]
    assert _reads(r, "aws_instance.web", "data.aws_subnet.main") == [
        {"argument": "subnet_id", "attribute": "id", "source_location": "L10"},
    ]
    assert _reads(r, "aws_instance.web", "provider.aws.west") is None
    assert _reads(r, "aws_instance.web", "aws_kms_key.disk") == [
        {"argument": "dynamic.content.kms_key_id", "attribute": "arn", "source_location": "L16"},
    ]
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    depends = [e for e in r["edges"] if e["relation"] == "depends_on"]
    assert [lab.get(e["target"]) for e in depends] == ["aws_kms_key.disk"]
    assert "reads" not in depends[0]


def test_reads_survive_build(tmp_path):
    """The reads list reaches the built graph unchanged."""
    r = extract_terraform(_write(tmp_path, "main.tf", READS_SAMPLE))
    G = build_from_json(r)
    lab = {n: d.get("label") for n, d in G.nodes(data=True)}
    reads = [
        d["reads"] for u, v, d in G.edges(data=True)
        if {lab[u], lab[v]} == {"terraform_data.server", "random_pet.server"}
    ]
    assert reads == [[
        {"argument": "triggers_replace", "attribute": "id", "source_location": "L20"},
        {"argument": "provisioner.command", "attribute": "id", "source_location": "L23"},
    ]]


def test_two_reads_on_one_line_are_two_entries(tmp_path):
    """Each reference is one entry, even when two identical reads share a line:
    the walk visits every reference once, so nothing needs deduplicating."""
    body = """\
resource "aws_ami" "base" {}
resource "aws_instance" "web" {
  ami  = [aws_ami.base.id, aws_ami.base.id]
  name = "${aws_ami.base.name}-${aws_ami.base.name}"
}
"""
    r = extract_terraform(_write(tmp_path, "main.tf", body))
    assert _reads(r, "aws_instance.web", "aws_ami.base") == [
        {"argument": "ami", "attribute": "id", "source_location": "L3"},
        {"argument": "ami", "attribute": "id", "source_location": "L3"},
        {"argument": "name", "attribute": "name", "source_location": "L4"},
        {"argument": "name", "attribute": "name", "source_location": "L4"},
    ]
