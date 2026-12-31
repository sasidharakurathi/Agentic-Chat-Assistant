# Case study: self-hosted RAG assistant with cited answers

This is a part of my own open source project, Assistant Studio. It is not client work.

## Problem

People ask the same questions about policies, manuals and guides. The answers are in documents, but
the documents are hard to search. A normal chatbot can also make up an answer. A team needs answers
that come from its own files, with a way to check each one.

## Architecture

1. A person adds a file (PDF, Word, HTML, Markdown or text), a web page, or pasted text.
2. A background worker reads it, splits it into passages, and stores them in PostgreSQL.
3. A question runs two searches: one by meaning (pgvector) and one by keyword (PostgreSQL full text).
4. The two lists are joined with Reciprocal Rank Fusion. Then a second model reorders the best ones.
5. The answer carries numbered citations. A number is never reused for another passage in the same
   conversation, so a citation cannot point to the wrong source later.

The embedding and reranking models can run on your own machine, with no API key.

## Technologies

Python, FastAPI, PostgreSQL with pgvector, Redis with Arq, S3 storage (MinIO), Voyage or local
`bge-m3` embeddings, Claude Agent SDK, Next.js.

## What a client gets

- An assistant that answers from your documents and shows the passage behind each answer
- A page to add, reindex and delete documents
- A set of test questions, so you can see if a change makes search better or worse
- Setup notes and source code

## Honest limits

I measured search quality only on small demo document sets, not on a large real one. For a client I
would start with test questions from your own documents.

## Code

- [RAG code](../../apps/api/app/rag)
- [Hybrid search](../../apps/api/app/rag/retrieve.py)
- [Citations](../../apps/api/app/agent/citations.py)
- [Test questions and scoring](../../apps/api/app/evals)
