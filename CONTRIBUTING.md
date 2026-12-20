# Team workflow

Branch from updated main. Keep changes small. Include test commands, actual results, redacted evidence and remaining limitations in each pull request.

| Owner | First branch | Scope | Reviewer |
|---|---|---|---|
| Yash | feat/foundation | API contracts, identity and database | Deven |
| Deven | feat/vector-search | Retrieval, grouping, MCP | Yash |
| Raj | feat/speech-data | Speech, prediction, automation | Yash |
| Haroon | feat/citizen-ui | React, accessibility, QA | Raj and Yash |

Yash coordinates changes to shared schemas and Compose. Start branches when work begins. Keep unrelated edits, raw audio, credentials, provider exports and private traces out of commits. Use a private remote for team collaboration.
