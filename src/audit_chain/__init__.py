"""Tamper-evident audit chain of AION (hash chain + evolving-key signatures).

- ``crypto``: canonical form, hashes, signatures, key evolution, verifier (stdlib).
- ``store``: append / verify / list / export on ``audit_log`` + ``audit_chain_state``.
- ``context``: per-request caller details (IP, user agent, user) for the events.
- ``middleware``: generic event for every successful change in the admin panel and
  for the chat actions on profiles and projects.

Writers use ``src.data.audit.record_admin_action``. See ``docs/security/audit-chain.md``.
"""
