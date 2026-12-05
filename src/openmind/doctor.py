"""doctor — the store's health check. Suggests, never prescribes.

Two questions per run. What is the embedding architecture doing right
now? `embedding_health()` answers it with the same three counts
`semantic_search` gates on, so the doctor and the tool can never disagree
about what "healthy" means.

Does every export_job row still point at a live subject? The v4 magic FK
has no constraint to catch a subject that disappears, so
`export_job_health()` answers that — one LEFT JOIN per registered subject
type, because job rows may name different tables — and reports any
subject_type outside the code-side enum. Neither answer acts on its own:
orphans are cleared only behind `--prune-orphans`.

- pending — live sections awaiting a vector. Normal (mid-embed or an
  enqueue that never landed after a crash). Non-zero → suggest
  `--reconcile`, which re-enqueues exactly these ids.
- stale — vectors carrying a model other than the configured one. Model
  drift. Not reconcilable: the operator reembeds or clears
  `openrouter_model`. Printed loudly, fixed by a human.
- broken — rows violating the all-or-nothing embedding CHECK. Should be
  impossible; if it fires the architecture is sick and only a human can
  decide what the right state was.

Reconcile never runs by itself. The doctor diagnoses; the operator orders
the treatment. Exit code is 1 when anything is unhealthy, so a wake script
can branch on it.

Run: `python -m openmind.doctor [--reconcile] [--prune-orphans]`
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from openmind import db, telemetry, worker
from openmind.embedding import embedding_health


def report(conn: Any) -> dict[str, int]:
    """The three counts plus the configured model, from the shared gate."""
    return embedding_health(conn)


def export_job_health(conn: Any) -> dict[str, list[int]]:
    """Job ids in two shapes the schema deliberately cannot catch (v4: no
    CHECK on subject_type, no FK on the magic FK):

    - orphans — the type is registered but its subject row is gone, so the
      worker's join would fail; one LEFT JOIN per registered type, since
      job rows may name different subject tables.
    - unknown — subject_type is outside db.SUBJECT_TABLES; unjoinable by
      definition, so it is reported and never pruned.

    The table name comes from the code-side registry, never from row data,
    and is validated as a bare identifier before it enters the SQL text;
    every value is parameterised (RULES.md A03).
    """
    orphans: list[int] = []
    for subject_type, table in db.SUBJECT_TABLES.items():
        if not table.isidentifier():
            raise ValueError(f"subject table name is not a bare identifier: {table!r}")
        rows = conn.execute(
            f"""
            SELECT j.id
            FROM export_job j
            LEFT JOIN {table} s ON s.id = j.subject_id
            WHERE j.subject_type = :subject_type
              AND j.deleted_at IS NULL
              AND s.id IS NULL
            """,
            {"subject_type": subject_type},
        ).fetchall()
        orphans.extend(row["id"] for row in rows)
    unknown = [
        row["id"]
        for row in conn.execute(
            """
            SELECT id FROM export_job
            WHERE deleted_at IS NULL
              AND subject_type NOT IN (SELECT value FROM json_each(:types))
            """,
            {"types": json.dumps([t.value for t in db.SUBJECT_TABLES])},
        ).fetchall()
    ]
    return {"orphans": sorted(orphans), "unknown": unknown}


def prune_orphan_jobs(conn: Any, job_ids: list[int]) -> int:
    """Soft-delete orphaned jobs. Returns how many were cleared.

    Soft, not hard: the v2 pairing rule makes deleted_at/deleted_by the
    record of who removed the row, and every live query already filters
    `deleted_at IS NULL`, so a pruned job vanishes from status reads,
    worker joins and this report alike. updated_* moves too — the audit
    trail is who last touched the job, and a prune is a touch.
    """
    if not job_ids:
        return 0
    now = db.utcnow()
    cursor = conn.execute(
        """
        UPDATE export_job
        SET deleted_at = :now, deleted_by = :by,
            updated_at = :now, updated_by = :by
        WHERE deleted_at IS NULL
          AND id IN (SELECT value FROM json_each(:ids))
        """,
        {"now": now, "by": db.WORKER, "ids": json.dumps(job_ids)},
    )
    conn.commit()
    return cursor.rowcount


def reconcile(conn: Any, limit: int = 1000) -> int:
    """Enqueue every pending section. Returns how many were queued."""
    ids = worker.pending_section_ids(conn, limit=limit)
    if not ids:
        return 0
    return len(ids) if worker.enqueue(ids) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="openmind.doctor",
        description="Diagnose the store; suggest, never auto-run.",
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="enqueue every pending (un-embedded) section, then re-check",
    )
    parser.add_argument(
        "--prune-orphans",
        action="store_true",
        help="soft-delete export jobs whose subject row is gone (report-only otherwise)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=1000,
        help="max sections to reconcile in one pass (default 1000)",
    )
    args = parser.parse_args(argv)

    telemetry.configure()
    with db.connection() as conn:
        health = report(conn)
        if args.reconcile:
            queued = reconcile(conn, limit=args.limit)
            telemetry.log_event("doctor.reconcile", queued=queued)
            print(f"reconcile: queued {queued} section(s) for embedding")
            health = report(conn)  # re-count after the enqueue
        jobs = export_job_health(conn)
        pruned = 0
        if args.prune_orphans and jobs["orphans"]:
            pruned = prune_orphan_jobs(conn, jobs["orphans"])
            telemetry.log_event("doctor.prune_orphans", pruned=pruned, ids=jobs["orphans"])
            jobs = export_job_health(conn)  # re-count after the prune

    pending, stale, broken, model = (
        health["pending"],
        health["stale"],
        health["broken"],
        health["model"],
    )
    print(f"embedding model: {model}")
    print(f"  pending (awaiting embed): {pending}")
    print(f"  stale   (wrong model):    {stale}")
    print(f"  broken (corrupt records): {broken}")
    print(f"  orphaned export jobs:     {len(jobs['orphans'])}")
    print(f"  unknown subject types:    {len(jobs['unknown'])}")
    if pruned:
        print(f"prune-orphans: cleared {pruned} export job(s)")

    unhealthy = False
    if broken:
        print(
            f"DOCTOR: {broken} section(s) have a corrupted embedding record — "
            "semantic search is unsafe; reconcile with your user before trusting any result."
        )
        unhealthy = True
    if stale:
        print(
            f"DOCTOR: {stale} section(s) are embedded with a model other than {model!r} — "
            "semantic search refuses until you reembed, clear [embedding] openrouter_model, "
            "or stop using semantic search."
        )
        unhealthy = True
    if pending:
        print(
            f"DOCTOR: {pending} section(s) have no vector yet — "
            "run `python -m openmind.doctor --reconcile` to queue them."
        )
        unhealthy = True
    if jobs["orphans"]:
        print(
            f"DOCTOR: {len(jobs['orphans'])} export job(s) point at a subject that is gone "
            "— run `python -m openmind.doctor --prune-orphans` to clear them."
        )
        unhealthy = True
    if jobs["unknown"]:
        print(
            f"DOCTOR: export job(s) {jobs['unknown']} carry a subject_type outside the "
            f"code registry {sorted(t.value for t in db.SUBJECT_TABLES)} — "
            "only a code change can classify them; the doctor will not touch them."
        )
        unhealthy = True
    if not unhealthy:
        print("DOCTOR: healthy — every live section is embedded with the configured model.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
