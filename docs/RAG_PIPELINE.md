# RAG pipeline

## Extraction

Each loader in `app/rag/loaders.py` returns source units that remember their position.

| Format | Unit | Example locator |
|---|---|---|
| PDF | Page | `Page 2` |
| DOCX | Paragraph or table, with the nearest heading | `First week · About page 3 · Paragraphs 2–4` |
| Markdown | Heading section | `Travel · Lines 14–16` |
| TXT | Whole file, located by line | `Lines 1–8` |
| CSV | Row, written as `column: value` | `Rows 2–5` |
| Manual | Whole text, located by line | `Lines 1–3` |

DOCX files have no fixed pages. Word saves where its page breaks fell, so the page is given as "about"; files
without these marks only get paragraph numbers, which count non-empty paragraphs. CSV row numbers match a spreadsheet: the header is row 1.

Text is normalized to NFC with Unix line endings. Text files must be UTF-8; guessing an encoding could
corrupt text unnoticed. PDFs without text are reported as scanned, because OCR is not included.

## Chunking

`split_units()` in `app/rag/chunking.py` treats units in two ways:

- **Large units** (pages, sections, text files) go through LangChain's `RecursiveCharacterTextSplitter`,
  which prefers paragraph, line and sentence boundaries. Line numbers come from the chunk's offset.
- **Small units** (rows, paragraphs) are packed together until the chunk is full, never across headings.
  Overlap consists of whole units, so a repeated CSV row is still a complete row.

The defaults are 1,000 characters with an overlap of 200. The maximum is 4,000, or 2,000 for
`gemini-embedding-001`, so that chunks stay below the model's input limit even in scripts where a
character is about one token. Longer input could be cut off without an error.

## Embedding

| | Default |
|---|---|
| Model | `gemini-embedding-2` |
| Dimensions | 768 (128 to 3,072 possible) |
| Input limit | 8,192 tokens |

This model takes the task as part of the text instead of a `task_type` parameter. The formats come from
Google's documentation:

```text
title: none | text: {chunk}
task: search result | query: {question}
```

`gemini-embedding-001` still uses `task_type`, and the code supports both. All vectors are normalized to
length 1.

The **embedding fingerprint** is a hash of the model, the dimension and the version of the input format.
It is part of the collection name, so vectors that cannot be compared never share a collection.

Server errors (HTTP 5xx) are retried after 2 and 8 seconds while indexing, and once after one second for a
question. When Gemini reports a per-minute limit (HTTP 429), indexing waits as long as Google asks, up to
five times per batch of 50 chunks, and then continues with the same batch. A used-up daily quota fails at
once, because waiting does not help. The log names the quota that was reached.

Finished embeddings are saved in the table `cached_embedding`, 50 at a time. Retrying, restarting, reindexing
or editing a note therefore only sends chunks to Gemini whose text is new. The saved vectors belong to one
document: they are deleted with it, and those that the current version does not use are dropped.

## Retrieval

1. **Query.** A short follow-up such as "And for contractors?" is searched together with the previous
   question, so that it finds the right topic. A complete question, including an unrelated one, is
   searched on its own. Earlier answers are never used for searching.
2. **Candidates.** Three times as many hits as needed are requested, by cosine distance.
3. **Relevance.** Hits farther than `RETRIEVAL_MAX_DISTANCE` (0.35 by default) are dropped. Vector
   search always returns a nearest neighbour, even for an unrelated question. The default was measured
   with `gemini-embedding-2` on 2026-12-31: related questions scored about 0.11 to 0.29, unrelated ones
   0.37 and above.
4. **Verification.** The database drops hits from deleted items, old revisions or other indexes, and
   supplies the text. The copy in the vector store is not used.
5. **Selection.** Identical passages are merged. Passages are added in order until the configured number
   or `MAX_CONTEXT_CHARS` is reached.

If nothing relevant remains, the application answers with a fixed, polite refusal and does not call the
chat model. If passages are found but they still do not answer the question, the model is instructed to
decline in the same way and not to use general knowledge. A greeting such as "hi" is answered with a
short invitation to ask about the documents, without searching the index.

## Grounding and answers

The default prompt in `app/rag/prompts.py` allows only the supplied passages as evidence and asks for a
refusal when they are not sufficient. Settings > Answers shows that prompt and can save a replacement.
Chat uses the saved prompt when one exists. Earlier answers are included for context, without their
citation numbers, because those referred to other passages.

- If retrieval finds nothing relevant, the application answers with a fixed text and does not call the chat model.
- The chat page shows a simple reply. Citation labels are removed from the saved answer.
- Title, location and excerpt still come from the database and are kept with the message.
- The knowledge page preview is where you can read the extracted document text.

A grounded answer can still misread a passage. The knowledge preview is the place to check the source text.

## When something fails

| Situation | Result |
|---|---|
| Unreadable, protected or scanned file | Item `failed` with the reason |
| Gemini or the vector store fails while indexing | Item `failed`; written vectors removed; retry in the library |
| The same during a reindex | As above, and the previous version stays searchable |
| Normal shutdown while indexing | Indexing starts again at the next start |
| Crash while indexing | Item `failed` and can be retried; waiting items continue |
| Vectors cannot be deleted | Item is hidden from chat at once and shows "Deletion failed"; delete it again to retry |
| Gemini fails before the first word | Answer saved as `failed` |
| Gemini fails, is stopped or reaches its length limit later | Text so far saved as `partial` |

An answer that has begun is never retried automatically, because its text might change. Ask again instead.
Unfinished answers are left out of the context of later questions.
