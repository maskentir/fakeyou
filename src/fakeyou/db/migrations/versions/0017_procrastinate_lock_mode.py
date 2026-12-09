from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_PRE_ADD_LOCK_MODE = """DO $$
BEGIN
    CREATE TYPE procrastinate_lock_mode AS ENUM ('ordered', 'mutex');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

ALTER TABLE procrastinate_jobs
    ADD COLUMN IF NOT EXISTS lock_mode procrastinate_lock_mode DEFAULT 'ordered' NOT NULL;

DO $$
BEGIN
    CREATE TYPE procrastinate_job_to_defer_v2 AS (
        queue_name character varying,
        task_name character varying,
        priority integer,
        lock text,
        queueing_lock text,
        args jsonb,
        scheduled_at timestamp with time zone,
        lock_mode procrastinate_lock_mode
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

CREATE OR REPLACE FUNCTION procrastinate_defer_jobs_v2(
    jobs procrastinate_job_to_defer_v2[]
)
    RETURNS bigint[]
    LANGUAGE plpgsql
AS $$
DECLARE
    job_ids bigint[];
BEGIN
    WITH inserted_jobs AS (
        INSERT INTO procrastinate_jobs (
            queue_name, task_name, priority, lock, lock_mode, queueing_lock, args, scheduled_at
        )
        SELECT (job).queue_name,
               (job).task_name,
               (job).priority,
               (job).lock,
               COALESCE((job).lock_mode, 'ordered'),
               (job).queueing_lock,
               (job).args,
               (job).scheduled_at
        FROM unnest(jobs) AS job
        RETURNING id
    )
    SELECT array_agg(id) FROM inserted_jobs INTO job_ids;

    RETURN job_ids;
END;
$$;

CREATE OR REPLACE FUNCTION procrastinate_defer_periodic_job_v2(
    _queue_name character varying,
    _lock character varying,
    _queueing_lock character varying,
    _task_name character varying,
    _priority integer,
    _periodic_id character varying,
    _defer_timestamp bigint,
    _args jsonb
)
    RETURNS bigint
    LANGUAGE plpgsql
AS $$
DECLARE
	_job_id bigint;
	_defer_id bigint;
BEGIN
    INSERT
        INTO procrastinate_periodic_defers (task_name, periodic_id, defer_timestamp)
        VALUES (_task_name, _periodic_id, _defer_timestamp)
        ON CONFLICT DO NOTHING
        RETURNING id into _defer_id;

    IF _defer_id IS NULL THEN
        RETURN NULL;
    END IF;

    UPDATE procrastinate_periodic_defers
        SET job_id = (
            SELECT COALESCE((
                SELECT unnest(procrastinate_defer_jobs_v2(
                    ARRAY[
                        ROW(
                            _queue_name,
                            _task_name,
                            _priority,
                            _lock,
                            _queueing_lock,
                            _args,
                            NULL::timestamptz,
                            'ordered'::procrastinate_lock_mode
                        )
                    ]::procrastinate_job_to_defer_v2[]
                ))
            ), NULL)
        )
        WHERE id = _defer_id
        RETURNING job_id INTO _job_id;

    DELETE
        FROM procrastinate_periodic_defers
        USING (
            SELECT id
            FROM procrastinate_periodic_defers
            WHERE procrastinate_periodic_defers.task_name = _task_name
            AND procrastinate_periodic_defers.periodic_id = _periodic_id
            AND procrastinate_periodic_defers.defer_timestamp < _defer_timestamp
            ORDER BY id
            FOR UPDATE
        ) to_delete
        WHERE procrastinate_periodic_defers.id = to_delete.id;

    RETURN _job_id;
END;
$$;

CREATE OR REPLACE FUNCTION procrastinate_defer_periodic_job_v3(
    _queue_name character varying,
    _lock character varying,
    _lock_mode procrastinate_lock_mode,
    _queueing_lock character varying,
    _task_name character varying,
    _priority integer,
    _periodic_id character varying,
    _defer_timestamp bigint,
    _args jsonb
)
    RETURNS bigint
    LANGUAGE plpgsql
AS $$
DECLARE
	_job_id bigint;
	_defer_id bigint;
BEGIN
    INSERT
        INTO procrastinate_periodic_defers (task_name, periodic_id, defer_timestamp)
        VALUES (_task_name, _periodic_id, _defer_timestamp)
        ON CONFLICT DO NOTHING
        RETURNING id into _defer_id;

    IF _defer_id IS NULL THEN
        RETURN NULL;
    END IF;

    UPDATE procrastinate_periodic_defers
        SET job_id = (
            SELECT COALESCE((
                SELECT unnest(procrastinate_defer_jobs_v2(
                    ARRAY[
                        ROW(
                            _queue_name,
                            _task_name,
                            _priority,
                            _lock,
                            _queueing_lock,
                            _args,
                            NULL::timestamptz,
                            COALESCE(_lock_mode, 'ordered')
                        )
                    ]::procrastinate_job_to_defer_v2[]
                ))
            ), NULL)
        )
        WHERE id = _defer_id
        RETURNING job_id INTO _job_id;

    DELETE
        FROM procrastinate_periodic_defers
        USING (
            SELECT id
            FROM procrastinate_periodic_defers
            WHERE procrastinate_periodic_defers.task_name = _task_name
            AND procrastinate_periodic_defers.periodic_id = _periodic_id
            AND procrastinate_periodic_defers.defer_timestamp < _defer_timestamp
            ORDER BY id
            FOR UPDATE
        ) to_delete
        WHERE procrastinate_periodic_defers.id = to_delete.id;

    RETURN _job_id;
END;
$$;

CREATE OR REPLACE FUNCTION procrastinate_fetch_job_v2(
    target_queue_names character varying[],
    p_worker_id bigint
)
    RETURNS procrastinate_jobs
    LANGUAGE plpgsql
AS $$
DECLARE
	found_jobs procrastinate_jobs;
BEGIN
    WITH candidate AS (
        SELECT jobs.*
            FROM procrastinate_jobs AS jobs
            WHERE
                (
                    jobs.lock IS NULL
                    OR NOT EXISTS (
                        SELECT 1
                            FROM procrastinate_jobs AS other_jobs
                            WHERE
                                other_jobs.lock = jobs.lock
                                AND (
                                    other_jobs.status = 'doing'
                                    OR
                                    (
                                        other_jobs.status = 'todo'
                                        AND (
                                            other_jobs.lock_mode = 'ordered'
                                            OR other_jobs.scheduled_at IS NULL
                                            OR other_jobs.scheduled_at <= now()
                                        )
                                        AND (
                                            other_jobs.priority > jobs.priority
                                            OR (
                                            other_jobs.priority = jobs.priority
                                            AND other_jobs.id < jobs.id
                                            )
                                        )
                                    )
                                )
                    )
                )
                AND jobs.status = 'todo'
                AND (target_queue_names IS NULL OR jobs.queue_name = ANY( target_queue_names ))
                AND (jobs.scheduled_at IS NULL OR jobs.scheduled_at <= now())
            ORDER BY jobs.priority DESC, jobs.id ASC LIMIT 1
            FOR UPDATE OF jobs SKIP LOCKED
    )
    UPDATE procrastinate_jobs
        SET status = 'doing', worker_id = p_worker_id
        FROM candidate
        WHERE procrastinate_jobs.id = candidate.id
        RETURNING procrastinate_jobs.* INTO found_jobs;

 RETURN found_jobs;
END;
$$;"""

_PRE_RETRY_JOB = """CREATE OR REPLACE FUNCTION procrastinate_retry_job_v2(
    job_id bigint,
    retry_at timestamp with time zone,
    new_priority integer,
    new_queue_name character varying,
    new_lock character varying
) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    _job_id bigint;
    _abort_requested boolean;
    _current_status procrastinate_job_status;
BEGIN
    SELECT status, abort_requested FROM procrastinate_jobs
    WHERE id = job_id AND status IN ('doing', 'failed')
    FOR UPDATE
    INTO _current_status, _abort_requested;
    IF _current_status = 'doing' AND _abort_requested THEN
        UPDATE procrastinate_jobs
        SET status = 'failed'::procrastinate_job_status
        WHERE id = job_id AND status = 'doing'
        RETURNING id INTO _job_id;
    ELSE
        BEGIN
            UPDATE procrastinate_jobs
            SET status = 'todo'::procrastinate_job_status,
                attempts = attempts + 1,
                scheduled_at = retry_at,
                priority = COALESCE(new_priority, priority),
                queue_name = COALESCE(new_queue_name, queue_name),
                lock = COALESCE(new_lock, lock)
            WHERE id = job_id AND status IN ('doing', 'failed')
            RETURNING id INTO _job_id;
        EXCEPTION WHEN unique_violation THEN
            IF _current_status IS DISTINCT FROM 'doing' THEN
                RAISE;
            END IF;
            UPDATE procrastinate_jobs
            SET status = 'failed'::procrastinate_job_status,
                attempts = attempts + 1
            WHERE id = job_id AND status = 'doing'
            RETURNING id INTO _job_id;
        END;
    END IF;

    IF _job_id IS NULL THEN
        RAISE 'Job was not found or has an invalid status to retry (job id: %)', job_id;
    END IF;

END;
$$;"""

_TODO_DOING_INDEX = """CREATE INDEX IF NOT EXISTS procrastinate_jobs_todo_doing_lock_idx_v1
    ON procrastinate_jobs (lock)
    WHERE status = ANY (ARRAY[
        'todo'::procrastinate_job_status, 'doing'::procrastinate_job_status
    ]);"""

_POST_DROP_V1 = """DROP FUNCTION IF EXISTS procrastinate_defer_jobs_v1(
    jobs procrastinate_job_to_defer_v1[]
);
DROP TYPE IF EXISTS procrastinate_job_to_defer_v1;
DROP FUNCTION IF EXISTS procrastinate_defer_periodic_job_v2(
    _queue_name character varying, _lock character varying, _queueing_lock character varying,
    _task_name character varying, _priority integer, _periodic_id character varying,
    _defer_timestamp bigint, _args jsonb
);"""

_DROP_OLD_INDEX = "DROP INDEX IF EXISTS procrastinate_jobs_id_lock_idx_v1"

_RESTORE_OLD_INDEX = (
    "CREATE INDEX IF NOT EXISTS procrastinate_jobs_id_lock_idx_v1 "
    "ON procrastinate_jobs (id, lock) "
    "WHERE status = ANY (ARRAY['todo'::procrastinate_job_status, "
    "'doing'::procrastinate_job_status])"
)


def upgrade() -> None:
    op.execute(_PRE_ADD_LOCK_MODE)
    op.execute(_PRE_RETRY_JOB)
    op.execute(_TODO_DOING_INDEX)
    op.execute(_POST_DROP_V1)
    op.execute(_DROP_OLD_INDEX)


def downgrade() -> None:
    op.execute(_RESTORE_OLD_INDEX)
    op.execute("DROP INDEX IF EXISTS procrastinate_jobs_todo_doing_lock_idx_v1")
    op.execute(
        "DROP FUNCTION IF EXISTS procrastinate_defer_periodic_job_v3("
        "character varying, character varying, procrastinate_lock_mode, "
        "character varying, character varying, integer, character varying, bigint, jsonb)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS procrastinate_defer_jobs_v2(procrastinate_job_to_defer_v2[])"
    )
    op.execute("DROP FUNCTION IF EXISTS procrastinate_fetch_job_v2(character varying[], bigint)")
    op.execute("DROP TYPE IF EXISTS procrastinate_job_to_defer_v2")
    op.execute("ALTER TABLE procrastinate_jobs DROP COLUMN IF EXISTS lock_mode")
    op.execute("DROP TYPE IF EXISTS procrastinate_lock_mode")
