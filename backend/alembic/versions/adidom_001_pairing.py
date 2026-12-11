"""One-use screen pairing challenges. No raw codes, secrets or JWTs in this table."""

from alembic import op

revision = "adidom_001"
down_revision = "0131"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE cms_screen_pairings (
            code_hash text PRIMARY KEY,
            device_hash text NOT NULL UNIQUE,
            platform varchar(20) NOT NULL,
            expires_at timestamptz NOT NULL,
            id_org bigint REFERENCES cms_organizations(id_org) ON DELETE CASCADE,
            id_player bigint REFERENCES cms_players(id_player) ON DELETE CASCADE,
            delivered boolean NOT NULL DEFAULT false,
            CHECK ((id_org IS NULL) = (id_player IS NULL))
        )
    """)
    op.execute("CREATE INDEX ix_pairing_expiry ON cms_screen_pairings(expires_at)")
    op.execute("ALTER TABLE cms_screen_pairings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE cms_screen_pairings FORCE ROW LEVEL SECURITY")
    # New challenges carry no tenant data. Only a scoped session may claim one.
    op.execute("""
        CREATE POLICY pairing_read ON cms_screen_pairings FOR SELECT TO signflow_app
        USING (id_org IS NULL OR id_org = nullif(current_setting('app.current_org_id', true),'')::bigint)
    """)
    op.execute("""
        CREATE POLICY pairing_claim ON cms_screen_pairings FOR UPDATE TO signflow_app
        USING (id_org IS NULL)
        WITH CHECK (id_org = nullif(current_setting('app.current_org_id', true),'')::bigint)
    """)
    op.execute("REVOKE ALL ON cms_screen_pairings FROM PUBLIC, signflow_app")
    op.execute("GRANT SELECT, UPDATE(id_org,id_player) ON cms_screen_pairings TO signflow_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON cms_screen_pairings TO signflow_worker")


def downgrade() -> None:
    op.drop_table("cms_screen_pairings")
