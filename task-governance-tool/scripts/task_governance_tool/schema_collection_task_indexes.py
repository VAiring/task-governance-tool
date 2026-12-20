"""Setup-only schema 40 for Task-scoped collected review registration lookups."""

from . import schema_integrated_subject, schema_verification_procedures as predecessor
from .verification_procedure_repository import validate_procedure_rows


VERSION = 40
MIGRATION_NAME = "collection_registration_task_indexes"
OWNED_FINGERPRINT = "15da53cd75c532ea7b11079679c6c16e084d55943a5bde796f4624f9f256315f"
INDEX_SQL = {
    "idx_review_dispatch_entry_task": (
        "CREATE INDEX idx_review_dispatch_entry_task ON review_collection_dispatch_entries"
        "(json_extract(entry_json,'$.task_id'))"
    ),
    "idx_review_collection_source_task": (
        "CREATE INDEX idx_review_collection_source_task ON review_collection_sources"
        "(json_extract(basis_json,'$.execution_basis.task_id'))"
    ),
}


def _owned_names():
    return predecessor._owned_names() | INDEX_SQL.keys()


def validate_owned_contract(connection):
    predecessor._validate_bundle_catalog(connection, VERSION, _owned_names(), OWNED_FINGERPRINT)


def _validate_storage_with_task_rows(connection, *, recovery=False, _privacy_success_cache=None):
    return schema_integrated_subject._validate_storage_with_task_rows(
        connection, version=VERSION, validate_contract=validate_owned_contract,
        validate_additional_rows=validate_procedure_rows, recovery=recovery,
        _privacy_success_cache=_privacy_success_cache,
    )


def validate_storage(connection, *, recovery=False, _privacy_success_cache=None):
    _validate_storage_with_task_rows(connection, recovery=recovery, _privacy_success_cache=_privacy_success_cache)


def migrate(connection):
    return predecessor._migrate_bundle_source(
        connection, destination=VERSION, marker=MIGRATION_NAME, added_objects=INDEX_SQL,
        validate_predecessor=predecessor.validate_storage, validate_contract=validate_owned_contract,
        validate_destination=_validate_storage_with_task_rows,
    )
