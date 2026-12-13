"""Low-level CAD skill module loader and byte/hash utilities."""
import base64
import hashlib
import json
import sys


def modules(root):
    path = str(root / 'skills/warehouse-map-import/scripts')
    if path not in sys.path:
        sys.path.insert(0, path)
    import cad_map
    import clean_standard_drawing
    import standard_to_map_draft
    return cad_map, clean_standard_drawing, standard_to_map_draft


def raw_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(value):
    return base64.b64decode(value, validate=True)
