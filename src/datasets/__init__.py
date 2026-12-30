"""Dataset (RAG) subsystem of AION: ingestion queue, parsers, vector index, retrieval.

Replaces the legacy agent/project documents (``PLAN_datasets.md``). Modules:
``storage`` (files on disk), ``queue``/``worker`` (persistent jobs),
``parsers/`` + ``parse_child`` (isolated extraction), ``chunking``,
``embeddings``/``sparse``/``rerank``/``vector_store`` (search stack),
``indexes`` (blue/green generations), ``retrieval`` (hybrid search),
``access`` (the single answer to who may use/manage a dataset) and
``service`` (CRUD and API shapes).
"""
