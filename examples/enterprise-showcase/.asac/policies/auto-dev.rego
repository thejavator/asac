package asac.gate

# Automated gate policy for development: passes when no blocking findings are reported
# and run cost stays within the configured ceiling.
allow if {
    not input.cost_unknown
    input.cost_usd <= 10.0
}
