"""Version existing-instance time acceptance; unknown costs remain SQL NULL."""
from alembic import op

revision = "0011_instance_time_budget"
down_revision = "0010_syncraft_proposal"
branch_labels = None
depends_on = None


def upgrade():
    # 0006 also installs the current schema for fresh databases. These statements
    # cover both fresh installations and historical COST_CAPPED rows unchanged.
    op.execute("""
        ALTER TABLE assign_cloud_grants ADD COLUMN IF NOT EXISTS cost_mode text NOT NULL DEFAULT 'COST_CAPPED';
        ALTER TABLE assign_cloud_attempts ADD COLUMN IF NOT EXISTS cost_mode text NOT NULL DEFAULT 'COST_CAPPED';
        ALTER TABLE assign_cloud_grants ALTER COLUMN max_cost DROP NOT NULL;
        ALTER TABLE assign_cloud_grants ALTER COLUMN reserved_cost DROP NOT NULL;
        ALTER TABLE assign_cloud_attempts ALTER COLUMN reserved_cost DROP NOT NULL;
        DO $$ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='assign_cloud_grants'::regclass AND conname='assign_cloud_grants_mode_unique') THEN
            ALTER TABLE assign_cloud_grants ADD CONSTRAINT assign_cloud_grants_mode_unique UNIQUE(grant_id,cost_mode);
          END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='assign_cloud_grants'::regclass AND conname='assign_cloud_grants_cost_mode_check') THEN
            ALTER TABLE assign_cloud_grants ADD CONSTRAINT assign_cloud_grants_cost_mode_check CHECK (
              (cost_mode='COST_CAPPED' AND max_cost IS NOT NULL AND reserved_cost IS NOT NULL) OR
              (cost_mode='INSTANCE_TIME_ACCEPTED_V1' AND max_cost IS NULL AND reserved_cost IS NULL AND max_jobs=1 AND max_seconds=14400));
          END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='assign_cloud_attempts'::regclass AND conname='assign_cloud_attempts_cost_mode_check') THEN
            ALTER TABLE assign_cloud_attempts ADD CONSTRAINT assign_cloud_attempts_cost_mode_check CHECK (
              (cost_mode='COST_CAPPED' AND reserved_cost IS NOT NULL) OR
              (cost_mode='INSTANCE_TIME_ACCEPTED_V1' AND reserved_cost IS NULL AND reserved_seconds=14400));
          END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='assign_cloud_attempts'::regclass AND conname='assign_cloud_attempts_grant_mode_fk') THEN
            ALTER TABLE assign_cloud_attempts ADD CONSTRAINT assign_cloud_attempts_grant_mode_fk FOREIGN KEY(grant_id,cost_mode) REFERENCES assign_cloud_grants(grant_id,cost_mode);
          END IF;
        END $$;
    """)


def downgrade():
    raise RuntimeError("Instance-time reservations cannot be converted into invented monetary costs")
