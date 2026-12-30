"""Retrieval evaluation runner for datasets (plan §22 / F2.5).

Indexes ``evals/datasets/corpus`` in a temporary isolated backend (SQLite +
in-memory Qdrant + built-in embedding unless AION_EMBEDDING_* are set) and
runs every question in ``questions.jsonl`` through the real retrieval pipeline.
Reports recall@8, MRR and page accuracy; thresholds come from the environment
(``AION_EVAL_MIN_RECALL``, ``AION_EVAL_MIN_MRR``, ``AION_EVAL_MIN_PAGE``).

Run from the repository root::

    python evals/datasets/run_eval.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def run() -> dict:
    base = Path(__file__).resolve().parent
    tmp = Path(tempfile.mkdtemp(prefix="aion-ds-eval-"))
    os.environ["AION_DATA_DIR"] = str(tmp / "data")
    os.environ["AION_DB_URL"] = f"sqlite+aiosqlite:///{tmp}/eval.db"
    os.environ["AION_QDRANT_URL"] = ":memory:"
    os.environ.setdefault("AION_EMBEDDINGS_PROVIDER", "builtin")
    # Ignore developer .env values that point to external services.
    for key in ("AION_EMBEDDING_URL", "AION_EMBEDDING_MODEL", "AION_RERANK_BASE_URL", "AION_RERANK_MODEL"):
        os.environ.pop(key, None)
    from src.data.bootstrap import ensure_bootstrap_schema
    from src.data.engine import init_engine
    from src.datasets import retrieval, service, vector_store, worker

    await ensure_bootstrap_schema(init_engine(os.environ["AION_DB_URL"]))
    await vector_store.reset_client()
    w = worker.get_worker()
    await w.start()
    try:
        ds = await service.create_dataset(name="Eval corpus", description="Retrieval evaluation")
        corpus = base / "corpus"
        for fp in sorted(corpus.glob("*.md")):
            await service.upload_document(
                ds,
                filename=fp.name,
                chunks=[fp.read_bytes()],
                mime="text/markdown",
                uploaded_by=None,
            )
        await w.wait_idle(180)
        questions = [
            json.loads(line)
            for line in (base / "questions.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        recalls = []
        mrrs = []
        page_hits = []
        misses = []
        for q in questions:
            res = await retrieval.retrieve(
                question=q["question"],
                top_k=8,
                explicit_datasets=[ds],
            )
            results = res.get("results") or []
            rank = None
            page_ok = False
            for i, r in enumerate(results, start=1):
                if r.get("file_name") == q["expected_file"]:
                    if rank is None:
                        rank = i
                    if int(r.get("page_start") or 0) <= int(q["expected_page"]) <= int(r.get("page_end") or q.get("page_start") or 0):
                        page_ok = True
                        if rank is None:
                            rank = i
            recalls.append(1.0 if rank is not None else 0.0)
            mrrs.append(1.0 / rank if rank else 0.0)
            page_hits.append(1.0 if page_ok else 0.0)
            if rank is None:
                misses.append(q["id"])
        n = max(1, len(questions))
        metrics = {
            "questions": len(questions),
            "recall_at_8": round(sum(recalls) / n, 4),
            "mrr": round(sum(mrrs) / n, 4),
            "page_accuracy": round(sum(page_hits) / n, 4),
            "misses": misses[:20],
        }
        return metrics
    finally:
        await w.stop()


def main() -> int:
    metrics = asyncio.run(run())
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    thresholds = (
        ("recall_at_8", float(os.getenv("AION_EVAL_MIN_RECALL", "0.7"))),
        ("mrr", float(os.getenv("AION_EVAL_MIN_MRR", "0.5"))),
        ("page_accuracy", float(os.getenv("AION_EVAL_MIN_PAGE", "0.5"))),
    )
    ok = all(metrics.get(k, 0.0) >= v for k, v in thresholds)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
