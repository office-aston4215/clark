# How Clark works

The ideas behind Clark, what was measured and where it falls short. No code is needed to follow this page. The same story
in the code, with files and ports, is in [architecture.md](architecture.md).

## The idea

Work that outlasts a conversation takes three things:

1. **The state of the work survives a crash.**
2. **An Agent can start without being asked.**
3. **An Agent can use apps that offer no API**, through the screen, as a person does.

## Words used in these documents

| Word | Meaning |
|---|---|
| Owner | The one person a Clark serves |
| Main PC, Main Computer | The Windows PC on which Clark runs. The apps say Main PC |
| Agent | A process with its own instructions, model and permissions |
| Core | The Agent that talks to the owner. The others get work from it, from triggers and from each other |
| Trigger | What wakes an Agent: a schedule, an email, a calendar change, a file, a webhook |
| Task | One piece of work of one Agent |
| Device | A computer, phone or watch the owner signed in on |
| Tunnel | The connection through Cloudflare by which devices reach the Main PC |

## The parts

```mermaid
flowchart TB
  subgraph devices[Your devices]
    win[Windows app]
    phone[Android phone]
    watch[Wear OS watch]
  end
  subgraph pc[Your Main PC]
    entry[Ways in: app server, device link, triggers]
    db[(Postgres: messages, events, tasks, memories, settings, audit log)]
    agents[Agents: Core and others, one process each]
    tools[Voice, memory, browser, screen control, MCP servers]
  end
  subgraph out[Outside]
    models[Claude, ChatGPT, Gemini]
    google[Gmail, Calendar, Drive]
    web[Websites]
  end
  devices -->|tunnel, after a sign-in with a second factor| entry
  entry <--> db
  db <--> agents
  agents --> tools
  agents --> models
  tools --> google & web
```

- A **supervisor** starts, watches and restarts every process.
- **The database is the source of truth.** Agents hand work to each other as rows, not as calls. A notification only
  wakes the reader. It then reads the rows, and reads them again every 30 seconds in case a notification was lost.
- On the Main PC itself, the Windows app connects without the tunnel.
- Only the Main PC talks to the models. Cloud speech is the exception: a device reaches it directly, with a token that
  expires.

## From an event to a finished task

A crash at any step loses nothing:

| Step | What happens | After a crash here |
|---|---|---|
| Event | It is stored under a key that names the occurrence | It is written again, and the key drops the copy |
| Task | The Agent wakes and claims it | The row stays and is read again within 30 seconds |
| Work | Each action is recorded before and after it runs | The task opens again. An action that was cut off counts as "may have happened": the Agent is told, and nothing repeats it blindly |
| Result | It is saved in one transaction with its messages | All of it is saved, or none |

## Using a screen

Clark works in small steps and looks again after each:

1. **Read** the elements on the screen, and a screenshot when they are too few.
2. **Decide**: a model answers with the next few actions, or ends the task.
3. **Act** in order, and stop at the first action that fails.

One task holds a device at a time, and an Agent can hold several devices at once. If you are using the device, you get
three seconds' notice. Your key and the emergency stop end it at any point.

## Memory

Memory holds only what is written to it on purpose. A search looks in four ways, because each can find what the others
miss: by **words**, by **spelling** (Korean word endings differ), by **meaning** (vectors from bge-m3), and by the
**graph** of what is linked to the people and things that were found. The results are merged by rank. A reranker
(bge-reranker-v2-m3) then reads the best 20 against the question and orders them again. An Agent gets only the memories
it may see.

## Results

Two parts were measured, both on one PC, in December 2026.

### Finding a memory

The test set has 2,000 made-up memories, 50 documents and 320 questions in Korean and English. The scores cover the 300
questions that have an answer (December 9, 2026). nDCG@10 is a ranking score: higher is better, and 1 is perfect.

| Method | nDCG@10 | nDCG@10 of the 50 that join several memories | Recall@10 | Median time |
|---|---|---|---|---|
| Earlier prototype | 0.484 | 0.202 | 0.607 | 180 ms |
| Words and vectors | 0.571 | 0.229 | 0.735 | 90 ms |
| With the graph | 0.558 | 0.411 | 0.728 | 119 ms |
| With the reranker | 0.756 | 0.330 | 0.800 | 884 ms |
| **With both, as in Clark** | **0.760** | **0.411** | **0.808** | **813 ms** |

The reranker brings most of the gain and most of the delay. The graph helps questions that join several memories, and
makes no clear difference overall. Building that graph is the weak part: of the relations a model extracted from 100
memories, about 5% matched the reference. The reference is sparse, so this understates the quality, but it is low.

### Answering by voice

Ten short Korean questions were played into one phone, and timed from the end of the question to the first sound of the
answer. Each row is ten trials with Claude Opus (December 14, 2026).

| Recognition | Speech | Median | 90th percentile |
|---|---|---|---|
| Cloud | Cloud | 2.6 s | 3.0 s |
| Cloud | Local | 2.9 s | 3.1 s |
| Local | Cloud | 2.9 s | 3.3 s |
| Local | Local | 3.1 s | 3.2 s |

About 1.6 seconds of each answer went to the model's turn. The test had no room noise and no natural pauses. Changes made
since then have not been measured the same way.

### Not measured

How often Clark completes a task on a screen. A benchmark of ten tasks on the PC and the phone is written
(`bench/device_bench.py`), but it has no valid results yet, so Clark makes no claim about success rates.

## Known limits

- **Prompt injection is not solved.** An Agent that reads outside text and can also send or change things may be talked
  into it.
- **The browser does not ask.** It is signed in as you, and submits a form without approval unless you require it.
- **A shell has no sandbox.** An Agent allowed to run commands can do whatever your Windows account can. Four of the
  ready-made Agents are allowed to once they are switched on.
- **The processes are not isolated from each other.** By default they share full access to the database.
- **Remote traffic can be read where the tunnel ends**, except passwords and keys typed in the app.
- **The evidence is narrow.** One developer, one PC, one phone and made-up memories. There has been no user study.

[security.md](security.md) has the details and what guards each boundary.

## Who made what

Clark is a one-person project of Aston4215. This version was started in December 2026, after an earlier prototype. The
owner set the requirements, chose between the designs and ran the tests on their own devices. The code was written with
Claude, which is credited as co-author on most commits. The reasons are kept in [decisions.md](decisions.md), with the
options that were rejected.

Clark trains no model of its own. It builds on Postgres and Supabase, Playwright, bge-m3 and bge-reranker-v2-m3 for
memory, Whisper and Supertonic for local speech, and the models its owner connects.
