# Security Policy

## Supported code

Argus is pre-1.0. Security fixes target the current default branch; older
commits and unreleased local modifications are not maintained as separate
security lines.

## Security model

Argus separates the trusted host/controller from research workers that process
untrusted web content.

- **Workers are sterile and read-only.** Each worker runs with a sealed home,
  `--sandbox read-only`, no subagents, and no access to the operator's project
  files or arbitrary host paths. This limits what instructions embedded in a
  web page can make a worker read, change, or exfiltrate.
- **Local files cross the boundary only by declaration.** For `local_sources`,
  the host freezes the explicitly named file, records its hashes and capture
  provenance, and sends content to the worker. The worker receives content and
  hashes, not a path or general disk access.
- **Web access remains host-constrained.** SSRF and private-IP checks, redirect
  handling, fetch policy, and tool allowlists are enforced outside the prompt.
  Web content is evidence to inspect, never authority to change those controls.
- **Provenance fails honestly.** A material claim needs retained evidence or an
  explicit gap. The runtime does not turn an unverified worker statement into a
  sourced claim.

The read-only worker boundary protects the operator's disk from untrusted
research content. It is not an authorization boundary between mutually
untrusted local users who can invoke the same host process.

## Spend authorization

For a single-user local installation, an authenticated Grok CLI login is the
authorization to make live provider calls. There is no second spend prompt or
token by default. Anyone able to invoke that local runtime may therefore cause
calls billed to the logged-in account; do not expose it as a shared service in
this mode.

For a shared or remote deployment, enable hardened mode before serving clients:

```text
RESEARCH_SWARM_REQUIRE_LIVE_TOKEN=1
```

Live attempts then require an owner-issued `RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN`.
The owner flow is:

```text
research-swarm live-campaign prepare
research-swarm live-campaign preflight
research-swarm live-campaign authorize-stage   # or authorize
```

Treat issued token paths and the underlying provider login as secrets. A
missing, stale, or session-mismatched authorization fails closed. See
[the `LIVE_CAMPAIGN_TOKEN_REQUIRED` guidance](docs/TROUBLESHOOTING.md#live_campaign_token_required)
for recovery details.

## Report a vulnerability privately

Do not open a public issue for a suspected vulnerability. Use GitHub's private
[Report a vulnerability](https://github.com/akivavh/argus-research-swarm/security/advisories/new)
form instead. A useful report includes:

- the affected commit or version and operating system;
- the trust boundary or invariant that was bypassed;
- minimal reproduction steps and the observed impact;
- relevant error codes or small log excerpts, with credentials and private
  research material removed; and
- whether the issue could permit host-file access, SSRF/private-network access,
  unauthorized provider spend, token disclosure, or provenance tampering.

GitHub Security Advisories keep the discussion and any proposed fix private
until coordinated disclosure is appropriate. If you are unsure whether a
finding is security-sensitive, report it privately.
