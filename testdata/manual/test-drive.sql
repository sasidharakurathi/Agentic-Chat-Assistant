-- Test data for docs/TEST_DRIVE.md, on the dev stack's Postgres (localhost:45432),
-- which the production stack reaches as host.docker.internal. Safe to re-run: it
-- rebuilds both databases' tables and resets their rows.
--
--   Get-Content testdata\manual\test-drive.sql | docker compose exec -T postgres psql -U app -d app
--
-- hr_demo   leave balances, one row per person, with row-level security: the reader
--           role sees only the row whose email is the person asking.
-- helpdesk  tickets and access requests for Pat and Sam, for the IT helpdesk
--           sample's actions (read, the asker confirms, an approver decides).

SELECT 'CREATE DATABASE hr_demo' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'hr_demo')\gexec
SELECT 'CREATE DATABASE helpdesk' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'helpdesk')\gexec

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'leave_reader') THEN
    CREATE ROLE leave_reader LOGIN PASSWORD 'leave_reader';
  END IF;
END $$;

\c hr_demo
DROP TABLE IF EXISTS leave_balances;
CREATE TABLE leave_balances (
    email TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    annual_days_left INTEGER NOT NULL,
    sick_days_left INTEGER NOT NULL
);
INSERT INTO leave_balances VALUES
    ('pat@acme.example', 'Pat Lee', 14, 9),
    ('sam@acme.example', 'Sam Ortiz', 6, 12),
    ('hana@acme.example', 'Hana Kim', 18, 10),
    ('sasha@acme.example', 'Sasha Rao', 11, 7);
ALTER TABLE leave_balances ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_rows ON leave_balances FOR SELECT
    USING (email = current_setting('app.asker_email', true));
GRANT CONNECT ON DATABASE hr_demo TO leave_reader;
GRANT USAGE ON SCHEMA public TO leave_reader;
GRANT SELECT ON leave_balances TO leave_reader;

\c helpdesk
DROP TABLE IF EXISTS tickets, access_requests;
CREATE TABLE tickets (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    priority TEXT NOT NULL DEFAULT 'P3',
    requester_email TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE access_requests (
    id SERIAL PRIMARY KEY,
    app TEXT NOT NULL,
    reason TEXT,
    requester_email TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting for manager',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO tickets (title, status, priority, requester_email) VALUES
    ('VPN drops every hour', 'open', 'P2', 'pat@acme.example'),
    ('Laptop fan very loud', 'in progress', 'P3', 'pat@acme.example'),
    ('Need a second monitor', 'closed', 'P3', 'pat@acme.example'),
    ('Printer jams on the 2nd floor', 'open', 'P3', 'sam@acme.example'),
    ('Outlook keeps asking for my password', 'open', 'P2', 'sam@acme.example');
