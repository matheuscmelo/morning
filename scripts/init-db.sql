-- Morning Tea Database Initialization
-- This script runs on first database creation

-- Enable useful extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";  -- For text search

-- Create indexes for common queries (if not using Alembic migrations)
-- Note: These are also defined in the SQLAlchemy models

-- Grant permissions (if needed for specific users)
-- GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO morning_tea_app;
