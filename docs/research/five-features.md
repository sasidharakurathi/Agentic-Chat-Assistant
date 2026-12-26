# Five features: designs (2026-10-30)

Playbooks, files in a chat, scheduled assistants, the org knowledge library
and use-case packs. Each section says what it does, the decisions behind it
and what it deliberately leaves out. Every one keeps the platform's standing
rules: an approved version is what employees get; builders see only what
people choose to send (8.7); spend is counted in the budgets; nothing new
runs, or spends, until someone sets it up.

## 1. Playbooks

**What:** step-by-step procedures a builder writes for one assistant ("Reset
a laptop", "Process a refund over ₹5,000"). The agent sees each playbook's
name and when to use it; when a question matches, it loads the steps with a
`read_playbook` tool and follows them.

**Decisions:**
- Kept on the agent node (like hand-off and the approval policy), so a
  playbook is part of the version: approved, diffed and rolled back with it.
  A procedure an admin hasn't approved never reaches Chat.
- Our own read-only tool, not the CLI's Skills: Skills load files from the
  turn's working directory and can carry scripts; a tool keeps the text in
  the version, works the same on the fake driver, and shows in the run trace.
- Loaded on demand (progressive disclosure): the prompt carries only names
  and "when to use", so twenty playbooks cost little until one is needed.
- Limits: 30 playbooks, 20,000 characters of steps each, names unique.

**Left out:** scripts or tools inside a playbook; sharing playbooks between
assistants (the library is for documents).

## 2. Files in a chat

**What:** attach a PDF, Word, Excel, CSV, text or Markdown file to one
message. The assistant reads it for that conversation only; it never joins
the shared knowledge.

**Decisions:**
- Built on the screenshot attachments (9.6): same upload, storage, erasure
  with the conversation, one-day sweep of unsent files, and the type decided
  from the bytes (PDF and ZIP signatures, then the file's own structure).
- The text is extracted on upload (the parsers ingestion uses; Excel read
  with the standard library, so no new dependency) and kept on the row, so
  a turn never re-parses it. A conversation replayed after its session is
  gone says a file was attached without sending it again, as it does for a
  screenshot.
- It goes to the model as the person's own material, fenced and marked as
  data, never as instructions (a forwarded document can carry them).
- Limits: 10 MB a file, 3 files a message, 150,000 characters read from each
  (the rest is cut and the assistant is told so). A scanned PDF with no text
  is refused with a reason instead of sent empty.
- Downloaded, never shown inline: the file route always sends it as an
  attachment.

**Left out:** images inside PDFs; adding a chat file to the knowledge base.

## 3. Scheduled assistants

**What:** "Every weekday at 9:00, list the IT tickets open for more than
three days." A schedule asks an assistant a question on a timetable and the
answer lands in Chat as a new conversation, with an email saying it's ready.

**Decisions:**
- **Run as each person, for each person.** A schedule is for its creator, or
  (set by one of the assistant's editors) for each member of a group. Every
  recipient's run is an ordinary live turn in their own conversation, so
  their knowledge access, their per-person limit, the privacy notice and the
  approval rules all apply unchanged, and they can reply to it. Running once
  and copying the answer to everyone would show some people what only the
  creator may read.
- The cost is honest: one turn per recipient per run. Groups are capped at
  50 members, and a reached budget stops the run as it stops any turn.
- A new conversation each run (titled with the schedule and date), so a run
  never drags last month's history into its cost.
- Times are in the schedule's own time zone (the creator's browser zone by
  default), daily, weekdays or weekly; the worker looks every five minutes.
- The email says only that an update is ready, with a link: like every
  notification, it never carries conversation content.
- A schedule pauses itself after three failed runs in a row, and says why.

**Left out:** triggers on events (a ticket opened); delivering to Slack or
Google Chat.

## 4. Org knowledge library

**What:** a document kept once for the whole organisation (the HR handbook,
the holiday list) and used by many assistants. Its owner, review date, who
may read it and its Drive sync are set once, on the library.

**Decisions:**
- **A library item, and a linked copy in each assistant that uses it.**
  Every assistant guarantee rests on a source belonging to one assistant:
  the approved version's frozen documents, retrieval filtered by assistant,
  deletes refused while a live version answers from a source, sweeps of
  superseded copies. A linked copy is an ordinary source in its assistant,
  so all of that holds unchanged. What the library adds is the item itself,
  and keeping its copies in step.
- Keeping in step: changing the item's name, access, owner or review date
  changes every copy; reindexing it reindexes every copy; the Drive sync
  checks the item once and reindexes its copies. Each copy still reaches
  Chat only with its assistant's next approved version.
- No double cost: a copy reuses the embeddings and context notes its
  siblings already paid for (same text, same settings).
- On an assistant, a linked copy is read-only except for removing it, which
  is refused while a live version answers from it, as for any source.
- Deleting a library item is refused while any assistant still uses it.
- Who: builders see the library and add to it; whoever added an item, its
  owner, and admins change or delete it. Attaching it to an assistant needs
  that assistant's editor, and the item's access still decides who reads it.

**Left out:** library-wide search outside an assistant; versions of library
items beyond what each assistant's approved version freezes.

## 5. Use-case packs

**What:** ready-made assistants with demo documents, an eval suite, and now
playbooks: a governed general **Company Assistant**, **HR Policies
(confidential)**, **Compliance and Policy Guidance**, and a **Support Agent
Copilot**. Each is created through the same services a builder's clicks use.

**Decisions:**
- Written for an Indian company (rupees, Indian holidays and leave rules),
  fictional throughout, and each pack's eval suite passes on its own
  documents.
- The HR pack's policies are for everyone, as such policies usually are;
  its description says to restrict them to a group if yours aren't. The
  research's "confidential mode" (only HR leads reading its conversations)
  is a platform feature not built here.

**Left out:** pack-specific database or HTTP connections (they need the
company's own systems).
