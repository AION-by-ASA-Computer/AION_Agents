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
)

# Scope assegnabili a una chiave di un account di servizio: quelli utente piu'
# ``admin:areas`` (opt-in esplicito: senza, la chiave non apre mai ``/admin/*``).
ALLOWED_SERVICE_SCOPES: tuple[str, ...] = (*ALLOWED_USER_SCOPES, Scope.ADMIN_AREAS)
