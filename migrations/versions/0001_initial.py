"""Initial PostgreSQL schema. Alembic owns the transaction."""

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        """
        CREATE EXTENSION IF NOT EXISTS btree_gist;

        CREATE TABLE layers (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            layer_key text NOT NULL CONSTRAINT layers_key_unique UNIQUE CHECK (layer_key
                ~ '^[a-z][a-z0-9_-]{0,63}$'),
            salt text NOT NULL CONSTRAINT layers_salt_unique UNIQUE CHECK
                (octet_length(salt) BETWEEN 1 AND 128),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE experiments (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            experiment_key text NOT NULL CONSTRAINT experiments_key_unique UNIQUE CHECK
                (experiment_key ~ '^[a-z][a-z0-9_-]{0,63}$'),
            layer_id bigint NOT NULL REFERENCES layers(id),
            salt text NOT NULL CONSTRAINT experiments_salt_unique UNIQUE CHECK
                (octet_length(salt) BETWEEN 1 AND 128),
            layer_range int4range NOT NULL CHECK (
                NOT isempty(layer_range) AND layer_range <@ int4range(0, 10000, '[)')
            ),
            traffic_bps integer NOT NULL CHECK (traffic_bps BETWEEN 0 AND 10000),
            state text NOT NULL DEFAULT 'draft' CHECK (state IN
                ('draft','running','paused','stopped')),
            version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
            planned_sample_size bigint NOT NULL CHECK (planned_sample_size > 0),
            attribution_seconds integer NOT NULL CHECK (attribution_seconds > 0),
            currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            started_at timestamptz,
            stopped_at timestamptz,
            CHECK ((state = 'draft') = (started_at IS NULL)),
            CHECK ((state = 'stopped') = (stopped_at IS NOT NULL)),
            CHECK (started_at >= created_at AND stopped_at >= started_at),
            UNIQUE (id, currency),
            CONSTRAINT no_active_layer_overlap EXCLUDE USING gist
                (layer_id WITH =, layer_range WITH &&) WHERE (state IN
                    ('running','paused'))
        );
        CREATE INDEX experiments_layer_idx ON experiments(layer_id);

        CREATE TABLE variants (
            experiment_id bigint NOT NULL REFERENCES experiments(id),
            variant_key text NOT NULL CHECK (variant_key ~ '^[a-z][a-z0-9_-]{0,63}$'),
            position integer NOT NULL CHECK (position BETWEEN 0 AND 9999),
            weight_bps integer NOT NULL CHECK (weight_bps BETWEEN 1 AND 10000),
            PRIMARY KEY (experiment_id, variant_key),
            UNIQUE (experiment_id, position)
        );

        CREATE TABLE experiment_metrics (
            experiment_id bigint NOT NULL REFERENCES experiments(id),
            metric_key text NOT NULL CHECK (metric_key IN ('conversion_rate',
                'revenue_per_user')),
            PRIMARY KEY (experiment_id, metric_key)
        );

        CREATE TABLE api_keys (
            id uuid PRIMARY KEY,
            key_hash bytea NOT NULL UNIQUE CHECK (octet_length(key_hash) = 32),
            scope text NOT NULL CHECK (scope IN ('admin','ingest')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            revoked_at timestamptz CHECK (revoked_at >= created_at)
        );

        CREATE TABLE experiment_audit (
            experiment_id bigint NOT NULL REFERENCES experiments(id),
            version bigint NOT NULL CHECK (version > 0),
            actor_key_id uuid NOT NULL REFERENCES api_keys(id),
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            action text NOT NULL CHECK (action IN
                ('create','edit','start','pause','resume','ramp','stop')),
            snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'object'),
            PRIMARY KEY (experiment_id, version)
        );
        -- The final version must have an audit entry by commit, not before each
            statement.
        ALTER TABLE experiments ADD CONSTRAINT current_version_audited
            FOREIGN KEY (id, version) REFERENCES experiment_audit(experiment_id,
                version)
            DEFERRABLE INITIALLY DEFERRED;

        CREATE TABLE exposures (
            event_id uuid PRIMARY KEY,
            experiment_id bigint NOT NULL REFERENCES experiments(id),
            unit_id text NOT NULL CHECK (octet_length(unit_id) BETWEEN 1 AND 256),
            observed_variant text NOT NULL CHECK (observed_variant ~
                '^[a-z][a-z0-9_-]{0,63}$'),
            expected_variant text,
            variant_mismatch boolean GENERATED ALWAYS AS
                (observed_variant IS DISTINCT FROM expected_variant) STORED,
            occurred_at timestamptz NOT NULL,
            received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            CHECK (occurred_at <= received_at + interval '5 minutes'),
            FOREIGN KEY (experiment_id, expected_variant) REFERENCES
                variants(experiment_id, variant_key)
        );
        CREATE INDEX exposures_first_idx ON exposures(experiment_id, unit_id,
            occurred_at, event_id)
            INCLUDE (observed_variant, variant_mismatch);
        CREATE INDEX exposures_mismatch_idx ON exposures(experiment_id) WHERE
            variant_mismatch;

        CREATE TABLE conversions (
            event_id uuid PRIMARY KEY,
            experiment_id bigint NOT NULL,
            unit_id text NOT NULL CHECK (octet_length(unit_id) BETWEEN 1 AND 256),
            amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
            currency text NOT NULL,
            occurred_at timestamptz NOT NULL,
            received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            CHECK (occurred_at <= received_at + interval '5 minutes'),
            FOREIGN KEY (experiment_id, currency) REFERENCES experiments(id, currency)
        );
        CREATE INDEX conversions_attribution_idx ON conversions(experiment_id, unit_id,
            occurred_at)
            INCLUDE (amount_minor);

        -- A layer is shared by experiments. Rotating its salt would move existing
            units.
        CREATE FUNCTION reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'immutable row in %', TG_TABLE_NAME USING ERRCODE = '23514',
                CONSTRAINT = 'immutable_row';
        END;
        $$;
        CREATE TRIGGER layers_immutable BEFORE UPDATE OR DELETE ON layers
            FOR EACH ROW EXECUTE FUNCTION reject_mutation();
        CREATE TRIGGER experiments_no_delete BEFORE DELETE ON experiments
            FOR EACH ROW EXECUTE FUNCTION reject_mutation();
        CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON experiment_audit
            FOR EACH ROW EXECUTE FUNCTION reject_mutation();
        CREATE TRIGGER exposures_append_only BEFORE UPDATE OR DELETE ON exposures
            FOR EACH ROW EXECUTE FUNCTION reject_mutation();
        CREATE TRIGGER conversions_append_only BEFORE UPDATE OR DELETE ON conversions
            FOR EACH ROW EXECUTE FUNCTION reject_mutation();

        CREATE FUNCTION guard_experiment() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state <> 'draft' OR NEW.version <> 1 THEN
                    RAISE EXCEPTION 'create a draft at version 1' USING ERRCODE =
                        '23514', CONSTRAINT = 'experiment_lifecycle';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.id <> OLD.id OR NEW.experiment_key <> OLD.experiment_key
               OR NEW.created_at <> OLD.created_at OR NEW.version <> OLD.version + 1
                   THEN
                RAISE EXCEPTION 'identity or version violation' USING ERRCODE = '23514',
                    CONSTRAINT = 'experiment_lifecycle';
            END IF;
            IF OLD.state = 'stopped' OR NOT (
                (OLD.state = 'draft' AND NEW.state IN ('draft','running')) OR
                (OLD.state = 'running' AND NEW.state IN ('running','paused','stopped'))
                    OR
                (OLD.state = 'paused' AND NEW.state IN ('paused','running','stopped'))
            ) THEN
                RAISE EXCEPTION 'invalid state transition' USING ERRCODE = '23514',
                    CONSTRAINT = 'experiment_lifecycle';
            END IF;
            IF OLD.state <> 'draft' AND (
                NEW.traffic_bps < OLD.traffic_bps OR
                ROW(NEW.layer_id, NEW.layer_range, NEW.salt, NEW.currency,
                    NEW.attribution_seconds, NEW.planned_sample_size, NEW.started_at)
                IS DISTINCT FROM
                ROW(OLD.layer_id, OLD.layer_range, OLD.salt, OLD.currency,
                    OLD.attribution_seconds, OLD.planned_sample_size, OLD.started_at)
            ) THEN
                RAISE EXCEPTION 'configuration frozen or traffic decreased' USING
                    ERRCODE = '23514', CONSTRAINT = 'draft_configuration';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER experiment_lifecycle BEFORE INSERT OR UPDATE ON experiments
            FOR EACH ROW EXECUTE FUNCTION guard_experiment();

        CREATE FUNCTION guard_children() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            parent_id bigint;
            parent_state text;
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.experiment_id <> OLD.experiment_id THEN
                RAISE EXCEPTION 'cannot move configuration between experiments' USING
                    ERRCODE = '23514', CONSTRAINT = 'draft_configuration';
            END IF;
            IF TG_OP = 'DELETE' THEN parent_id := OLD.experiment_id;
            ELSE parent_id := NEW.experiment_id;
            END IF;
            SELECT state INTO parent_state FROM experiments WHERE id = parent_id FOR
                UPDATE;
            IF parent_state IS DISTINCT FROM 'draft' THEN
                RAISE EXCEPTION 'only draft configuration can change' USING ERRCODE =
                    '23514', CONSTRAINT = 'draft_configuration';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER draft_variants BEFORE INSERT OR UPDATE OR DELETE ON variants
            FOR EACH ROW EXECUTE FUNCTION guard_children();
        CREATE TRIGGER draft_metrics BEFORE INSERT OR UPDATE OR DELETE ON
            experiment_metrics
            FOR EACH ROW EXECUTE FUNCTION guard_children();

        -- Validate the completed set, not a transient half-written draft.
        CREATE FUNCTION check_configuration() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            parent_id bigint;
            total bigint;
            arms bigint;
            last_position integer;
        BEGIN
            IF TG_TABLE_NAME = 'experiments' THEN parent_id := NEW.id;
            ELSIF TG_OP = 'DELETE' THEN parent_id := OLD.experiment_id;
            ELSE parent_id := NEW.experiment_id;
            END IF;
            SELECT count(*), sum(weight_bps), max(position) INTO arms, total,
                last_position
            FROM variants WHERE experiment_id = parent_id;
            IF arms < 2 OR total <> 10000 OR last_position <> arms - 1 THEN
                RAISE EXCEPTION 'need ordered variants totaling 10000 bps' USING ERRCODE
                    = '23514', CONSTRAINT = 'draft_configuration';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM experiment_metrics WHERE experiment_id =
                parent_id) THEN
                RAISE EXCEPTION 'select at least one metric' USING ERRCODE = '23514',
                    CONSTRAINT = 'draft_configuration';
            END IF;
            RETURN NULL;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER experiment_complete AFTER INSERT OR UPDATE ON
            experiments
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
                check_configuration();
        CREATE CONSTRAINT TRIGGER variants_complete AFTER INSERT OR UPDATE OR DELETE ON
            variants
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
                check_configuration();
        CREATE CONSTRAINT TRIGGER metrics_complete AFTER INSERT OR UPDATE OR DELETE ON
            experiment_metrics
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION
                check_configuration();
        """
    )


def downgrade() -> None:
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        """
        ALTER TABLE experiments DROP CONSTRAINT current_version_audited;
        DROP TABLE conversions, exposures, experiment_audit, api_keys,
            experiment_metrics, variants, experiments, layers;
        DROP FUNCTION check_configuration(), guard_children(),
            guard_experiment(), reject_mutation();
        """
    )
