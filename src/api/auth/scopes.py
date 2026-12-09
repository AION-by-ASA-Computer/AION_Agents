class Scope:
    CONVERSATIONS_READ = "conversations:read"
    CONVERSATIONS_WRITE = "conversations:write"
    CHAT = "chat"
    FILES_READ = "files:read"
    FILES_WRITE = "files:write"
    # Web search / fetch API for integrations (``/v1/tools/*``).
    TOOLS_WEB = "tools:web"

    # Service accounts only: lets the key call the ``/admin/*`` routes of the
    # delegable areas the account's groups grant (``service_key_allows`` in
    # ``src/access/admin_areas.py``). Never assignable to personal keys.
    ADMIN_AREAS = "admin:areas"
    # Data bridge (#201): discover/read MCP connections (tools, resources).
    CONNECTIONS_READ = "connections:read"
    # Data bridge (#201): execute a tool of an MCP connection. Kept separate
    # from ``connections:read`` so a key can be limited to discovery.
    CONNECTIONS_CALL = "connections:call"
    # Read-only, secret-free shared settings for extensions (GET /v1/extensions/settings).
    EXTENSIONS_READ = "extensions:read"


# Scope assegnabili a una API key personale. Nessuno scope apre ``/admin/*``:
# una chiave agisce come il suo proprietario solo sugli endpoint che dichiarano
# uno di questi scope (deny-by-default, vedi ``require_chat_scope``).
ALLOWED_USER_SCOPES: tuple[str, ...] = (
    Scope.CHAT,
    Scope.CONVERSATIONS_READ,
    Scope.CONVERSATIONS_WRITE,
    Scope.FILES_READ,
    Scope.FILES_WRITE,
    Scope.TOOLS_WEB,
    Scope.CONNECTIONS_READ,
    Scope.CONNECTIONS_CALL,
    Scope.EXTENSIONS_READ,
)

# Scope assegnabili a una chiave di un account di servizio: quelli utente piu'
# ``admin:areas`` (opt-in esplicito: senza, la chiave non apre mai ``/admin/*``).
ALLOWED_SERVICE_SCOPES: tuple[str, ...] = (*ALLOWED_USER_SCOPES, Scope.ADMIN_AREAS)
