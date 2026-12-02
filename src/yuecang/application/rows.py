"""Common decoding for collections and domain records."""
import json


JSON_FIELDS = {"metadata", "issues", "operations", "evidence", "payload", "checkpoint", "result", "report"}


def unpack(row):
    result = dict(row)
    for key in JSON_FIELDS & result.keys():
        if result[key] is not None and isinstance(result[key], str):
            result[key] = json.loads(result[key])
    return result
