ALTER TABLE deletion_jobs VALIDATE CONSTRAINT deletion_jobs_tenant_id_fkey;
ALTER TABLE chunks VALIDATE CONSTRAINT tenant_document;
ALTER TABLE jobs VALIDATE CONSTRAINT tenant_document;
ALTER TABLE document_assets VALIDATE CONSTRAINT tenant_document,
    VALIDATE CONSTRAINT assets_classification, VALIDATE CONSTRAINT assets_occurrences;
ALTER TABLE documents VALIDATE CONSTRAINT documents_chunk_count;
ALTER TABLE widget_sessions VALIDATE CONSTRAINT session_expiry;
ALTER TABLE bulk_operation_items VALIDATE CONSTRAINT bulk_item_cleanup;
