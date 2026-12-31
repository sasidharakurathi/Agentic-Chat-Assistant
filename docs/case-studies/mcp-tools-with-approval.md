# Case study: MCP servers with approval per tool

This is a part of my own open source project, Assistant Studio. It is not client work.

## Problem

MCP servers let an AI assistant use other systems, such as a ticket tool or a file store. That is
useful, but it is also a risk. A tool can change real data, and a local MCP server is a program
written by someone else. A team needs to choose what the assistant may do, and to see each change
before it happens.

## Architecture

1. A builder adds a remote MCP server (HTTP or SSE), or an admin adds a local command.
2. The platform connects, reads the list of tools, and shows it. No tool is on until someone picks it.
3. Each tool has its own rule: run, ask a person, or never run. The default is to ask. A tool that
   is not marked read only by its server always asks.
4. When a tool needs approval, the call is saved with its exact input. After a yes, the platform
   checks the person's access again and runs the call one time.
5. Local commands run in a separate container. In production it has no platform secrets and no route
   to the internet.
6. Remote addresses are checked before each request, to keep the platform away from private systems.

## Technologies

Python, FastAPI, the MCP Python SDK, Claude Agent SDK, PostgreSQL, Redis, Docker.

## What a client gets

- One MCP server for your system, or your app connected to an existing one
- A clear list of tools, with a rule for each one
- Tests for the allowed, refused and approval cases
- Setup notes and source code

## Honest limits

Local MCP servers share one sandbox, so they can read each other's settings. Only admins can add
them. The project has had no outside security audit.

## Code

- [MCP runner and sandbox](../../apps/api/app/mcp)
- [Connecting and reading tools](../../apps/api/app/services/mcp_discovery.py)
- [Approval rules](../../apps/api/app/agent/approvals.py)
- [Running an approved call](../../apps/api/app/services/executor.py)
