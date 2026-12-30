#!/usr/bin/env python3
"""
Sincronizza la directory 'mcp_servers/' (locale, ignorata da git) partendo dai server dei plugin
AION ('config_std/plugins/*/servers/'). I server dell'organizzazione ('config/plugins/*/servers/')
sono tenuti uguali nei due sensi, vedi sync_own_servers.
Inizializza i file mancanti senza sovrascrivere quelli esistenti.
Con --force sovrascrive anche i file esistenti (utile per propagare gli aggiornamenti).

Importante: il runtime avvia MCP da mcp_servers/ (es. skills_hub/server.py). Dopo modifiche a
un server di un plugin AION, eseguire:

  python scripts/sync_mcp_servers.py --force

e riavviare il backend (ricicla pool stdio). Upgrade/setup chiamano sync con --force quando possibile.
"""

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

_SKIP_DIR_NAMES = frozenset(
    {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv"}
)
# Hash of each file of the organisation's servers when its two copies were last equal.
_OWN_STATE = ".aion-own-servers.json"


def _read_version(root: Path) -> str:
    """Legge la versione dal file centralizzato version.json nella root del repo."""
    try:
        return json.loads((root / "version.json").read_text(encoding="utf-8")).get(
            "version", "unknown"
        )
    except Exception:
        return "unknown"


# mcp_servers/custom/ holds customer-built servers uploaded from admin-ui
# (src/mcp_custom): it is owned by the installation, never by the std templates.
_CUSTOM_DIR_NAME = "custom"


def _should_skip(rel: Path) -> bool:
    if rel.parts and rel.parts[0] == _CUSTOM_DIR_NAME:
        return True
    return any(part in _SKIP_DIR_NAMES for part in rel.parts)


def server_files(root: Path) -> list[tuple[Path, Path]]:
    """``(source, path under mcp_servers/)`` of every file of AION's servers.

    The registry of each installation starts its servers from ``mcp_servers/``
    (``charts/server.py``): the servers of a plugin keep that place, wherever
    their source is.
    """
    return [
        (p, p.relative_to(servers))
        for servers in sorted((root / "config_std" / "plugins").glob("*/servers"))
        for p in servers.rglob("*")
    ]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sync_own_servers(root: Path) -> list[str]:
    """Keep the servers in ``config/plugins/*/servers`` equal to ``mcp_servers/``.

    Servers run from ``mcp_servers/``, and that is where customers always edited
    their code: a change made there goes into the plugin, a change made in the plugin
    (an update) goes there. When both changed the plugin wins and the other file is
    kept in ``data/retired/``. Nothing is ever deleted. A folder with the name of a
    server of AION is ignored. Returns what was copied, for the log.
    """
    dst = root / "mcp_servers"
    state_file = dst / _OWN_STATE
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    before = dict(state)
    shipped = {
        p.name for p in (root / "config_std" / "plugins").glob("*/servers/*")
    } | {_CUSTOM_DIR_NAME}
    done: list[str] = []
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")

    def copy(src: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Under another name first: an interruption must not leave half a file.
        tmp = target.with_name(f".{target.name}.aion-tmp")
        shutil.copy2(src, tmp)
        os.replace(tmp, target)

    for item in sorted((root / "config" / "plugins").glob("*/servers/*")):
        if item.name in shipped:
            continue
        base, local_item = item.parent, dst / item.name
        found = {
            f.relative_to(top)
            for top, start in ((base, item), (dst, local_item))
            for f in ([start] if start.is_file() else start.rglob("*"))
            if f.is_file() and not f.is_symlink()
        }
        for rel in sorted(found):
            if _should_skip(rel) or rel.name.endswith(".aion-tmp"):
                continue
            ours, local, key = base / rel, dst / rel, rel.as_posix()
            mine = _digest(ours) if ours.is_file() else None
            theirs = _digest(local) if local.is_file() else None
            last = state.get(key)
            if mine is None and last is not None:
                continue  # taken out of the plugin: the local copy is left alone
            if mine == theirs:
                pass
            elif theirs is None or (mine is not None and last != mine):
                if theirs is not None and theirs != last:
                    copy(local, root / "data/retired" / stamp / "mcp_servers" / rel)
                copy(ours, local)
                done.append(f"{key} <- plugin")
                theirs = mine
            else:  # edited or added in mcp_servers/
                copy(local, ours)
                done.append(f"{key} -> plugin")
            state[key] = theirs
    if state != before:
        tmp = state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, state_file)
    return done


def sync_mcp_servers(force: bool = False, root: Path | None = None) -> None:
    root = root or Path(__file__).parent.absolute().parent
    src_dir = root / "config_std" / "plugins"
    dst_dir = root / "mcp_servers"

    # A Windows console may not know the symbols below: never fail for a print.
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    _ver = _read_version(root)
    print(f"\n🔄  AION Sync MCP Servers  —  {_ver}\n")
    print(f"    source : {src_dir}, {root / 'config' / 'plugins'}")
    print(f"    target : {dst_dir}")
    print(
        f"    mode   : {'FORCE (overwrite existing)' if force else 'safe (skip existing)'}\n"
    )

    if not src_dir.exists():
        print(f"ERRORE: Directory sorgente {src_dir} non trovata.")
        sys.exit(1)

    if not dst_dir.exists():
        print(f"Creazione directory mcp_servers locale: {dst_dir}")
        dst_dir.mkdir(parents=True, exist_ok=True)

    # Makes ``mcp_servers`` importable as a package.
    (dst_dir / "__init__.py").touch()

    copied = 0
    skipped = 0
    overwritten = 0

    for item, rel_path in server_files(root):
        if _should_skip(rel_path):
            continue
        target = dst_dir / rel_path

        if item.is_dir():
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
        else:
            if not target.exists():
                print(f"  [COPY]      {rel_path}")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                copied += 1
            elif force:
                print(f"  [OVERWRITE] {rel_path}")
                shutil.copy2(item, target)
                overwritten += 1
            else:
                skipped += 1

    for line in sync_own_servers(root):
        print(f"  [OWN]       {line}")

    print(
        f"\nSincronizzazione completata. "
        f"Copiati: {copied}  Sovrascritti: {overwritten}  Saltati: {skipped}\n"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description="Sincronizza i server MCP di AION -> mcp_servers/"
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="Sovrascrive i file esistenti in mcp_servers/ con i file aggiornati.",
    )
    args = ap.parse_args()
    sync_mcp_servers(force=args.force)
