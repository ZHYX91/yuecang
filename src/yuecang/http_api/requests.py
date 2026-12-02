from yuecang.storage.project import DomainError


def fields(payload, allowed, required=()):
    if set(payload) - set(allowed) or set(required) - set(payload):
        raise DomainError("request_fields", "请求字段不完整或包含不允许的字段")
    return payload
