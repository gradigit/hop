# Security Policy

## Supported Versions

Security fixes are handled on the latest released version.

## Reporting a Vulnerability

Please do not open public issues for vulnerabilities that expose secrets, local
session contents, or filesystem paths. Report privately through GitHub Security
Advisories if available, or contact the maintainers with a minimal reproduction
and affected version.

## Scope

`hop` is a local CLI. It reads local agent transcript files, writes private
handoff artifacts under `.hop/`, and may ask terminal applications to launch or
send text. It should not make network calls during normal operation.

Important boundaries:

- Handoff and schedule artifacts may contain sensitive context and are written
  owner-only where possible.
- Redaction is best effort and should not be treated as a hard guarantee.
- Isolated forks may copy `.env` and other local credentials into `.forks/`.
- Permission-bypass flags are opt-in; keep the default prompt/approval behavior
  unless you explicitly pass `--yolo` or set `HOP_YOLO=1`.
