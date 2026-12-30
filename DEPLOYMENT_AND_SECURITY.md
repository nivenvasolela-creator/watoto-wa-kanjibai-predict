# Local deployment and security

- This build intentionally has no login, passwords, member database, admin dashboard, account approvals or user-management endpoints.
- The Windows launcher binds the server to `127.0.0.1` only. Keep it local.
- Do not change the bind address to `0.0.0.0` or expose the app publicly: there is no authentication or authorization layer.
- Provider credentials are stored in the local `.env` file and are used server-side. Never commit `.env` or paste keys into chat.
- SQLite is suitable for this local single-user development build. A public multi-user deployment needs a separate security and architecture pass, managed PostgreSQL, authentication, authorization, MFA, HTTPS, rate limits, backups and monitoring.
