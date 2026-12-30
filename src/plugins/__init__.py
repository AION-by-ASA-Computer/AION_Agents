"""Plugins: MCP servers and skills managed as one object (Claude plugin format).

A plugin is a folder with ``.claude-plugin/plugin.json``, ``.mcp.json`` and
``skills/*/SKILL.md``. It is the only unit admins install, assign to agents and
give permissions on; at runtime its parts still go through AION's own
infrastructure:

- its skills are loaded by ``src/skill_registry.py`` as ``<plugin>__<skill>``;
- its MCP servers are written in the local MCP registry as
  ``plugin_<plugin>_<server>`` with an ``aion_plugin`` block, started by
  ``src/mcp_manager.py`` and shown in chat-ui Integrations like any server.

Modules: ``errors`` (stable error codes), ``paths`` (folders), ``mcp_format``
(servers, settings, variables), ``manifest`` (reads a folder), ``github``
(downloads), ``marketplace`` + ``licences`` (catalogs), ``icons``, ``staging``
(preview before install), ``store`` (installed plugins), ``servers`` (registry
entries), ``install`` (install / configure / remove), ``runtime`` (spawn
policy), ``catalog`` (every plugin, shipped items included; permissions), ``own``
(folders of ``config/plugins``), ``compose`` (plugins assembled in the panel).

Not to be confused with ``src/runtime/plugin_loader.py`` (Python extension
files in ``data/plugins``). Docs: ``docs/configuration/plugins.md``.
"""
