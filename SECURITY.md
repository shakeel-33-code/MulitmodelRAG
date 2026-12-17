# Security and deployment boundaries

This is an independent release candidate. Treat the operator configuration and installed extensions as trusted. Source grants isolate authorized source IDs; row-level/column-level database authorization beyond configured columns must be enforced by the source database itself. Different tenants should use separate source IDs and dedicated credentials. Tokens are long-lived shared API secrets; use an external identity gateway for internet-facing or multi-user deployments.

Do not place secrets in source documents or configuration committed to Git. Model data egress is opt-in per source. A source with `mask_model_pii` masks recognized emails, formatted phone numbers and selected key patterns before embedding or synthesis. Protected questions with recognized identifiers do not leave through the planning or synthesis path. This pattern-based control needs additional DLP for sensitive deployments. Source values returned to authorized API callers and authorized index contents can contain original text.

The built-in HTTPS document/API connector checks every resolved address and connects to a validated public IP. TLS verifies the configured hostname and requests send that hostname in the `Host` header. Redirects and environment proxies are disabled. Restrict outbound access at the network layer as well. Trusted extensions need their own outbound policy. [OWASP SSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)

PostgreSQL and MySQL source sessions apply read-only transaction defaults and bounded statement timeouts. Use dedicated database roles with read-only grants and table or row restrictions as appropriate. Mount trusted file directories read-only. The application enforces a request-body limit and read deadline. Configure TLS, reverse-proxy connection limits and rate limits, restrict admin access, audit dependencies and monitor worker exhaustion. Complete independent security review and load qualification before customer rollout.

Provider accounting stores model ID, tenant and actor, request ID, invocation
outcome, duration, token counts and configured-price estimates only. The endpoint
is authenticated and scoped; only tenant admins can inspect tenant-wide history.
The synthetic provider probe is admin-only, has no caller-specified prompt or URL,
and is covered by provider admission control. Keep the metadata database, backups
and external span collector private. Review cost estimates against provider
invoices. Conduct an independent security assessment of the deployed identity,
network, data and extension policies before internet-facing production use.
