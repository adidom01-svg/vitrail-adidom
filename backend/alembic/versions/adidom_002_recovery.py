"""Limit delivery retries to the original device and handle an empty tenant context."""
from alembic import op

revision = "adidom_002"
down_revision = "adidom_001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER POLICY cms_playlists_org_isolation ON cms_playlists
        USING (id_org = nullif(current_setting('app.current_org_id', true),'')::bigint)
    """)
    op.execute("ALTER TABLE cms_screen_pairings ADD COLUMN receipt_hash text")
    op.execute("GRANT UPDATE(expires_at) ON cms_screen_pairings TO signflow_app")


def downgrade() -> None:
    op.execute("REVOKE UPDATE(expires_at) ON cms_screen_pairings FROM signflow_app")
    op.drop_column("cms_screen_pairings", "receipt_hash")
    op.execute("""
        ALTER POLICY cms_playlists_org_isolation ON cms_playlists
        USING (id_org = current_setting('app.current_org_id', true)::bigint)
    """)
