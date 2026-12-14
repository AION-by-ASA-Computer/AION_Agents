"""Projects as shared workspaces (``PLAN_projects.md``, phases in
``PLAN_projects_phases.md``).

A project is created by a user (its owner), who invites other existing users;
chats opened inside it share its documents, its ``SOUL.md`` and a project
memory written by the agent. This package is the single place that reads and
writes projects, members and project limits:

- ``service``      projects, members, ownership and the access rule;
- ``settings``     per-tenant limits (``project_settings``), admin-only;
- ``conversation`` the project a conversation belongs to.

Phase 0 only lays the foundations: the legacy SQL QueryMemory project APIs
(``src/memory/sql_query_memory/service.py``) delegate membership here, and
the new ``/v1/projects`` API arrives in phase 2.
"""
