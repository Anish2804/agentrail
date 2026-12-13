-- AgentRail Postgres bootstrap (runs once on an empty volume).
-- Tables are NOT created here: the schema is owned by Alembic migrations (infra/migrations, Phase 4+).
CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- gen_random_uuid() for UUID primary keys
CREATE EXTENSION IF NOT EXISTS citext;     -- case-insensitive addresses/emails where needed
