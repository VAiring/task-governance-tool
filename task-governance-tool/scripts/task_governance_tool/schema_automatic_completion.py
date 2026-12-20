"""Shared DDL for the isolated automatic completion candidate.

Fresh creation and migration will use this same delta. No version marker or
runtime initializer is installed here. Keep the partial-index predicate with
the schema so the active lookup cannot diverge from the uniqueness rule.
"""

ACTIVE = "state IN ('reserved','admitted','running')"
PENDING = "result_ref IS NULL"
BUSINESS_STAGES = "('plan','runner','review','registration','publication','completion')"
OPERATION_PREFIX = "tg_operation_"


def _digest(column):
    return (f"length({column})=71 AND substr({column},1,7)='sha256:' "
            f"AND substr({column},8) NOT GLOB '*[^0-9a-f]*'")


def statements() -> tuple[str, ...]:
    return (
        f"""CREATE TABLE automatic_attempts (
            attempt_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            execution_id TEXT NOT NULL,
            parent_id TEXT NOT NULL,
            planned_generation INTEGER NOT NULL
                CHECK(typeof(planned_generation)='integer' AND planned_generation>0),
            directory TEXT NOT NULL CHECK(length(CAST(directory AS BLOB)) BETWEEN 1 AND 4096),
            directory_key TEXT NOT NULL CHECK({_digest('directory_key')}),
            case_path TEXT NOT NULL CHECK(length(CAST(case_path AS BLOB)) <= 4096),
            request_digest TEXT NOT NULL CHECK({_digest('request_digest')}),
            notification_id TEXT NOT NULL UNIQUE CHECK(length(notification_id)=36),
            state TEXT NOT NULL CHECK({ACTIVE} OR state IN ('stopped','handed_off','finished')),
            stage TEXT NOT NULL CHECK(stage='reservation' OR stage IN {BUSINESS_STAGES}),
            revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=0),
            stop_reason TEXT,
            CHECK((state IN ('stopped','handed_off') AND stop_reason IS NOT NULL AND
                   stop_reason IN ('failure','refusal','unknown','interruption','judgment','revoked'))
                OR (state NOT IN ('stopped','handed_off') AND stop_reason IS NULL)),
            UNIQUE(project_id, directory_key, case_path),
            UNIQUE(project_id, directory),
            UNIQUE(project_id, task_id, attempt_id),
            FOREIGN KEY(project_id,task_id,execution_id)
                REFERENCES task_executions(project_id,task_id,execution_id)
        )""",
        f"""CREATE UNIQUE INDEX automatic_active_task
            ON automatic_attempts(project_id,task_id) WHERE {ACTIVE}""",
        f"""CREATE TABLE automatic_operations (
            operation_id TEXT PRIMARY KEY NOT NULL,
            project_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            attempt_id TEXT,
            shared_origin TEXT,
            stage TEXT NOT NULL CHECK(stage='notice' OR stage IN {BUSINESS_STAGES}),
            round_number INTEGER NOT NULL CHECK(typeof(round_number)='integer' AND round_number>=0),
            slot INTEGER NOT NULL CHECK(typeof(slot)='integer' AND
                ((stage='review' AND slot BETWEEN 1 AND 8) OR (stage!='review' AND slot=0))),
            source_ref TEXT NOT NULL CHECK({_digest('source_ref')}),
            result_ref TEXT CHECK(result_ref IS NULL OR ({_digest('result_ref')})),
            CHECK((stage='notice' AND length(operation_id)=36)
                OR (stage!='notice' AND length(operation_id)={len(OPERATION_PREFIX) + 16}
                    AND operation_id GLOB '{OPERATION_PREFIX}*'
                    AND substr(operation_id,{len(OPERATION_PREFIX) + 1}) NOT GLOB '*[^0-9a-f]*')),
            CHECK((attempt_id IS NOT NULL) != (shared_origin IS NOT NULL)),
            CHECK(shared_origin IS NULL OR ({_digest('shared_origin')})),
            CHECK(round_number=0 OR stage IN ('review','registration')),
            CHECK(stage!='notice' OR attempt_id IS NOT NULL),
            FOREIGN KEY(project_id,task_id) REFERENCES tasks(project_id,task_id),
            FOREIGN KEY(project_id,task_id,attempt_id)
                REFERENCES automatic_attempts(project_id,task_id,attempt_id)
        )""",
        """CREATE UNIQUE INDEX automatic_operation_slot
            ON automatic_operations(project_id,task_id,coalesce(attempt_id,shared_origin),
                                    stage,round_number,slot)""",
        f"""CREATE INDEX automatic_pending_task
            ON automatic_operations(project_id,task_id,stage) WHERE {PENDING}""",
    )
