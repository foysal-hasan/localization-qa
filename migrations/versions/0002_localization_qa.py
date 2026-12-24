"""Localization QA: translation files, what was found in them and which findings were accepted."""

from alembic import op

revision = "localization_qa_01"
down_revision = "0001"

TABLES = ("localization_qa_checks", "localization_qa_findings", "localization_qa_accepted")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE localization_qa_checks (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        lang text NOT NULL,
        target text NOT NULL,
        source text NOT NULL,
        glossary text NOT NULL,
        limits text NOT NULL,
        units int NOT NULL,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        error text,
        strings int NOT NULL DEFAULT 0,
        left_out int NOT NULL DEFAULT 0,
        wants_ai boolean NOT NULL,
        ai_status text NOT NULL DEFAULT 'none' CHECK (ai_status IN ('none', 'working', 'ready', 'failed')),
        ai_run int NOT NULL DEFAULT 0,
        ai_reviewed int NOT NULL DEFAULT 0,
        ai_total int,
        ai_error text,
        ai_rejected text[] NOT NULL DEFAULT '{}',
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON localization_qa_checks (org_id, id DESC);
    CREATE TABLE localization_qa_findings (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        check_id uuid NOT NULL REFERENCES localization_qa_checks ON DELETE CASCADE,
        position int NOT NULL,
        severity text NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
        rule text NOT NULL,
        key text NOT NULL,
        message text NOT NULL,
        source text NOT NULL,
        target text NOT NULL,
        line int,
        origin text NOT NULL CHECK (origin IN ('check', 'ai')),
        suggestion text NOT NULL,
        fingerprint text NOT NULL,
        PRIMARY KEY (check_id, position)
    );
    CREATE INDEX ON localization_qa_findings (org_id);
    CREATE TABLE localization_qa_accepted (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        fingerprint text NOT NULL,
        rule text NOT NULL,
        key text NOT NULL,
        accepted_by text NOT NULL,
        accepted_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, fingerprint)
    );
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
