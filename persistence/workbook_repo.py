"""Read-only queries for archived workbooks and active train/batch source bindings."""
import json


def sources(store):
    return [store.get_document('workbooks', k) for k in reversed(store.document_keys('workbooks'))]


def bindings(store):
    return [json.loads(raw) for raw in store.list_metadata_prefix('binding:')]
