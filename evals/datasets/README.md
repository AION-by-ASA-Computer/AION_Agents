# Datasets retrieval evaluation set

Small multilingual (Italian/English) corpus and 54 questions with the expected
document and page, used after changes to chunking, thresholds or embedding
models (plan §22, F2.5).

- `corpus/`: 12 Markdown policy documents, each with 5 sections (= 5 pages of
  the dataset text parser).
- `questions.jsonl`: one JSON object per question:
  `{"id", "question", "expected_file", "expected_page", "language"}`.
- `run_eval.py`: indexes the corpus in an isolated temporary backend
  (SQLite + in-memory Qdrant + built-in embedding unless `AION_EMBEDDING_*`
  are explicitly configured) and prints metrics as JSON:

| Metric | Meaning |
|---|---|
| `recall_at_8` | share of questions with the expected document in the top 8 |
| `mrr` | mean reciprocal rank of the expected document |
| `page_accuracy` | share of questions with the expected page in the top results |

Thresholds are configured with `AION_EVAL_MIN_RECALL` (0.7),
`AION_EVAL_MIN_MRR` (0.5) and `AION_EVAL_MIN_PAGE` (0.5); tune them after the
first real spike run. Run from the repository root:

```bash
.venv/bin/python evals/datasets/run_eval.py
```
