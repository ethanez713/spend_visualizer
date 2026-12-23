# Why the local LLM reviewer is off by default

`qwen2.5:7b` (Ollama, `temperature=0`, one row per call) reviewed a real store and flagged
every row whose category it would change. A person then judged each flag. This measures the
precision of its flags, not its accuracy overall: the mechanical rules settle most rows, and
the model only ever suggests.

| Outcome of a flag | Share |
|---|---|
| Suggestion applied | 23% |
| The model was also wrong; a third category was chosen | 16% |
| Existing category kept | 54% |
| Genuinely ambiguous | 7% |

What the wrong flags had in common:

- **It reads Plaid's amount sign backwards.** A positive amount is money leaving the account,
  yet it called outgoing payments income "because the amount is positive". This was the largest
  single cause, and stating the convention in the prompt did not reliably fix it.
- **It demotes food merchants to "restaurant".** Coffee shops, fast food and groceries were
  relabelled on the merchant name alone. Most of these moves stay inside `FOOD_AND_DRINK`, so
  they change no tier-1 total and still cost a review.
- **Its confidence carries no signal.** Suggestions it rated HIGH were wrong 76% of the time,
  no better than the rest.

What the design does about it:

- The model is off by default (`config.LLM_ENABLED_BY_DEFAULT`). The periodic review is the
  [Claude audit ritual](plaid_category_transformer/README.md#claude-audit-ritual) instead.
- With `--llm` it can only flag (`config.LLM_AUTHORITY = "flag"`), and nothing is gated on its
  confidence.
- A deterministic guard (`authority.sign_violation` over `config.INFLOW_PRIMARIES`) drops any
  money-in category suggested for an outgoing amount, from any source. The reverse is allowed
  on purpose: a refund keeps its merchant's spend category.
- A suggestion that keeps the tier-1 category is not flagged
  (`config.FLAG_INTRA_PRIMARY_LATERALS`).

A replacement model earns its place by raising the 23% well past half on the same kind of
review, with no sign errors reaching the guard.
