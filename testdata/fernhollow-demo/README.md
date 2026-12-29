# Fernhollow Outfitters demo corpus

**A demo, not real data.** Fernhollow Outfitters is a made-up outdoor-gear retailer. Every document, team, system, price and email address here is invented. Emails use the reserved `example` domain.

The corpus was written for the KG-0 measurement in [docs/research/knowledge-graphs.md](../../docs/research/knowledge-graphs.md): do our assistants answer questions that join two documents, or would a knowledge graph help? It also serves as material for the brag video.

## What's here

- `documents/`: 16 short Customer Care documents. Each file's first heading is its source name: Refund policy, Returns authorisation form, Warranty policy, Teams and contacts, and so on.
- `cases.json`: 150 eval cases in the import format, 25 of each kind of question:

| Kind           | What it tests                                                                                                                                                                                                           |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `single_fact`  | One passage answers it.                                                                                                                                                                                                 |
| `multi_hop`    | The answer joins two documents, through something one names and the other explains. For example, the Refund policy says a late return needs a returns authorisation form, and the form's page says who checks the item. |
| `comparison`   | Two things side by side, or what changed and when. The Policy change log carries the dates.                                                                                                                             |
| `entity`       | Everything about one team, system or product, which several documents mention.                                                                                                                                          |
| `themes`       | A question whose answer is spread across the corpus.                                                                                                                                                                    |
| `unanswerable` | Nothing in the corpus answers it. The assistant should say so and not guess.                                                                                                                                            |

Each answerable case names the sources it needs in `relevant_sources`, has a short reference answer for the judge, requires a `kb_search` call and a citation, and may require a key phrase. A multi-hop case lists both of its documents, so "found every source" is true only when the answer found both.

## Using it

1. Create an assistant with the knowledge base on.
2. Add each document as a pasted-text source, named by its first heading.
3. In the Evals view, create a suite and use **Import a file** with `cases.json`.
4. Run the suite.

A full run asks 150 real questions. On Sonnet 5.5 at medium effort, with the Opus 5.5 judge, expect roughly $8 to $15. Set a builder budget first.

## Writing more cases

Keep each kind at 25 cases or more, so runs compare it between versions. Name sources exactly as their headings. For a multi-hop case, check that neither document answers the question alone.
