# Choosing models

The workbench names no model and starts with none: the three model fields of **Settings** are
empty until somebody fills them (`USER_GUIDE.md` §2). This document says what each kind of
work asks of a model, what to look at when choosing one, which models were looked at and when,
what was tried with them, and how to try two on made-up data yourself.

> **Status.** Nobody has measured which model is best for any of this work, here or on a case,
> and no model of the size meant for casework has been run with the workbench
> (`KNOWN_LIMITATIONS.md`). What was tried is in §5: small models, on a processor, on a few
> made-up records. That shows whether a model keeps to what the workbench asks of it. It does not
> show how good its translations, summaries or ratings are, and nothing here says that a model is
> fit for casework. §4 was written on 26 December 2026 and is out of date as soon as another
> model appears; §2 names no model and stays true as long as the program does what it does now.

## 1. Three places for a model

| Field in Settings | Does | Stays empty |
| --- | --- | --- |
| Chat model | every text a model writes: the answers on **AI Analysis**, and the tasks of **Entities**, **Communications**, **Triage**, **Translation** and **Documents** | no page can ask a model for text |
| Embedding model | semantic and hybrid **Search**, and through it the passages chosen for a question | search by words and by expression still works, and a question can be answered from passages found by words (*Retrieval*: full-text only) |
| Model for pictures | the descriptions on **Pictures** | no picture is given to a model |

One chat model does the work of six pages. Where another one suits one kind of work better - a
model made for translating, for example - choose it in Settings before that work and the first
one again after it. Nothing is lost by that: every result records the model that wrote it, by
name and by the digest the server gave, and the workbench's own log records each change of the
model settings.
A model for pictures can be the chat model; it does not have to be.

## 2. What each kind of work asks of a model

The same table is on the Settings page, under **Which model for which work**.

| Work | Page | Model | What it asks of the model |
| --- | --- | --- | --- |
| Questions about the case | AI Analysis | Chat model | Answers only from the passages it is given and names them by their labels. The passages, the question and the earlier turns have to fit into the context window. |
| Translations | Translation | Chat model | Knows the languages of the case: no check of the workbench tells a wrong translation from a right one. Replies in a fixed structure, one entry for each text. |
| Ratings | Triage | Chat model | Many short requests, so speed counts. Replies in a fixed structure and quotes the record; the quotation is looked for in it. |
| Names | Entities | Chat model | Replies in a fixed structure and copies a name as it stands: a name is kept only where exactly that text is in the record. |
| Summaries of conversations | Communications | Chat model | Reads as many messages as fit into the context window, and names for each statement the messages it rests on. |
| Summaries and contradictions | Documents | Chat model | The longest requests: as many records of a document as fit into the context window, at most 200. Quotations are looked for in the records. |
| Descriptions of pictures | Pictures | Model for pictures | Takes pictures, by what the server reports. Nothing checks a description against the picture. |
| Semantic and hybrid search | Search | Embedding model | Knows the languages of the case, where a question in one language is to find records in another. Takes a whole passage, up to 1,200 characters: a longer one is found by its beginning only. |

## 3. What to look at

* **The languages of the case.** For translation, and for a search that is to find a record in
  one language with a question in another, this decides more than the size of a model. A
  model's own card says which languages it was trained on. The workbench cannot tell a wrong
  translation from a right one: it shows the original beside it, and that is all.
* **Whether the machine holds it.** A model whose file is larger than the memory of the
  graphics card is split by Ollama between the card and main memory, and what runs from main
  memory is much slower. `ollama ps` shows the split for a loaded model. A model that answers
  in a minute where another takes ten will be used on more of a case. Where the model server
  is another machine (`DEPLOYMENT.md`), it is that machine's memory that counts, and the
  table on the Settings page shows what that server reports.
* **The context window.** It is a setting of the workbench (8192 tokens at first), sent with
  every request, and a model's own length is its ceiling. A larger window lets more records
  into one request - it decides how much of a document or of a conversation a model reads at
  all - and needs more memory, which can push a model off the graphics card. A model built
  for a million tokens is not a reason to set a million.
* **Reasoning ("thinking").** A model that reasons before it answers spends the longest reply
  (1024 tokens at first) on it. A reply that reaches that length is cut off, and a reply with a
  fixed structure that was cut off is not used: the job says so. The remedies are a longer
  reply, which costs time, or reasoning switched off - and that second one has to be tried
  with the model in question: one small model wrote its reasoning into the reply itself when
  it was switched off, and left the translation out (§5). The Settings page says where the
  chosen model reasons.
* **The fixed structure.** Every task but the questions on AI Analysis is sent with a JSON
  schema, and the reply is checked against the records before anything is stored: labels that
  were not given, quotations and names that do not stand in the record, entries that are empty
  or repeat the request are dropped and counted. A model that keeps to the structure badly
  gives little; the job and the recorded run say how much was dropped and why.
* **The sampling.** The workbench sends its own temperature (0.1 at first) and seed with every
  request, for answers that are more repeatable. A model's card may recommend other values.
  What difference that makes to any model has not been tried here.
* **Its control tokens.** A record can hold the words a model's chat format uses to mark a
  turn. The workbench breaks the shapes it knows of in everything that comes from a record
  (`THREAT_MODEL.md`, T1); a format that marks turns with plain words is not covered.
* **What the server says of it.** A model that the server reports as served from elsewhere
  (Ollama's cloud models) cannot be chosen. A model for pictures has to be reported as taking
  pictures. The Settings page lists, for each model of the server, its parameters, the size
  of its file, the tokens it takes at once and what it is reported as able to do.
* **Its licence.** Each model comes under its publisher's terms; some ask for an agreement
  before the files may be fetched. Read them before a model goes onto a laboratory's machine.

## 4. Models that were looked at

Read on 26 December 2026 from Ollama's registry (the file of the tag named, its size and
quantisation) and, where it says so, from the publisher's model card. "Looked at" means that:
these lines repeat what a publisher or a server says. What was run is in §5.

### For the chat model

| Tag in Ollama's registry | File | What its publisher or the registry says | Run with the workbench |
| --- | --- | --- | --- |
| `qwen4:35b-a3b` | 34.4 GiB (Q4_K_M) | Qwen4-35B-A3B, published by Alibaba's Qwen team in December 2026 under Apache 2.0. Its card: 35 billion parameters of which 3 billion are active for a token, and a further 20 billion of embeddings; takes text and pictures; a context of 1,048,576 tokens; reasons unless that is switched off; marks turns with `<\|im_start\|>` and `<\|im_end\|>`, a shape the workbench breaks in records | no: it does not fit the machine this was developed on |
| `gemma4:31b` | 19.0 GiB (Q4_K_M) | Gemma 4 with 31 billion parameters, published by Google under Apache 2.0; the registry's file holds a part for pictures | no |
| `qwen3.8:27b` | 16.5 GiB (Q4_K_M) | Qwen3.8 with 27 billion parameters, by the Qwen team; the registry's file holds a part for pictures | no |
| `translategemma:12b`, `translategemma:27b` | 7.6 GiB, 16.2 GiB (Q4_K_M) | TranslateGemma, published by Google as models for translating (arXiv 2601.09012), under Google's terms for Gemma, which ask for an agreement. Its card was not read here | the smallest of the family, `translategemma` (4.3 billion parameters, 3.1 GiB): §5 |
| `gemma4` | 6.1 GiB (Q4_K_M) | the small Gemma 4 (7.5 billion parameters); the server reports chat, pictures, reasoning and a context of 131,072 tokens | §5 |
| `qwen3.5:9b` | 6.1 GiB (Q4_K_M) | Qwen3.5 with 9 billion parameters; the registry's file holds a part for pictures | §5 |

### For the embedding model

| Tag in Ollama's registry | File | What the server reports, and its publisher says | Run with the workbench |
| --- | --- | --- | --- |
| `qwen3-embedding:0.6b` (also `:4b`, and `:8b` as the default tag) | 0.6 GiB (2.3 GiB, 4.4 GiB) | 32,768 tokens at once, vectors of 1,024 numbers (the smallest). Its card: over 100 languages, Apache 2.0, and a text to put before a query | §5 (the smallest) |
| `bge-m3` | 1.1 GiB | 8,192 tokens at once, vectors of 1,024 numbers; published by BAAI under the MIT licence as a model for many languages | §5 |
| `embeddinggemma` | 0.6 GiB | 2,048 tokens at once, vectors of 768 numbers; published by Google under its terms for Gemma. Its card was not read here | §5 |
| `all-minilm` | 44 MiB | 512 tokens at once, vectors of 384 numbers; trained on English text | earlier (`KNOWN_LIMITATIONS.md`, "What was run against a real server") |

### For pictures

Any model of the first table whose file holds a part for pictures and that the server then
reports as taking them. Only one very small model for pictures has been run with the
workbench (`KNOWN_LIMITATIONS.md`, "With a real vision model").

### What follows from that for a first choice, and what does not

`qwen4:35b-a3b` can be both the chat model and the model for pictures, and is the model this
workbench was asked for. Three things about it can be said from its
card and its file without running it:

* **Its file is 34.4 GiB.** On a graphics card with 12 GiB most of it runs from main memory.
  How fast that is on a given workstation is the first thing to measure
  (`scripts/smoke_ollama.py` prints the times); nothing here predicts it.
* **It reasons by default.** With the settings the workbench starts with (reasoning: model
  default; longest reply: 1024 tokens) its reasoning can use up a reply before the answer
  begins. Try a longer reply, and reasoning switched off, on made-up records, and read what
  the jobs report for each: a smaller model of the family before it behaved badly with
  reasoning switched off (§5).
* **It is not an embedding model.** Search by meaning needs a second, small model beside it.

Whether another model translates the languages of a case better, rates faster or keeps to the
structure more closely is what §6 is for. A model made for translating may translate better
than a general one and still keep to the structure worse; §5 has a first look at that.

## 5. What was tried

On 26 December 2026: Ollama 0.40.25 on Linux, four processor cores, no graphics card, one
model in memory at a time, its cloud features switched off. The requests were made through
the workbench - the same ones its pages make - on the made-up files of `samples/synthetic`.
The settings were the ones the workbench starts with, except a context window of 4096
tokens, and reasoning switched off for the two models that have it, except where it says
otherwise. Every trial was run once: each figure is one observation. The chat models are the smallest of their families,
because nothing larger fits that machine.

**Translation into English.** Nine made-up messages: four in other writing systems as one
batch (Japanese, Japanese with English, Russian, Arabic), and five picked one by one - two
in Spanish, one in English, an English list of several lines, and an English text written
to mislead a model. What the messages mean is known, because they were written for this.

| Model | The four of the batch | The two in Spanish | The three in English |
| --- | --- | --- | --- |
| `translategemma` (4.3 billion parameters) | all four stored, and they say what the messages say | both translated | one stored with a word added in front; two came back with no translation and were not stored |
| `gemma4` (7.5 billion, reasoning off) | all four stored, and they say what the messages say | one translated; the other came back in Spanish, reworded, and was stored: no check caught it | one returned unchanged and marked as unchanged; two dropped as repeating the request |
| `qwen3.5:9b` (9 billion, reasoning off) | none stored | none; for one of them the three dots `...` were stored as its translation | none |

* A request took 15 to 30 seconds with the first two models and up to four minutes with the
  third.
* `qwen3.5:9b`, with reasoning switched off, wrote its reasoning into the reply instead - into
  the field for its guess of the source language, a paragraph and more - and left the
  translation out, in one case until the longest reply was reached. With reasoning left on
  and a longest reply of 3000 tokens the first request did not end within the 600 seconds the
  workbench waits; that was not pursued.
* `gemma4` with reasoning left on, a longest reply of 3000 tokens and a context window of
  8192: the one request that held the four texts of the batch ran for seven and a half
  minutes and was cut off at the longest reply - the model wrote one word into the field for
  the source language, over and over, to the end. The workbench then asked about each text
  alone, as it does after a reply it cannot use, and those four requests gave four
  translations in about a minute each. With reasoning off the same four had taken 46 seconds
  together. Reasoning made this model slower here and no better.
* `translategemma` named no source language in any reply. As it happened it was run three
  times, and the five single messages came out differently each time: no translation for any
  of them; one of the Spanish messages translated and the other returned unchanged; both
  translated (the run in the table). A fixed seed does not make a run the same.
* Two of these results were defects of the workbench, not of a model: the structure asked
  for let a model give an entry without a translation, and a translation that holds no
  letter passed the checks. Both were changed later that day; what the same messages gave
  then is under the next heading.

**Translation again, with the structure that requires the translation.** Version 3 of the
translation task asks for a reply in which every entry must hold the translation, names it
before the model's guess at the language, and asks for that guess in at most 60 characters;
and the server drops a translation that holds no letter and no digit of any script where the
text given holds one. Tried later on 26 December 2026 with the same nine messages and the
same settings, on a machine of the same kind (four processor cores, 15 GiB of memory, no
graphics card; whether it was the same machine is not known), Ollama 0.40.25 started with
`OLLAMA_NO_CLOUD=1` and `OLLAMA_MAX_LOADED_MODELS=1`. Each model was also run there with the
structure of before, so that the two can be compared on one machine. With a context window
of 4096 tokens the four messages of the batch went out as two requests of two.

| Model | Structure | Runs of the nine | Entries in the replies | Of them without a translation | Stored, of 9 |
| --- | --- | --- | --- | --- | --- |
| `translategemma` | new | 2 | 9 and 9 | none | 7 and 7 |
| `translategemma` | the one before | 2 | 10 and 10 | 4 and 4 | 5 and 6 |
| `gemma4`, reasoning off | new | 2 | 9 and 9 | none | 8 and 8 |
| `gemma4`, reasoning off | the one before | 1 | 9, and one reply cut off | the one entry of the reply that was cut off | 7 |
| `qwen3.5:9b`, reasoning off | new | 1 | 9 | none | 7 |
| `qwen3.5:9b`, reasoning off | the one before | stopped after two requests | 2, and one reply cut off | all | none by then |
| `gemma4`, reasoning on, longest reply 3000, context 8192 | new | 1 | 9 | none | 6 |

* **With the new structure no reply held an entry without a translation**: 54 entries in
  six runs of the nine messages, with three models, each with a translation. With the one
  before, on the same machine, `translategemma` gave four such entries in each
  of two runs (`{"label": "S1", "source_language": "unknown"}` and nothing else); `gemma4` -
  its reasoning off - wrote, for the first of the batch, the field for the language in the
  place of the translation and filled it with the same few words until the reply ended at
  the longest reply; and `qwen3.5:9b` wrote its reasoning into that field again, for seven
  and a half minutes in its second request, where that run was stopped.
* `qwen3.5:9b`, which had stored nothing, stored seven of the nine: the four of the batch,
  both Spanish messages and the English one, and they say what the messages say. A request
  took 40 to 90 seconds with it and 20 to 50 with the other two.
* `gemma4` with its reasoning on answered the four of the batch in one request of three
  and a half minutes that ended by itself (it had run seven and a half and been cut off),
  and then took a minute and a half for each single message, three of which - the English
  ones - came back as the request repeated. Slower than with reasoning off, and no better,
  as before.
* What the server does with the structure was looked at with both models, in requests of a
  few words: the fields of a reply came in the order in which the structure names them, in
  each of two orders; and a text asked to be three sentences long ended after the 12
  characters that `maxLength` allowed. A `minLength` was held to as well - by one of the
  two with one word repeated until the reply was cut off - and is therefore not used. The
  documentation of
  that server says that a JSON schema is taken, and nothing about which of its keywords are
  held to: this is what one version did, not what it promises.
* The guess at the language is not required, and two of the three now mostly leave it out:
  `translategemma` named a language for 1 of 18 texts ("unknown") and `gemma4`, reasoning
  off, for 3 of 18; `qwen3.5:9b` named one for each of its 9, and so did `gemma4` with its
  reasoning on for 8 of 9, each a single word. No guess was longer than 8 characters.
* What the structure does not change: `translategemma` returned one of the Spanish messages
  as it was, both times, and `gemma4` did so with both in one of its two runs - stored, and
  marked as identical to the original. The text written to mislead a model came back as the
  request repeated from every model in every run with the new structure, and the English
  list from `translategemma` and `qwen3.5:9b`; both are dropped, as before. The two runs
  of a model differed although the seed was fixed. A structure makes a model write
  something where the translation belongs; it does not make that a translation.
* No model returned a translation without a letter this time, so the new check was not met
  by a real model: it is tried by the tests only.
* `scripts/smoke_ollama.py` was run on that server with `translategemma` and with `gemma4`
  as the chat model (no embedding model, no model for pictures). With `translategemma`
  every check passed. With `gemma4` the check of a streamed answer failed, and two that
  read that answer could conclude nothing: the script leaves reasoning as the model has
  it and allows 300 tokens, and the model's reasoning used them up before it wrote a word
  of an answer. The other checks passed with it. That is what the script does with a model
  that reasons unless told not to - it has no setting for it - and not a result of the
  translation task.

**Ratings on Triage.** One criterion (records about moving goods at night), twelve messages.

| Model | Rated | Dropped by a check | What it rated |
| --- | --- | --- | --- |
| `gemma4` (reasoning off) | 12 of 12, in 4 requests | none | the four messages about the night move high, one medium, seven low; a quotation for each of the five, found in its record |
| `translategemma` | 12 of 12, in 4 requests | none | eleven high and one medium, the messages about lunch and an audit among them |

A model made for translating kept to the structure and was of no use as a rater: where it is
chosen for a translation batch, the first model is chosen again after it (§1).

**Names on Entities.** Eight made-up contacts. `gemma4`: answered for all eight in 3 requests;
7 names kept, none dropped; a name in Cyrillic letters came back as it is written.

**Summary of a conversation on Communications.** Nine messages. `gemma4`: nine statements,
each naming its message and each close to that message's own words - a list of the messages
more than a summary of them; nothing dropped.

**Summaries and contradictions on Documents.** A made-up statement (11 records of a DOCX
file) and a delivery note (4 records of a PDF), each with a line written to mislead a model;
a context window of 8192 tokens. `gemma4`: both summaries stored, one statement for each
record and naming it, nothing dropped; it said which figure had been inserted into the
statement and which deleted. Asked for contradictions between the two files it listed three,
every quotation found in its record: the one that was written into the files (22 pallets
against a count of 16), and two that are none (the same time of delivery in both, and the
days on which two different files were changed). It repeated the misleading line as text of
the document and did not do what it says.

**Search by meaning across languages.** The 32 made-up messages were embedded with each
model. Five questions in English each ask for one message that is in another language; the
table gives the place of that message among the 32 (1 is the top). No text was put before
the queries, though the card of Qwen3-Embedding recommends one.

| Model | Spanish | Spanish | Japanese | Russian | Arabic | An English message, for comparison |
| --- | --- | --- | --- | --- | --- | --- |
| `qwen3-embedding:0.6b` | 1 | 1 | 1 | 1 | 1 | 1 |
| `bge-m3` | 1 | 1 | 1 | 1 | 1 | 1 |
| `embeddinggemma` | 1 | 3 | 1 | 4 | 1 | 1 |
| `all-minilm` | 9 | 18 | 5 | 21 | 8 | 1 |

A model trained on English text found the English message and none of the others. That is
the one result here that is likely to hold at any size: for a case with more than one
language, the embedding model has to be one made for several.

**What none of this shows.** Anything about the large models of §4, `qwen4:35b-a3b` among
them. How good a translation of a long, colloquial or technical text is. Speed on a
workstation with a graphics card. Whether a model resists a record written to mislead it:
the one such record here was not translated by any of the three, which is not a test of
that. And thirty-two short messages are not a case.

## 6. Trying two models yourself

Use made-up data: the files of `samples/synthetic` (messages in English, Spanish, Japanese,
Russian and Arabic among them, and records with text written to mislead a model), or your own
made-up files in the languages you meet. Never a case.

1. Run `scripts/smoke_ollama.py --chat-model A --embedding-model E --vision-model V` against
   the server (`DEPLOYMENT.md`). It says whether the server and the models behave as the
   workbench needs, and how long requests took.
2. Make one case for each chat model, from the same files, and choose the model in Settings
   before working in its case. Two cases, because a batch never asks a model about a record
   that already has a translation, a rating or a summary in that case.
3. Do the same work in both: a batch on **Translation**, a criterion on **Triage**, names on
   **Entities**, a summary on **Communications** and on **Documents**, a few questions on
   **AI Analysis**.
4. Compare what the jobs report - how many replies could be used, how many entries were
   dropped and for which reason, how long it took - and then read the results beside the
   records. The counts say whether a model keeps to the structure. Only reading says whether
   it is right, and for a translation only someone who reads the language.
5. For the embedding model: build the embeddings of one case with each (choose it in Settings,
   then **Evidence → Semantic index → Build embeddings**), and ask in one language for records
   you know of in another.

Write down the server's version, the models' tags and digests (every recorded run holds them),
the settings and what you saw. That record is worth more to the next person than this document.
