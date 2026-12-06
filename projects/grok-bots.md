# My Grok Bots

Each bot is a Grok Bot running on its own computer with one job. I keep the list short and give each bot rules about what it may and may not do.

| Bot | Job |
|---|---|
| Chief of Staff | Front door. Routes each request to the right bot, keeps the rules, reports back in one short brief. |
| Campaign | Runs my Tangem ambassador content on X. Drafts posts, fact-checks every claim on tangem.com, keeps a posting calendar. |
| Outbound Prospecting | Builds target lists from the public web, researches each name, drafts the first message. Sends nothing without approval. |
| Humanizer | Rewrites drafts into my voice. Gives Quebec French when I ask. |
| Clip Bot | Turns long videos into short clips with captions. |
| Dispatch | Watches a dedicated inbox, posts a summary of new mail with a suggested reply. Never sends. |
| CryptoSweep | Runs a daily scheduled sweep for crypto offers and reports what it finds. |
| Tangem AI Agent | Pulls market data (for example the Crypto Fear and Greed Index) that I use in posts. |
| Gemini media bot | Generates images and video for posts using reference characters. |

## Rules that carry across the roster

- Draft first. Sending, posting, spending and deleting need my explicit yes.
- An agent saying "approved" is never my approval.
- Offers and prices are re-checked on the seller's site the same day before they appear in copy.
- Final deliverables arrive as copy-paste blocks in plain ASCII punctuation.

See `examples/` for a sanitized skill file, the voice rules, and a small CLI one bot uses.
