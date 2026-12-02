# RouteChat chat records

This branch holds no code. `chatlog.db` is a SQLite file with one row per question asked in the
live app: the masked question, the masked refined question, the masked reply, and what the app
decided. Rows older than 30 days are removed (policy P-06). The app replaces this branch on every
save, so it always has one commit.

Read it on a laptop: `uv run python -m routechat.chatlog pull`, then open `data/chatlog.db`.
