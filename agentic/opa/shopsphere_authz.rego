# ShopSphere data-access policy.
#
# Input (sent by the agents before touching any dataset):
#   {
#     "user":     {"username": "mia", "roles": ["marketing_intern"]},
#     "action":   "read_metadata" | "query" | "share",
#     "resource": {"urn": "...", "name": "crm.customers", "domain": "customer",
#                  "tags": ["Confidential"],                          # dataset-level tags from DataHub
#                  "columns": [{"name": "email", "tags": ["PII"]}]},  # column-level tags from DataHub
#     "target":   "slack" | "google_sheets",                         # share only: external destination
#     "output":   [{"name": "email", "tags": ["PII"]}]               # share only: result columns being sent,
#   }                                                                 #   tagged with the source column's tags
# Output: data.shopsphere.authz.decision = {"allow": bool, "reason": str, "masked_columns": [..]}
package shopsphere.authz

import rego.v1

default decision := {"allow": false, "reason": "User has no recognised role.", "masked_columns": []}

role_cfgs contains cfg if {
	some r in input.user.roles
	cfg := data.roles[r]
}

allowed_domains contains d if {
	some cfg in role_cfgs
	some d in cfg.domains
}

has_pii if {
	some cfg in role_cfgs
	cfg.pii
}

has_confidential if {
	some cfg in role_cfgs
	cfg.confidential
}

domain_allowed if "*" in allowed_domains

domain_allowed if input.resource.domain in allowed_domains

dataset_confidential if "Confidential" in input.resource.tags

masked contains c.name if {
	some c in input.resource.columns
	"PII" in c.tags
	not has_pii
}

masked contains c.name if {
	some c in input.resource.columns
	"Confidential" in c.tags
	not has_confidential
}

# Catalog metadata (descriptions, schemas, lineage) is discoverable by every employee.
decision := {"allow": true, "reason": "Catalog metadata is visible to all authenticated employees.", "masked_columns": []} if {
	input.action == "read_metadata"
	count(role_cfgs) > 0
}

decision := query_decision if {
	input.action == "query"
	count(role_cfgs) > 0
}

# Sharing to an external app (Slack, Google Sheets via Arcade): the user must be allowed to query the
# dataset, and PII never leaves ShopSphere systems, whatever the user's clearance.
decision := share_decision if {
	input.action == "share"
	count(role_cfgs) > 0
}

shared_pii contains o.name if {
	some o in input.output
	"PII" in o.tags
}

share_decision := query_decision if {
	not query_decision.allow
} else := {
	"allow": false,
	"reason": sprintf("Sharing '%s' to %s is blocked: columns %v are PII and never leave ShopSphere systems.", [input.resource.name, input.target, sort(shared_pii)]),
	"masked_columns": [],
} if {
	count(shared_pii) > 0
} else := {
	"allow": true,
	"reason": sprintf("Sharing '%s' to %s allowed (no PII in the shared output).", [input.resource.name, input.target]),
	"masked_columns": [],
}

query_decision := {
	"allow": false,
	"reason": sprintf("Domain '%s' is not permitted for role(s) %v.", [input.resource.domain, input.user.roles]),
	"masked_columns": [],
} if {
	not domain_allowed
} else := {
	"allow": false,
	"reason": sprintf("Dataset '%s' is tagged Confidential; role(s) %v lack Confidential clearance.", [input.resource.name, input.user.roles]),
	"masked_columns": [],
} if {
	dataset_confidential
	not has_confidential
} else := {
	"allow": true,
	"reason": masking_reason,
	"masked_columns": sort(masked),
}

masking_reason := "Allowed." if count(masked) == 0

masking_reason := sprintf("Allowed; columns %v are masked (PII/Confidential clearance missing).", [sort(masked)]) if count(masked) > 0
