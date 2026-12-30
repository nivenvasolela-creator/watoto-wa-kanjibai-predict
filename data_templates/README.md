# Data templates

These CSV templates define the minimum starting fields for historical ingestion. Keep original provider IDs and add a separate canonical ID mapping table in production. Dates must be ISO-8601 with timezone (`2026-12-29T14:30:00Z`). Do not backfill `captured_at` with the kickoff or final-result time. Missing values should be empty/null, not zero.
