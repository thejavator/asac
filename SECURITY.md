# Security policy

## Reporting a vulnerability

Do **not** open a public issue. Write to the maintainers privately, through the address on the
maintainers' GitHub profile, or use GitHub's private vulnerability reporting once it is enabled on
the repository. We aim to acknowledge a report within a few working days.

## What ASAC runs

ASAC is not only a specification. The repository ships programs that run code and hold decisions:

| Part | What it does that matters for security |
|---|---|
| CLI (`asac`) | Launches an AI tool and runs your hook scripts on your machine; writes an append-only audit |
| Sandbox (`srt`, `ASAC_SANDBOX=1`) | Confines the tool: writes only in the worktree, no secrets, listed hosts only |
| Docker runner (`mode: delegate`) | Runs the tool in a container that receives the run's worktree and nothing else of the host |
| Portal (`asac portal`) | Holds sessions, signs people in (OIDC), records gate decisions |
| Daemon (`asac daemon`) | Receives webhooks, checked by signature, and starts runs |

## In scope

- A way for an agent to change the rules that judge it (`asac.yaml`, `.asac/`), edit or delete the audit, read secrets, or reach a host the sandbox does not list.
- A way out of the container, or a container that receives more than the run's worktree.
- A gate decided without the declared role, or a decision attached to the wrong commit.
- In the portal: session fixation, a missing CSRF check, an access that skips the project's role check, a secret in an API answer, a log or the audit.
- A webhook accepted with a bad signature.
- A mistake in an example policy that would mislead people who copy it.

## Known limits, not vulnerabilities

- On the command line, `--by` and `--role` are declared, not authenticated.
- The sandbox covers the automatic path, not work done by hand, and was tested on macOS only.
- The container's network is off by default; a network you name is open as a whole, with no filtering by domain.
- Rate limiting is per client address and is shared behind a reverse proxy.

The full list is in [docs/project/status.md](docs/project/status.md).
