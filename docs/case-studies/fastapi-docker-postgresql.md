# Case study: FastAPI backend with Docker and PostgreSQL

This is a part of my own open source project, Assistant Studio. It is not client work.

## Problem

An AI product needs more than a model call. It needs sign in, roles, background jobs, stored files,
live answers and a safe way to deploy. If the setup is wrong, it should fail at the start with a
clear message, not later in front of a user.

## Architecture

1. A FastAPI app serves the API. Routes are thin, and the logic is in service modules.
2. PostgreSQL holds the data, through async SQLAlchemy. Each schema change is an Alembic migration.
3. Redis and Arq run slow work in the background, such as reading documents and sending email.
4. Answers are streamed to the browser with server-sent events.
5. Stored passwords for other systems are encrypted with AES-256-GCM.
6. In production, only the Caddy proxy is open to the network. The database, Redis and file storage
   are on a private network.
7. A check runs before the server starts. It stops the start if a secret is missing or still has a
   default value, and it never prints the value.

## Technologies

Python, FastAPI, Pydantic, SQLAlchemy, Alembic, PostgreSQL, Redis, Arq, Docker Compose, Caddy,
GitHub Actions, pytest.

## What a client gets

- A backend feature with a clear API and database migrations
- Tests for the normal cases and the error cases
- A Docker Compose setup with health checks
- Short notes on how to run it, update it and back it up

## Honest limits

I have run the production setup on one Windows machine, not on a public Linux server. The backup and
restore scripts are included, but a full restore has not been tried on Linux.

## Code

- [API routes](../../apps/api/app/api/routes)
- [Services](../../apps/api/app/services)
- [Migrations](../../apps/api/app/db/migrations/versions)
- [Start check](../../apps/api/app/preflight.py)
- [Docker files](../../docker) and [production compose file](../../docker-compose.prod.yml)
