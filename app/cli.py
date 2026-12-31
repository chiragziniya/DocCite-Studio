"""Maintenance commands for use while the server is stopped.

uv run python -m app.cli status
uv run python -m app.cli rebuild
"""

import argparse
import sys

from sqlalchemy import func, select

from app.config import get_settings
from app.errors import AppError
from app.models import IndexRevision, ItemStatus, KnowledgeItem, RevisionStatus
from app.services.container import Services
from app.services.knowledge import library_counts, reindex_all
from app.services.settings import effective_rag_settings, index_state


def show_status(services: Services) -> int:
    with services.sessions() as db:
        counts = library_counts(db)
        state = index_state(db, services.target, effective_rag_settings(db, services.settings))
        print(f"Current index:      {services.target.identity}")
        print(f"Items indexed:      {counts['indexed']} of {counts['total']}")
        print(f"Failed:             {counts['failed']}")
        print(f"Need a rebuild:     {state.incompatible}")
        print(f"Old chunk settings: {state.outdated_chunks}")
        leftovers = db.execute(
            select(
                IndexRevision.index_identity,
                func.count(),
                func.coalesce(func.sum(IndexRevision.chunk_count), 0),
            )
            .where(
                IndexRevision.status == RevisionStatus.RETIRED,
                IndexRevision.index_identity != services.target.identity,
            )
            .group_by(IndexRevision.index_identity)
        ).all()
        for identity, revisions, vectors in leftovers:
            print(f"Leftover vectors:   {identity} ({revisions} revisions, {vectors} vectors)")
    return 0


def rebuild(services: Services) -> int:
    services.indexer.recover()
    with services.sessions() as db:
        queued = reindex_all(db, services.indexer)
        print(f"Rebuilding {queued} items into {services.target.identity} ...")
        services.indexer.wait_idle(timeout=24 * 3600)
        failed = db.execute(
            select(KnowledgeItem.title, KnowledgeItem.last_error).where(
                KnowledgeItem.status == ItemStatus.FAILED
            )
        ).all()
    for title, error in failed:
        print(f"FAILED  {title}: {error}")
    print(f"Done. {len(failed)} failed.")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__)
    parser.add_argument("command", choices=["status", "rebuild"])
    command = parser.parse_args().command
    try:
        services = Services(get_settings())
    except (AppError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    try:
        return show_status(services) if command == "status" else rebuild(services)
    finally:
        services.close()


if __name__ == "__main__":
    raise SystemExit(main())
