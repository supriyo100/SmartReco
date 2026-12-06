-- Runs once, on the first start of an empty data volume.
-- App database (POSTGRES_DB) gets pgvector; tests and Langfuse get their own databases.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE DATABASE smartreco_test;
CREATE DATABASE langfuse;
\connect smartreco_test
CREATE EXTENSION IF NOT EXISTS vector;
