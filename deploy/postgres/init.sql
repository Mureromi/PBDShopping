-- Enable required PostgreSQL extensions on initial database creation.
-- Note: Alembic migration b7c9e2f4a108 also runs CREATE EXTENSION IF NOT EXISTS
-- so bare databases created without this init script remain self-initializing.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
