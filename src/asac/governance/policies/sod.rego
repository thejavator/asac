# Default Separation-of-Duties & Floor policy shipped with ASAC (invariants G6, G11, G12).
package asac.governance.sod

import rego.v1

service_roles := {"service", "service_account", "automation", "bot"}

service_prefixes := {"svc:", "svc-", "service:", "service-", "bot:", "automation:", "policy:"}

is_service_actor if {
	lower(object.get(input, "actor_type", "human")) != "human"
}

is_service_actor if {
	some r in object.get(input, "roles", [])
	lower(r) in service_roles
}

is_service_actor if {
	actor := lower(object.get(input, "actor", ""))
	some prefix in service_prefixes
	startswith(actor, prefix)
}

# G12: service accounts, bots and automations can never decide a human gate.
deny contains "service accounts cannot decide human gates (G12)" if {
	object.get(input, "gate_type", "human") == "human"
	is_service_actor
}

# G6: an author cannot approve work they produced.
deny contains "separation of duties: author cannot approve their own work (G6)" if {
	producer := lower(object.get(input, "step_producer", ""))
	producer != ""
	lower(object.get(input, "actor", "")) == producer
}

# Four-eyes: the run initiator cannot be the sole approver when four_eyes is active.
deny contains "separation of duties: run initiator cannot approve this gate (four-eyes)" if {
	object.get(input, "four_eyes", false) == true
	initiator := lower(object.get(input, "run_initiator", ""))
	initiator != ""
	lower(object.get(input, "actor", "")) == initiator
}

# G11: escalate automated transitions when the org floor marks them mandatory.
escalate if {
	transition := object.get(input, "transition", "")
	transition in object.get(object.get(input, "floor", {}), "mandatory_gates", [])
}

# G11: escalate automated transitions when diff size exceeds the ceiling.
escalate if {
	max_lines := object.get(object.get(input, "floor", {}), "max_auto_diff_lines", 400)
	object.get(input, "diff_lines", 0) > max_lines
}
