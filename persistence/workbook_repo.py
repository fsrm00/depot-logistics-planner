"""Read-only queries for archived workbooks and active train/batch source bindings."""
import json


def sources(store):
    return [store.get_document('workbooks', k) for k in reversed(store.document_keys('workbooks'))]


def bindings(store, *, include_archived=False):
    with store.connection() as con:
        rows = con.execute("SELECT m.value FROM metadata m JOIN batches b ON m.key='binding:' || b.id "
                           "WHERE b.status='active' OR (? AND b.status='archived') ORDER BY m.key", (include_archived,))
        return [json.loads(row[0]) for row in rows]
