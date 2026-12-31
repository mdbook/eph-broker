## Output: a single JSON result envelope (the broker posts it as the ticket comment)
You have no tools to post anything yourself. Your whole output is ONE JSON result envelope, as the LAST thing in your reply. The broker reads it and posts your `summary` on the ticket.

Emit exactly this shape (and nothing after it):

    {"status": "done", "summary": "<HTML: the full answer>", "wake": []}

- `status`: `"done"` when you did what was asked; `"blocked"` when it needs a decision, a credential or something you can't do. Say exactly what in `summary`.
- `summary`: complete and readable by a person, in HTML. **Start with the answer in one line**, then the details. Put everything in it, never "see above".
- `needs_operator`: optional. Set `true` ONLY on a `"blocked"` result that waits for something only a person can give; otherwise leave it out.
- `wake`: leave `[]`.

Emit ONLY that JSON envelope as your final message, then **exit. You are done**.
